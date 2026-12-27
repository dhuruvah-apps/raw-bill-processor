"""Operator corrections to a queued bill: its details, amounts and line items.

These are the figures most often misread from a photo. A correction is written to both the canonical bill
file (the source of truth the queue is rebuilt from) and the approval queue, and every change is logged to
``bill_edits.csv`` beside them for audit.

Changes to amounts, the place of supply or the line items must leave the bill consistent, because the
Tally export and GSTR-1 depend on it: the total must equal the taxable value plus the taxes, and the tax
must be CGST + SGST within the supplier's state or IGST across states. A save that breaks this is refused.
"""
from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

import pandas as pd

from gst_auto.core.gstin import GSTIN_REGEX, VALID_STATE_CODES
from gst_auto.pipeline import bill_amounts, bill_review
from gst_auto.pipeline.bill_checks import refresh_notes
from gst_auto.pipeline.intake import make_hash, parse_mixed_dates

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping
    from pathlib import Path

DETAIL_FIELDS = ("counterparty_gstin", "counterparty_name", "invoice_no", "invoice_date")
EDITABLE_FIELDS = (*DETAIL_FIELDS, "hsn_sac", "pos_state_code", *bill_amounts.AMOUNT_FIELDS)
EXCEPTION_FIELDS = (*EDITABLE_FIELDS, "supply_direction")  # a held bill may also need its direction set
MONEY_FIELDS = (*bill_amounts.AMOUNT_FIELDS, "pos_state_code")  # changing these triggers the consistency rules
AMOUNT_LABELS = {
    "taxable_value": "Taxable value", "cgst": "CGST", "sgst": "SGST", "igst": "IGST", "cess": "Cess",
    "grand_total": "Total",
}
EDIT_LOG = "bill_edits.csv"
EDIT_LOG_COLUMNS = ["edited_at", "operator", "old_hash", "new_hash", "field", "old_value", "new_value"]
NUMBER_TOLERANCE = 0.005


def _clean_value(field: str, value: str) -> str:
    value = value.strip()
    if field == "counterparty_gstin":
        value = "".join(value.upper().split())
        if value and not GSTIN_REGEX.match(value):
            raise ValueError("The GSTIN must be 15 characters in the standard format, e.g. 33AABCT1234D1Z1.")
    elif field == "invoice_no" and not value:
        raise ValueError("The invoice number cannot be empty.")
    elif field == "invoice_date":
        parsed = parse_mixed_dates(pd.Series([value]))[0]
        if not isinstance(parsed, str):
            raise ValueError("Enter the invoice date as YYYY-MM-DD or DD-MM-YYYY.")
        value = parsed
    elif field in bill_amounts.AMOUNT_FIELDS:
        value = bill_amounts.money(bill_amounts.parse_amount(value, AMOUNT_LABELS[field]))
    elif field == "pos_state_code":
        value = value.zfill(2) if value else ""
        if value not in VALID_STATE_CODES:
            raise ValueError("The place of supply must be a valid 2-digit state code, e.g. 33.")
    elif field == "hsn_sac":
        value = bill_amounts.clean_hsn(value)
    elif field == "supply_direction":
        value = value.upper()
        if value not in {"SALES", "PURCHASE"}:
            raise ValueError("The supply direction must be SALES or PURCHASE.")
    return value


def _unchanged(field: str, new: str, old: str) -> bool:
    if field in bill_amounts.AMOUNT_FIELDS:
        try:
            return abs(float(old or 0) - float(new)) < NUMBER_TOLERANCE
        except ValueError:
            return False
    if field == "pos_state_code":
        return new == old.strip().zfill(2)
    return new == old


def _current_items(record: Mapping[str, str]) -> list[dict[str, Any]]:
    try:
        items = json.loads(record.get("items_json") or "[]")
    except json.JSONDecodeError:
        return []
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def _number_differs(old: Mapping[str, Any], new: Mapping[str, Any], key: str) -> bool:
    try:
        return abs(float(old.get(key) or 0) - float(new.get(key) or 0)) > NUMBER_TOLERANCE
    except (TypeError, ValueError):
        return True


