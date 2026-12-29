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
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING, cast

import pandas as pd

from gst_auto.core.gstin import GSTIN_REGEX, VALID_STATE_CODES
from gst_auto.core.log_config import audit
from gst_auto.models import Bill, LineItem, PreparedEdit
from gst_auto.pipeline import bill_amounts, bill_review
from gst_auto.pipeline.bill_checks import has_guess, refresh_notes, without_guess
from gst_auto.pipeline.intake import make_hash, parse_mixed_dates

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
    from pathlib import Path

DETAIL_FIELDS = ("counterparty_gstin", "counterparty_name", "invoice_no", "invoice_date")
NOTE_FIELDS = ("original_invoice_no", "original_invoice_date", "against_b2cl")  # of a credit or debit note
EDITABLE_FIELDS = (*DETAIL_FIELDS, *NOTE_FIELDS, "hsn_sac", "pos_state_code", *bill_amounts.AMOUNT_FIELDS)
EXCEPTION_FIELDS = (*EDITABLE_FIELDS, "supply_direction")  # a held bill may also need its direction set
MONEY_FIELDS = (*bill_amounts.AMOUNT_FIELDS, "pos_state_code")  # changing these triggers the consistency rules
AMOUNT_LABELS = {
    "taxable_value": "Taxable value", "cgst": "CGST", "sgst": "SGST", "igst": "IGST", "cess": "Cess",
    "grand_total": "Total",
}
EDIT_LOG = "bill_edits.csv"
CONFIRM_GUESS = "confirm_guess"  # not a bill field: "Y" when the operator checked the rates and codes the tool guessed
EDIT_LOG_COLUMNS = ["edited_at", "operator", "old_hash", "new_hash", "field", "old_value", "new_value"]
NUMBER_TOLERANCE = 0.005


def split_confirmation(changes: Mapping[str, str]) -> tuple[dict[str, str], bool]:
    """The changes without the operator's confirmation, and whether they confirmed the guessed rates and codes."""
    rest = {field: value for field, value in changes.items() if field != CONFIRM_GUESS}
    return rest, changes.get(CONFIRM_GUESS, "").strip().upper().startswith("Y")


def _clean_gstin(value: str) -> str:
    value = "".join(value.upper().split())
    if value and not GSTIN_REGEX.match(value):
        raise ValueError("The GSTIN must be 15 characters in the standard format, e.g. 33AABCT1234D1Z1.")
    return value


def _clean_invoice_no(value: str) -> str:
    if not value:
        raise ValueError("The invoice number cannot be empty.")
    return value


def _clean_date(value: str) -> str:
    parsed = cast("object", parse_mixed_dates(pd.Series([value]))[0])  # may be NaN for a date nobody could read
    if not isinstance(parsed, str):
        raise ValueError("Enter the date as YYYY-MM-DD or DD-MM-YYYY.")
    return parsed


def _clean_optional_date(value: str) -> str:
    return _clean_date(value) if value else ""


def _clean_b2cl_answer(value: str) -> str:
    value = value.upper()[:1]
    if value not in {"", "Y", "N"}:
        raise ValueError("Answer Yes or No: was the original invoice a B2CL invoice?")
    return value


def _clean_amount(field: str) -> Callable[[str], str]:
    def clean(value: str) -> str:
        return bill_amounts.money(bill_amounts.parse_amount(value, AMOUNT_LABELS[field]))

    return clean


def _clean_state_code(value: str) -> str:
    value = value.zfill(2) if value else ""
    if value not in VALID_STATE_CODES:
        raise ValueError("The place of supply must be a valid 2-digit state code, e.g. 33.")
    return value


def _clean_direction(value: str) -> str:
    value = value.upper()
    if value not in {"SALES", "PURCHASE"}:
        raise ValueError("The supply direction must be SALES or PURCHASE.")
    return value


CLEANERS: dict[str, Callable[[str], str]] = {
    "counterparty_gstin": _clean_gstin,
    "invoice_no": _clean_invoice_no,
    "invoice_date": _clean_date,
    "original_invoice_date": _clean_optional_date,
    "against_b2cl": _clean_b2cl_answer,
    "pos_state_code": _clean_state_code,
    "hsn_sac": bill_amounts.clean_hsn,
    "supply_direction": _clean_direction,
    **{field: _clean_amount(field) for field in bill_amounts.AMOUNT_FIELDS},
}


def _clean_value(field: str, value: str) -> str:
    """The value as it is stored, or ValueError saying what is wrong with it. Fields without a rule are only trimmed."""
    value = value.strip()
    cleaner = CLEANERS.get(field)
    return cleaner(value) if cleaner else value


