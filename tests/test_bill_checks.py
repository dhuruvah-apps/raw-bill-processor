"""Tests for the bill checks: wrong-client exception and review notes."""
from __future__ import annotations

import json
from typing import Any

from gst_auto.pipeline import bill_checks

CLIENT = "33AABCT1234D1Z1"
VENDOR = "27AAPFU0939F1ZV"  # valid check character
OTHER = "29AAACB1234C1Z5"  # a different business
BAD_CHECK = "27AAPFU0939F1ZX"  # right shape, wrong check character


def bill(**overrides: object) -> dict[str, Any]:
    row: dict[str, Any] = {
        "client_gstin": CLIENT, "seller_gstin": VENDOR, "buyer_gstin": CLIENT,
        "counterparty_gstin": VENDOR, "invoice_date": "2026-11-07", "taxable_value": 1000,
        "items_json": json.dumps([{"item_description": "Widget", "taxable_value": 1000, "tax_rate": 18}]),
    }
    row.update(overrides)
    return row


# ---------- client_match ----------
def test_bill_for_this_client_is_fine_on_either_side() -> None:
    assert bill_checks.client_match(bill()) == ("", "")
    assert bill_checks.client_match(bill(seller_gstin=CLIENT, buyer_gstin=VENDOR)) == ("", "")


def test_bill_for_someone_else_is_an_exception() -> None:
    reason, note = bill_checks.client_match(bill(seller_gstin=VENDOR, buyer_gstin=OTHER))

    assert reason == f"WRONG_CLIENT(seller={VENDOR},buyer={OTHER},client={CLIENT})"
    assert note == ""


def test_one_missing_party_proves_nothing() -> None:
    assert bill_checks.client_match(bill(buyer_gstin="")) == ("", "")
    assert bill_checks.client_match(bill(seller_gstin=None)) == ("", "")
    assert bill_checks.client_match({"client_gstin": CLIENT}) == ("", "")


def test_a_misread_of_the_clients_own_gstin_is_a_note_not_an_exception() -> None:
    misread = "33AABCT1284D1Z1"  # one digit off

    reason, note = bill_checks.client_match(bill(buyer_gstin=misread))

    assert reason == ""
    assert "[CLIENT]" in note
    assert misread in note


def test_same_pan_different_registration_is_a_note() -> None:
    other_state_branch = "27AABCT1234D1Z4"  # same PAN AABCT1234D as the client

    reason, note = bill_checks.client_match(bill(buyer_gstin=other_state_branch))

    assert reason == ""
    assert "same PAN" in note


# ---------- identity_notes ----------
def test_clean_bill_has_no_identity_notes() -> None:
    assert bill_checks.identity_notes(bill(), "11-2026") == []


def test_check_character_failure_is_noted() -> None:
    (note,) = bill_checks.identity_notes(bill(counterparty_gstin=BAD_CHECK), "11-2026")

    assert note.startswith("[GSTIN]")
    assert BAD_CHECK in note


def test_invalid_shape_is_not_noted_because_it_is_already_an_exception() -> None:
    assert bill_checks.identity_notes(bill(counterparty_gstin="BADGSTIN"), "11-2026") == []


def test_date_outside_the_period_is_noted_in_both_directions() -> None:
    (earlier,) = bill_checks.identity_notes(bill(invoice_date="2026-10-30"), "11-2026")
    (later,) = bill_checks.identity_notes(bill(invoice_date="2026-12-01"), "11-2026")

    assert earlier.startswith("[DATE]")
    assert "2026-10-30" in earlier
    assert "2026-12-01" in later


def test_unreadable_date_or_period_adds_no_note() -> None:
    assert bill_checks.identity_notes(bill(invoice_date="NaT"), "11-2026") == []
    assert bill_checks.identity_notes(bill(), "not-a-period") == []


# ---------- amount_notes ----------
def test_items_that_do_not_add_up_are_noted() -> None:
    (note,) = bill_checks.amount_notes(bill(taxable_value=1500))

    assert note.startswith("[TOTALS]")


def test_discount_and_rounding_are_allowed_for() -> None:
    items = json.dumps([{"taxable_value": 1000, "tax_rate": 18}, {"taxable_value": 500, "tax_rate": 18}])

    assert bill_checks.amount_notes(bill(items_json=items, taxable_value=1400, discount=100)) == []
    assert bill_checks.amount_notes(bill(items_json=items, taxable_value=1501.5)) == []


def test_a_gst_rate_that_does_not_exist_is_noted_per_item() -> None:
    items = json.dumps([
        {"item_description": "Half rate", "taxable_value": 100, "tax_rate": 9},
        {"item_description": "Fine", "taxable_value": 100, "tax_rate": 18},
    ])

    (note,) = bill_checks.amount_notes(bill(items_json=items, taxable_value=200))

    assert note.startswith("[RATE]")
    assert "Half rate" in note
    assert "9%" in note


def test_missing_or_broken_items_are_ignored() -> None:
    assert bill_checks.amount_notes(bill(items_json="")) == []
    assert bill_checks.amount_notes(bill(items_json="{not json")) == []
    assert bill_checks.amount_notes(bill(items_json='"text"')) == []


# ---------- review_notes / refresh ----------
def test_review_notes_combine_all_findings_in_order() -> None:
    notes = bill_checks.review_notes(
        bill(counterparty_gstin=BAD_CHECK, invoice_date="2026-10-30", taxable_value=1500),
        "11-2026",
        gstin_note="[FIXED] something",
    )

    tags = [part.split("]")[0] + "]" for part in notes.split(bill_checks.NOTE_SEPARATOR)]
    assert tags == ["[FIXED]", "[GSTIN]", "[DATE]", "[TOTALS]"]
    assert bill_checks.review_notes(bill(), "11-2026") == ""


def test_refresh_replaces_only_notes_about_the_edited_details() -> None:
    existing = bill_checks.NOTE_SEPARATOR.join([
        "[FIXED] old fix", "[GSTIN] old gstin note", "[DATE] old date note", "[TOTALS] keep me", "[CLIENT] keep me too",
    ])

    refreshed = bill_checks.refresh_identity_notes(existing, bill(), "11-2026")

    assert refreshed == "[TOTALS] keep me" + bill_checks.NOTE_SEPARATOR + "[CLIENT] keep me too"
    still_wrong = bill_checks.refresh_identity_notes(existing, bill(counterparty_gstin=BAD_CHECK), "11-2026")
    assert still_wrong.startswith("[GSTIN]")
    assert "keep me" in still_wrong