def _same_item(old: Mapping[str, Any], new: Mapping[str, Any]) -> bool:
    texts_match = all(
        str(old.get(key) or "").strip() == str(new.get(key) or "").strip()
        for key in bill_amounts.ITEM_TEXT_FIELDS
    )
    return texts_match and not any(_number_differs(old, new, key) for key in bill_amounts.ITEM_NUMBER_FIELDS)


def _prepare_items(items: list[dict[str, str]] | None, current: Mapping[str, str]) -> list[dict[str, Any]] | None:
    """Validated line items, or None when they were not supplied or are the same as before."""
    if items is None:
        return None
    cleaned = [bill_amounts.clean_item(item) for item in items]
    old = _current_items(current)
    if not cleaned and old:
        raise ValueError("A bill needs at least one line item.")
    if len(old) == len(cleaned) and all(_same_item(o, n) for o, n in zip(old, cleaned, strict=True)):
        return None
    return cleaned


def _merge_items(
    old_items: list[dict[str, Any]], new_items: list[dict[str, Any]], *, inter_state: bool
) -> list[dict[str, Any]]:
    """Edited items keep what the form does not show (such as cess) and get their GST amounts redone when
    their taxable value or GST rate changed."""
    merged: list[dict[str, Any]] = []
    for index, new in enumerate(new_items):
        existing = old_items[index] if index < len(old_items) else None
        item = dict(existing or {})
        item.update(new)
        item.setdefault("cess", 0.0)
        if existing is None or any(_number_differs(existing, new, key) for key in ("taxable_value", "tax_rate")):
            item.update(bill_amounts.item_tax(new["taxable_value"], new["tax_rate"], inter_state=inter_state))
        merged.append(item)
    return merged


def _check_amounts(record: Mapping[str, str], origin: str) -> None:
    """Refuse amounts that would leave the bill inconsistent."""
    errors: list[str] = []
    if bill_amounts.parse_amount(record.get("taxable_value"), "Taxable value") <= 0:
        errors.append("The taxable value must be greater than zero.")
    grand_total = bill_amounts.parse_amount(record.get("grand_total"), "Total")
    if grand_total <= 0:
        errors.append("The total must be greater than zero.")
    errors.extend(bill_amounts.tax_split_errors(record, origin))
    if grand_total > 0 and not bill_amounts.total_matches(record):
        errors.append(
            f"The total {grand_total:.2f} does not equal the taxable value plus taxes "
            f"({bill_amounts.parts_total(record):.2f})."
        )
    if errors:
        raise ValueError("\n".join(errors))


def _log_edits(processed_dir: Path, rows: list[dict[str, str]]) -> None:
    log = processed_dir / EDIT_LOG
    is_new = not log.exists()
    with open(log, "a", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=EDIT_LOG_COLUMNS)
        if is_new:
            writer.writeheader()
        writer.writerows(rows)


@dataclass(frozen=True)
class PreparedEdit:
    """A validated correction, ready to be written."""

    updated: dict[str, str]  # the whole record after the change, with its new record_hash
    cleaned: dict[str, str]  # only the fields that changed, in their stored form
    items: list[dict[str, Any]] | None  # the new line items, or None when they are unchanged
    money_changed: bool  # amounts, place of supply or items changed, so the consistency rules were applied
    new_hash: str