def _unchanged(field: str, new: str, old: str) -> bool:
    if field in bill_amounts.AMOUNT_FIELDS:
        try:
            return abs(float(old or 0) - float(new)) < NUMBER_TOLERANCE
        except ValueError:
            return False
    if field == "pos_state_code":
        return new == old.strip().zfill(2)
    return new == old


def _differs(old: float, new: float) -> bool:
    return abs(old - new) > NUMBER_TOLERANCE


def _same_item(old: LineItem, new: LineItem) -> bool:
    texts_match = (
        old.item_description.strip() == new.item_description.strip()
        and old.hsn_sac.strip() == new.hsn_sac.strip()
        and old.unit.strip() == new.unit.strip()
    )
    numbers = ((old.quantity, new.quantity), (old.rate, new.rate),
               (old.taxable_value, new.taxable_value), (old.tax_rate, new.tax_rate))
    return texts_match and not any(_differs(a, b) for a, b in numbers)


def _prepare_items(items: Sequence[Mapping[str, str]] | None, current: Bill) -> tuple[LineItem, ...] | None:
    """Validated line items, or None when they were not supplied or are the same as before."""
    if items is None:
        return None
    cleaned = tuple(bill_amounts.parse_item(item) for item in items)
    old = current.items
    if not cleaned and old:
        raise ValueError("A bill needs at least one line item.")
    if len(old) == len(cleaned) and all(_same_item(o, n) for o, n in zip(old, cleaned, strict=True)):
        return None
    return cleaned


def _merge_items(
    old_items: tuple[LineItem, ...], new_items: tuple[LineItem, ...], *, inter_state: bool
) -> tuple[LineItem, ...]:
    """Edited items keep what the form does not show (such as cess) and get their GST amounts redone when
    their taxable value or GST rate changed."""
    merged: list[LineItem] = []
    for index, item in enumerate(new_items):
        existing = old_items[index] if index < len(old_items) else None
        if existing is not None:
            item = replace(item, cgst=existing.cgst, sgst=existing.sgst, igst=existing.igst, cess=existing.cess)
        if (
            existing is None
            or _differs(existing.taxable_value, item.taxable_value)
            or _differs(existing.tax_rate, item.tax_rate)
        ):
            split = bill_amounts.item_tax(item.taxable_value, item.tax_rate, inter_state=inter_state)
            item = replace(item, cgst=split.cgst, sgst=split.sgst, igst=split.igst)
        merged.append(item)
    return tuple(merged)


def _check_amounts(bill: Bill, origin: str) -> None:
    """Refuse amounts that would leave the bill inconsistent."""
    amounts = bill.amounts
    errors: list[str] = []
    if amounts.taxable_value <= 0:
        errors.append("The taxable value must be greater than zero.")
    if amounts.grand_total <= 0:
        errors.append("The total must be greater than zero.")
    errors.extend(bill_amounts.tax_split_errors(amounts, bill.pos_state_code, origin))
    if amounts.grand_total > 0 and not bill_amounts.total_matches(amounts):
        errors.append(
            f"The total {amounts.grand_total:.2f} does not equal the taxable value plus taxes "
            f"({bill_amounts.parts_total(amounts):.2f})."
        )
    if errors:
        raise ValueError("\n".join(errors))


def _apply(bill: Bill, cleaned: Mapping[str, str]) -> Bill:
    """The bill with the cleaned (stored-form) values put in."""
    amounts = replace(bill.amounts, **{f: float(v) for f, v in cleaned.items() if f in bill_amounts.AMOUNT_FIELDS})
    return replace(
        bill,
        amounts=amounts,
        counterparty_gstin=cleaned.get("counterparty_gstin", bill.counterparty_gstin),
        counterparty_name=cleaned.get("counterparty_name", bill.counterparty_name),
        invoice_no=cleaned.get("invoice_no", bill.invoice_no),
        invoice_date=cleaned.get("invoice_date", bill.invoice_date),
        hsn_sac=cleaned.get("hsn_sac", bill.hsn_sac),
        pos_state_code=cleaned.get("pos_state_code", bill.pos_state_code),
        supply_direction=cleaned.get("supply_direction", bill.supply_direction),
        original_invoice_no=cleaned.get("original_invoice_no", bill.original_invoice_no),
        original_invoice_date=cleaned.get("original_invoice_date", bill.original_invoice_date),
        against_b2cl=cleaned.get("against_b2cl", bill.against_b2cl),
    )


def _log_edits(processed_dir: Path, rows: list[dict[str, str]]) -> None:
    log = processed_dir / EDIT_LOG
    is_new = not log.exists()
    with open(log, "a", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=EDIT_LOG_COLUMNS)
        if is_new:
            writer.writeheader()
        writer.writerows(rows)


