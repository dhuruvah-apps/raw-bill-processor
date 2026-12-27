"""Operator corrections to a queued bill: GSTIN, party name, invoice number and invoice date.

These are the details most often misread from a photo. The correction is written to both the canonical bill
file (the source of truth the queue is rebuilt from) and the approval queue, and every change is logged to
``bill_edits.csv`` beside them for audit. Amounts and line items are not editable here.
"""
from __future__ import annotations

import csv
from datetime import datetime
from typing import TYPE_CHECKING

import pandas as pd

from gst_auto.core.gstin import GSTIN_REGEX
from gst_auto.pipeline import bill_review
from gst_auto.pipeline.bill_checks import refresh_identity_notes
from gst_auto.pipeline.intake import make_hash, parse_mixed_dates

if TYPE_CHECKING:
    from pathlib import Path

EDITABLE_FIELDS = ("counterparty_gstin", "counterparty_name", "invoice_no", "invoice_date")
EDIT_LOG = "bill_edits.csv"
EDIT_LOG_COLUMNS = ["edited_at", "operator", "old_hash", "new_hash", "field", "old_value", "new_value"]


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
    return value


def _log_edits(processed_dir: Path, rows: list[dict[str, str]]) -> None:
    log = processed_dir / EDIT_LOG
    is_new = not log.exists()
    with open(log, "a", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=EDIT_LOG_COLUMNS)
        if is_new:
            writer.writeheader()
        writer.writerows(rows)


def update_bill(period: str, record_hash: str, changes: dict[str, str], operator: str = "") -> str:
    """Apply corrections to one pending bill and return its (possibly new) record hash.

    The hash is made from the GSTIN and invoice number, so correcting either changes it. Raises
    ValueError for a value that is not acceptable, a bill that is no longer pending, or a correction that
    would duplicate another bill.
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

        cleaned = {field: _clean_value(field, value) for field, value in changes.items()}
        cleaned = {field: value for field, value in cleaned.items() if value != current.get(field, "")}
        if not cleaned:
            return record_hash

        updated = {**current, **cleaned}
        return_period = current["return_period"]
        new_hash = make_hash(
            current["client_gstin"], current["supply_direction"],
            updated["counterparty_gstin"], updated["invoice_no"], return_period,
        )
        if new_hash != record_hash and (canonical["record_hash"] == new_hash).any():
            raise ValueError(
                "Another bill with the same GSTIN and invoice number already exists for this period."
            )
        updated["record_hash"] = new_hash
        updated["review_notes"] = refresh_identity_notes(current.get("review_notes", ""), updated, return_period)

        columns = (*cleaned, "record_hash", "review_notes")
        for frame, mask, path in ((canonical, in_canonical, canonical_file), (queue, in_queue, queue_file)):
            if "review_notes" not in frame.columns:
                frame["review_notes"] = ""
            for column in columns:
                frame.loc[mask, column] = updated[column]
            frame.to_csv(path, index=False)

        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        _log_edits(processed, [
            {
                "edited_at": stamp, "operator": operator, "old_hash": record_hash, "new_hash": new_hash,
                "field": field, "old_value": current.get(field, ""), "new_value": value,
            }
            for field, value in cleaned.items()
        ])
        return new_hash

    raise ValueError("The bill could not be found.")
