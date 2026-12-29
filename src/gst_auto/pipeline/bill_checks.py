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
from datetime import datetime

from gst_auto.core import app_settings
from gst_auto.core.gstin import GSTIN_REGEX, verify_gstin_checksum
from gst_auto.models import Bill, as_text

NOTE_SEPARATOR = " | "
IDENTITY_TAGS = ("[GSTIN]", "[DATE]", "[FIXED]")  # notes that depend on the details an operator can edit
AMOUNT_TAGS = ("[TOTALS]", "[RATE]")  # notes that depend on the amounts and items an operator can edit
GUESS_TAG = "[INFERRED]"  # a GST rate or HSN/SAC was guessed from an item name; cleared only by the operator's check
CLOSE_GSTIN_RATIO = 0.85  # a GSTIN this similar to the client's is probably a misread of it
MAX_RATE_NOTES = 3


def _clean(value: str) -> str:
    return as_text(value).upper()


def client_match(bill: Bill) -> tuple[str, str]:
    """Does the bill belong to this client? Returns ``(exception_reason, note)``; both empty when fine.

    Judged only when both parties' GSTINs were read, because a bill with one side missing proves nothing.
    """
    client = _clean(bill.client_gstin)
    seller = _clean(bill.seller_gstin)
    buyer = _clean(bill.buyer_gstin)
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


def identity_notes(bill: Bill) -> list[str]:
    """Notes about the party GSTIN and the invoice date."""
    notes: list[str] = []
    gstin = _clean(bill.counterparty_gstin)
    if GSTIN_REGEX.match(gstin) and not verify_gstin_checksum(gstin):
        notes.append(
            f"[GSTIN] {gstin} failed the check-character test, so it may have been misread. "
            "Verify it against the bill or edit it."
        )

    try:
        invoice_date = datetime.strptime(bill.invoice_date, "%Y-%m-%d")
        month, year = (int(part) for part in bill.return_period.split("-", 1))
    except ValueError:
        return notes  # an unreadable date is already an exception; an odd period name proves nothing
    if (invoice_date.year, invoice_date.month) != (year, month):
        notes.append(
            f"[DATE] Invoice date {invoice_date:%Y-%m-%d} is outside the return period {bill.return_period}."
        )
    return notes


def amount_notes(bill: Bill) -> list[str]:
    """Notes about line items that do not add up or use a GST rate that does not exist."""
    notes: list[str] = []

    items_taxable = sum(item.taxable_value for item in bill.items)
    taxable = bill.amounts.taxable_value
    expected = items_taxable - bill.discount
    tolerance = max(
        app_settings.number("item_total_tolerance"), app_settings.number("item_total_tolerance_pct") / 100 * taxable,
    )
    if items_taxable > 0 and taxable > 0 and abs(expected - taxable) > tolerance:
        notes.append(
            f"[TOTALS] The line items add up to {expected:.2f} but the bill's taxable value is {taxable:.2f}. "
            "Some items may be missing or misread."
        )

    rates = app_settings.numbers("gst_rates")
    bad_rates = [
        (item.item_description or "item", item.tax_rate)
        for item in bill.items
        if item.tax_rate > 0 and not any(abs(item.tax_rate - valid) < 0.01 for valid in rates)
    ]
    notes.extend(
        f"[RATE] '{name}' has a GST rate of {rate:g}%, which is not a standard GST rate."
        for name, rate in bad_rates[:MAX_RATE_NOTES]
    )
    return notes


def guess_note(bill: Bill) -> str:
    """The note for items whose GST rate or HSN/SAC was guessed from their name (empty when none was)."""
    if not bill.guessed_items:
        return ""
    return (
        f"{GUESS_TAG} The GST rate or HSN/SAC of {bill.guessed_items} was guessed from the item name, not read from "
        "the bill. Check it in Edit Bill and confirm before approving."
    )


def has_guess(notes: str) -> bool:
    """Whether review notes still hold an unconfirmed guess."""
    return any(note.startswith(GUESS_TAG) for note in notes.split(NOTE_SEPARATOR))


def without_guess(notes: str) -> str:
    """The review notes without the guess note: the operator has checked the rates and codes."""
    return NOTE_SEPARATOR.join(note for note in notes.split(NOTE_SEPARATOR) if note and not note.startswith(GUESS_TAG))


def review_notes(bill: Bill, gstin_note: str = "") -> str:
    """All review notes for a bill, joined for storing in one column. `gstin_note` is the note from an
    automatic GSTIN fix, if one was made."""
    _, client_note = client_match(bill)
    parts = [gstin_note, client_note, guess_note(bill), *identity_notes(bill), *amount_notes(bill)]
    return NOTE_SEPARATOR.join(part for part in parts if part)


def refresh_notes(existing: str, bill: Bill, *, include_amounts: bool = False) -> str:
    """After an operator edits a bill: drop the old notes about what changed and add fresh ones.

    Notes about the GSTIN and date are always redone; those about totals and GST rates only when the
    amounts or items were edited (the original discount is not stored, so redoing them blindly could add a
    false alarm to a bill whose amounts were not touched)."""
    tags = (*IDENTITY_TAGS, *AMOUNT_TAGS) if include_amounts else IDENTITY_TAGS
    kept = [note for note in existing.split(NOTE_SEPARATOR) if note and not note.startswith(tags)]
    fresh = [*identity_notes(bill), *(amount_notes(bill) if include_amounts else [])]
    return NOTE_SEPARATOR.join([*fresh, *kept])