def prepare_edit(
    current: Bill,
    changes: Mapping[str, str],
    items: Sequence[Mapping[str, str]] | None = None,
    *,
    taken_hashes: Collection[str] = (),
    editable: Iterable[str] = EDITABLE_FIELDS,
) -> PreparedEdit | None:
    """Validate a correction to one bill without writing anything. None when nothing changes.

    `changes` and `items` are the text typed into the edit form. `taken_hashes` are the record hashes already
    in use, so a correction cannot duplicate another bill.
    Raises ValueError for a value that is not acceptable or amounts that would be inconsistent.
    """
    unknown = set(changes) - set(editable)
    if unknown:
        raise ValueError(f"These details cannot be edited: {', '.join(sorted(unknown))}")

    stored = current.to_row()
    cleaned = {field: _clean_value(field, value) for field, value in changes.items()}
    cleaned = {f: v for f, v in cleaned.items() if not _unchanged(f, v, stored[f])}

    new_items = _prepare_items(items, current)
    if new_items is not None and "taxable_value" not in cleaned:
        from_items = bill_amounts.money(round(sum(item.taxable_value for item in new_items), 2))
        if not _unchanged("taxable_value", from_items, stored["taxable_value"]):
            cleaned["taxable_value"] = from_items
    if not cleaned and new_items is None:
        return None

    updated = _apply(current, cleaned)
    money_changed = new_items is not None or any(field in MONEY_FIELDS for field in cleaned)
    if money_changed:
        origin = bill_amounts.origin_state(updated.supply_direction, updated.client_gstin, updated.counterparty_gstin)
        if new_items is not None:
            inter_state = bill_amounts.is_inter_state(updated.pos_state_code, origin)
            updated = replace(updated, items=_merge_items(current.items, new_items, inter_state=inter_state))
        _check_amounts(updated, origin)

    new_hash = make_hash(
        updated.client_gstin, updated.supply_direction, updated.counterparty_gstin, updated.invoice_no,
        updated.return_period,
    )
    if new_hash != current.record_hash and new_hash in taken_hashes:
        raise ValueError("Another bill with the same GSTIN and invoice number already exists for this period.")
    return PreparedEdit(replace(updated, record_hash=new_hash), cleaned, new_items, money_changed, new_hash)


def update_bill(
    period: str,
    record_hash: str,
    changes: dict[str, str],
    operator: str = "",
    items: Sequence[Mapping[str, str]] | None = None,
) -> str:
    """Apply corrections to one pending bill and return its (possibly new) record hash.

    `changes` holds detail and amount fields; `items`, when given, is the complete new list of line items.
    When the items change, the taxable value is taken from them unless it is changed explicitly.

    The hash is made from the GSTIN and invoice number, so correcting either changes it. Raises ValueError
    for a value that is not acceptable, an inconsistent set of amounts, a bill that is no longer pending, or
    a correction that would duplicate another bill. Nothing is written in those cases.
    """
    changes, confirmed = split_confirmation(changes)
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
        stored = {str(k): str(v) for k, v in canonical.loc[in_canonical].iloc[0].items()}
        current = Bill.from_row(stored)

        prepared = prepare_edit(current, changes, items, taken_hashes=set(canonical["record_hash"]))
        checked = confirmed and has_guess(current.review_notes)  # the operator checked the guessed rates and codes
        if prepared is None and not checked:
            return record_hash
        cleaned = prepared.cleaned if prepared else {}
        new_items = prepared.items if prepared else None
        new_hash = prepared.new_hash if prepared else record_hash
        updated = replace(
            prepared.updated if prepared else current,
            review_notes=refresh_notes(
                current.review_notes, prepared.updated if prepared else current,
                include_amounts=bool(prepared and prepared.money_changed),
            ),
        )
        if checked:
            updated = replace(updated, review_notes=without_guess(updated.review_notes))
        written = updated.to_row()
        columns = (*cleaned, "record_hash", "review_notes", *(("items_json",) if new_items is not None else ()))
        for frame, mask, path in ((canonical, in_canonical, canonical_file), (queue, in_queue, queue_file)):
            if "review_notes" not in frame.columns:
                frame["review_notes"] = ""
            for column in columns:
                frame.loc[mask, column] = written[column]
            frame.to_csv(path, index=False)

        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        logged = {field: (stored.get(field, ""), value) for field, value in cleaned.items()}
        if new_items is not None:
            logged["items_json"] = (stored.get("items_json", ""), written["items_json"])
        if checked:
            logged["rate_and_hsn_checked"] = ("", "Y")
        _log_edits(processed, [
            {
                "edited_at": stamp, "operator": operator, "old_hash": record_hash, "new_hash": new_hash,
                "field": field, "old_value": old, "new_value": new,
            }
            for field, (old, new) in logged.items()
        ])
        audit("bill edited", period=period, bill=new_hash[:12], fields=",".join(logged), operator=operator or "-")
        return new_hash

    raise ValueError("The bill could not be found.")