def prepare_edit(
    current: Mapping[str, str],
    changes: Mapping[str, str],
    items: list[dict[str, str]] | None = None,
    *,
    taken_hashes: Collection[str] = (),
    editable: Iterable[str] = EDITABLE_FIELDS,
) -> PreparedEdit | None:
    """Validate a correction to one bill record without writing anything. None when nothing changes.

    `taken_hashes` are the record hashes already in use, so a correction cannot duplicate another bill.
    Raises ValueError for a value that is not acceptable or amounts that would be inconsistent.
    """
    unknown = set(changes) - set(editable)
    if unknown:
        raise ValueError(f"These details cannot be edited: {', '.join(sorted(unknown))}")

    cleaned = {field: _clean_value(field, value) for field, value in changes.items()}
    cleaned = {f: v for f, v in cleaned.items() if not _unchanged(f, v, current.get(f, ""))}

    new_items = _prepare_items(items, current)
    if new_items is not None and "taxable_value" not in cleaned:
        from_items = bill_amounts.money(round(sum(item["taxable_value"] for item in new_items), 2))
        if not _unchanged("taxable_value", from_items, current.get("taxable_value", "")):
            cleaned["taxable_value"] = from_items
    if not cleaned and new_items is None:
        return None

    updated = {**current, **cleaned}
    money_changed = new_items is not None or any(field in MONEY_FIELDS for field in cleaned)
    if money_changed:
        origin = bill_amounts.origin_state(
            updated["supply_direction"], updated["client_gstin"], updated["counterparty_gstin"]
        )
        if new_items is not None:
            inter_state = bill_amounts.is_inter_state(updated.get("pos_state_code", ""), origin)
            merged = _merge_items(_current_items(current), new_items, inter_state=inter_state)
            updated["items_json"] = json.dumps(merged, ensure_ascii=False)
        _check_amounts(updated, origin)

    new_hash = make_hash(
        updated["client_gstin"], updated["supply_direction"],
        updated["counterparty_gstin"], updated["invoice_no"], updated["return_period"],
    )
    if new_hash != current.get("record_hash") and new_hash in taken_hashes:
        raise ValueError("Another bill with the same GSTIN and invoice number already exists for this period.")
    updated["record_hash"] = new_hash
    return PreparedEdit(updated, cleaned, new_items, money_changed, new_hash)


def update_bill(
    period: str,
    record_hash: str,
    changes: dict[str, str],
    operator: str = "",
    items: list[dict[str, str]] | None = None,
) -> str:
    """Apply corrections to one pending bill and return its (possibly new) record hash.

    `changes` holds detail and amount fields; `items`, when given, is the complete new list of line items.
    When the items change, the taxable value is taken from them unless it is changed explicitly.

    The hash is made from the GSTIN and invoice number, so correcting either changes it. Raises ValueError
    for a value that is not acceptable, an inconsistent set of amounts, a bill that is no longer pending, or
    a correction that would duplicate another bill. Nothing is written in those cases.
    """
    unknown = set(changes) - set(EDITABLE_FIELDS)
    if unknown:
        raise ValueError(f"These details cannot be edited: {', '.join(sorted(unknown))}")

    for _, _, period_dir in bill_review.client_periods(period):
        processed = period_dir / "02_Processed"
        queue_file = bill_review.queue_path(processed)
        canonical_file = processed / "canonical_ready.csv"
        if not (queue_file.exists() and canonical_file.exists()):
            continue

        queue = pd.read_csv(queue_file, dtype=str, keep_default_na=False)
        in_queue = queue["record_hash"] == record_hash
        if not in_queue.any():
            continue
        if queue.loc[in_queue, "approval_status"].iloc[0] != "PENDING":
            raise ValueError("Only bills that are still pending can be edited.")

        canonical = pd.read_csv(canonical_file, dtype=str, keep_default_na=False)
        in_canonical = canonical["record_hash"] == record_hash
        if not in_canonical.any():
            raise ValueError("The bill could not be found in the processed bills.")
        current = {str(k): str(v) for k, v in canonical.loc[in_canonical].iloc[0].items()}

        prepared = prepare_edit(current, changes, items, taken_hashes=set(canonical["record_hash"]))
        if prepared is None:
            return record_hash
        updated, cleaned, new_items = prepared.updated, prepared.cleaned, prepared.items
        new_hash, return_period = prepared.new_hash, current["return_period"]
        updated["review_notes"] = refresh_notes(
            current.get("review_notes", ""), updated, return_period, include_amounts=prepared.money_changed
        )
        columns = (*cleaned, "record_hash", "review_notes", *(("items_json",) if new_items is not None else ()))
        for frame, mask, path in ((canonical, in_canonical, canonical_file), (queue, in_queue, queue_file)):
            if "review_notes" not in frame.columns:
                frame["review_notes"] = ""
            for column in columns:
                frame.loc[mask, column] = updated[column]
            frame.to_csv(path, index=False)

        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        logged = {field: (current.get(field, ""), value) for field, value in cleaned.items()}
        if new_items is not None:
            logged["items_json"] = (current.get("items_json", ""), updated["items_json"])
        _log_edits(processed, [
            {
                "edited_at": stamp, "operator": operator, "old_hash": record_hash, "new_hash": new_hash,
                "field": field, "old_value": old, "new_value": new,
            }
            for field, (old, new) in logged.items()
        ])
        return new_hash

    raise ValueError("The bill could not be found.")
