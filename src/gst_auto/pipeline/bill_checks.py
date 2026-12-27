"""Checks on an extracted bill that decide whether it needs a second look.

Two levels, because an exception hides a bill from the operator's review queue:

* **Exception** (``client_match``): the bill cannot be right for this client, so it must not be queued.
* **Review note** (``review_notes``): the bill is probably usable but something looks off. It still reaches
  the review screen, with the note shown to the operator, who can correct the details or reject it.

Every review note starts with a ``[TAG]`` so notes about details the operator edits can be refreshed
without disturbing the others.
"""
from __future__ import annotations

import difflib
import json
from datetime import datetime
from typing import TYPE_CHECKING, Any, cast

import pandas as pd

from gst_auto.core.gstin import GSTIN_REGEX, VALID_GST_RATES, verify_gstin_checksum

if TYPE_CHECKING:
    from collections.abc import Mapping

    Row = pd.Series[Any] | Mapping[str, object]

NOTE_SEPARATOR = " | "
IDENTITY_TAGS = ("[GSTIN]", "[DATE]", "[FIXED]")  # notes that depend on the details an operator can edit
AMOUNT_TAGS = ("[TOTALS]", "[RATE]")  # notes that depend on the amounts and items an operator can edit
CLOSE_GSTIN_RATIO = 0.85  # a GSTIN this similar to the client's is probably a misread of it
ITEM_TOTAL_TOLERANCE = 2.0
ITEM_TOTAL_TOLERANCE_PCT = 0.005
MAX_RATE_NOTES = 3


def _clean(value: object) -> str:
    if value is None or (pd.api.types.is_scalar(value) and bool(pd.isna(value))):
        return ""
    text = str(value).strip().upper()
    return "" if text in {"NAN", "NONE", "NULL"} else text


def _number(value: object) -> float:
    try:
        number = float(str(value).replace(",", "").strip() or 0)
    except ValueError:
        return 0.0
    return 0.0 if number != number else number  # NaN


def client_match(row: Row) -> tuple[str, str]:
    """Does the bill belong to this client? Returns ``(exception_reason, note)``; both empty when fine.

    Judged only when both parties' GSTINs were read, because a bill with one side missing proves nothing.
    """
    client = _clean(row.get("client_gstin"))
    seller = _clean(row.get("seller_gstin"))
    buyer = _clean(row.get("buyer_gstin"))
    if not (client and seller and buyer) or client in {seller, buyer}:
        return "", ""

    for gstin in (seller, buyer):
        if difflib.SequenceMatcher(None, gstin, client).ratio() >= CLOSE_GSTIN_RATIO:
            return "", (
                f"[CLIENT] GSTIN {gstin} on the bill is almost the client's GSTIN {client}. "
                "Check that it was read correctly."
            )
    pan = client[2:12]
    if len(client) == 15 and any(len(g) == 15 and g[2:12] == pan for g in (seller, buyer)):
        return "", (
            "[CLIENT] The bill is for a different GST registration of the same business (same PAN). "
            "Check that it belongs to this client."
        )
    return f"WRONG_CLIENT(seller={seller},buyer={buyer},client={client})", ""


def identity_notes(row: Row, return_period: str) -> list[str]:
    """Notes about the party GSTIN and the invoice date."""
    notes: list[str] = []
    gstin = _clean(row.get("counterparty_gstin"))
    if GSTIN_REGEX.match(gstin) and not verify_gstin_checksum(gstin):
        notes.append(
            f"[GSTIN] {gstin} failed the check-character test, so it may have been misread. "
            "Verify it against the bill or edit it."
        )

    try:
        invoice_date = datetime.strptime(str(row.get("invoice_date", "")).strip(), "%Y-%m-%d")
        month, year = (int(part) for part in return_period.split("-", 1))
    except ValueError:
        return notes  # an unreadable date is already an exception; an odd period name proves nothing
    if (invoice_date.year, invoice_date.month) != (year, month):
        notes.append(
            f"[DATE] Invoice date {invoice_date:%Y-%m-%d} is outside the return period {return_period}."
        )
    return notes


def _items(row: Row) -> list[dict[str, Any]]:
    try:
        items = json.loads(str(row.get("items_json") or "[]"))
    except (json.JSONDecodeError, TypeError):
        return []
    if not isinstance(items, list):
        return []
    return [cast("dict[str, Any]", item) for item in cast("list[object]", items) if isinstance(item, dict)]


def amount_notes(row: Row) -> list[str]:
    """Notes about line items that do not add up or use a GST rate that does not exist."""
    notes: list[str] = []
    items = _items(row)

    items_taxable = sum(_number(item.get("taxable_value")) for item in items)
    taxable = _number(row.get("taxable_value"))
    expected = items_taxable - _number(row.get("discount"))
    tolerance = max(ITEM_TOTAL_TOLERANCE, ITEM_TOTAL_TOLERANCE_PCT * taxable)
    if items_taxable > 0 and taxable > 0 and abs(expected - taxable) > tolerance:
        notes.append(
            f"[TOTALS] The line items add up to {expected:.2f} but the bill's taxable value is {taxable:.2f}. "
            "Some items may be missing or misread."
        )

    bad_rates = [
        (item.get("item_description") or "item", _number(item.get("tax_rate")))
        for item in items
        if _number(item.get("tax_rate")) > 0
        and not any(abs(_number(item.get("tax_rate")) - valid) < 0.01 for valid in VALID_GST_RATES)
    ]
    notes.extend(
        f"[RATE] '{name}' has a GST rate of {rate:g}%, which is not a standard GST rate."
        for name, rate in bad_rates[:MAX_RATE_NOTES]
    )
    return notes


def review_notes(row: Row, return_period: str, gstin_note: str = "") -> str:
    """All review notes for a bill, joined for storing in one column. `gstin_note` is the note from an
    automatic GSTIN fix, if one was made."""
    _, client_note = client_match(row)
    parts = [gstin_note, client_note, *identity_notes(row, return_period), *amount_notes(row)]
    return NOTE_SEPARATOR.join(part for part in parts if part)


def refresh_notes(existing: str, row: Row, return_period: str, *, include_amounts: bool = False) -> str:
    """After an operator edits a bill: drop the old notes about what changed and add fresh ones.

    Notes about the GSTIN and date are always redone; those about totals and GST rates only when the
    amounts or items were edited (the original discount is not stored, so redoing them blindly could add a
    false alarm to a bill whose amounts were not touched)."""
    tags = (*IDENTITY_TAGS, *AMOUNT_TAGS) if include_amounts else IDENTITY_TAGS
    kept = [note for note in existing.split(NOTE_SEPARATOR) if note and not note.startswith(tags)]
    fresh = [*identity_notes(row, return_period), *(amount_notes(row) if include_amounts else [])]
    return NOTE_SEPARATOR.join([*fresh, *kept])


def refresh_identity_notes(existing: str, row: Row, return_period: str) -> str:
    """After an operator edits the GSTIN or date: drop the old notes about them and add fresh ones."""
    return refresh_notes(existing, row, return_period)
