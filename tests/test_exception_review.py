"""Tests for the held-bill (exceptions) workflow: list, release, move, discard, failed files."""
from __future__ import annotations

from typing import TYPE_CHECKING

import pandas as pd
import pytest

from gst_auto.core import exceptions_util
from gst_auto.pipeline import bill_review, exception_review, intake
from tests.sample_clients import (
    DEMO_CLIENT,
    HELD_PERIOD,
    HELD_VENDOR_GSTIN,
    SECOND_CLIENT,
    held_row,
    write_held,
)

if TYPE_CHECKING:
    from pathlib import Path

    from tests.sample_clients import Workspace

CLIENT_A = DEMO_CLIENT  # C999, Tamil Nadu
CLIENT_B = SECOND_CLIENT  # C200, Maharashtra
CLIENT_C = {**DEMO_CLIENT, "client_code": "C300", "legal_name": "Third Ltd", "gstin": "07AAACR5055K1Z4"}
A, B = CLIENT_A["gstin"], CLIENT_B["gstin"]
VENDOR = HELD_VENDOR_GSTIN
PERIOD = HELD_PERIOD


@pytest.fixture
def clients(workspace: Workspace) -> Workspace:
    workspace.bind(bill_review)
    workspace.bind(intake)
    workspace.write_master(CLIENT_A, CLIENT_B, CLIENT_C)
    for client in (CLIENT_A, CLIENT_B):
        workspace.period_dir(client)
    return workspace


def _dir(workspace: Workspace, client: dict[str, str]) -> Path:
    return workspace.period_dir(client)


def archive_original(workspace: Workspace, client: dict[str, str], name: str = "bill.png") -> Path:
    archive = _dir(workspace, client) / "02_Processed" / "raw_archive"
    archive.mkdir(parents=True, exist_ok=True)
    path = archive / name
    path.write_bytes(b"original bill")
    return path


def canonical(workspace: Workspace, client: dict[str, str]) -> pd.DataFrame:
    return pd.read_csv(_dir(workspace, client) / "02_Processed" / "canonical_ready.csv", dtype=str, keep_default_na=False)


def action_log(workspace: Workspace, client: dict[str, str]) -> pd.DataFrame:
    return pd.read_csv(_dir(workspace, client) / "03_Exceptions" / exception_review.ACTION_LOG, dtype=str,
                       keep_default_na=False)


# ---------- listing ----------
def test_explain_reasons_uses_plain_language_and_keeps_the_figures() -> None:
    text = exception_review.explain_reasons("MISSING_INVOICE_NO; MATH_MISMATCH(calc=1180.00,doc=2000.00); NEW_CODE")

    assert text == (
        "The invoice number is missing; The total does not equal the taxable value plus taxes "
        "(calc=1180.00,doc=2000.00); NEW_CODE"
    )


def test_listing_cleans_nan_like_values_and_adds_client_context(clients: Workspace) -> None:
    write_held(clients, CLIENT_A, held_row("", invoice_date="NaT", counterparty_name="nan"))

    (held,) = exception_review.list_exceptions(PERIOD)

    assert (held.bill.invoice_date, held.bill.counterparty_name, held.client_code) == ("", "", "C999")
    assert held.reason_text == "The invoice number is missing"
    assert held.period_dir == _dir(clients, CLIENT_A)
    assert exception_review.count_open(PERIOD) == 1


# ---------- the real flow: a wrong-client bill is held with the GSTINs printed on it ----------
def _drop_wrong_client_bill(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> str:
    bill = {
        "voucher_type": "INV", "seller_gstin": VENDOR, "buyer_gstin": B, "supply_direction": "PURCHASE",
        "invoice_no": "W-1", "invoice_date": "2026-11-07", "pos_state_code": "27", "place_of_supply_printed": True,
        "is_continuation": False, "seller_name": "Vendor Traders", "buyer_name": "Second Ltd",
        "items": [{"item_description": "Widget", "taxable_value": 1000, "tax_rate": 18}],
        "taxable_value": 1000, "cgst": 0, "sgst": 0, "igst": 180, "cess": 0, "grand_total": 1180,
    }
    monkeypatch.setattr(intake, "call_gemini_with_retry", lambda **_: {"invoices": [bill]})
    folder = _dir(workspace, CLIENT_A)
    (folder / "01_Raw_Uploads").mkdir(exist_ok=True)
    upload = folder / "01_Raw_Uploads" / "purchase_scan.png"
    upload.write_bytes(b"fake image")

    intake.process_single_file(upload)

    return intake.make_hash(A, "PURCHASE", VENDOR, "W-1", PERIOD)  # what the held bill is keyed by


def test_a_wrong_client_bill_is_held_together_with_who_is_on_it(clients: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    _drop_wrong_client_bill(clients, monkeypatch)

    (held,) = exception_review.list_exceptions(PERIOD)

    assert held.reason_text.startswith("The bill is for a different business than this client")
    bill = held.bill
    assert (bill.seller_gstin, bill.buyer_gstin, bill.buyer_name) == (VENDOR, B, "Second Ltd")
    assert exception_review.suggest_target(PERIOD, held) == "C200"


def test_moving_sends_the_bill_and_its_original_to_the_right_client(
    clients: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _drop_wrong_client_bill(clients, monkeypatch)
    (held,) = exception_review.list_exceptions(PERIOD)

    result = exception_review.move_exception(PERIOD, "C999", held.record_hash, "C200", "Op")

    assert result.released is True
    assert result.reasons == []
    moved = canonical(clients, CLIENT_B).iloc[0]
    assert (moved["client_gstin"], moved["supply_direction"], moved["counterparty_gstin"]) == (B, "PURCHASE", VENDOR)
    assert moved["counterparty_name"] == "Vendor Traders"  # the seller, now that B is the buyer
    assert moved["record_hash"] == intake.make_hash(B, "PURCHASE", VENDOR, "W-1", PERIOD) == result.record_hash
    assert moved["review_notes"].startswith("[MOVED] Moved here from client C999")
    assert "place of supply" in moved["review_notes"]

    assert not (_dir(clients, CLIENT_A) / "03_Exceptions" / "intake_exceptions.csv").exists()  # no longer blocks A
    assert not (_dir(clients, CLIENT_A) / "02_Processed" / "raw_archive" / "purchase_scan.png").exists()
    assert (_dir(clients, CLIENT_B) / "02_Processed" / "raw_archive" / "purchase_scan.png").read_bytes() == b"fake image"
    assert action_log(clients, CLIENT_A)["action"].tolist() == ["MOVED"]
    assert action_log(clients, CLIENT_B)["action"].tolist() == ["RECEIVED"]
    assert bill_review.queue_processed_bills(PERIOD)  # it reaches B's review queue


def test_a_sale_is_recognised_when_the_target_is_the_seller(clients: Workspace) -> None:
    write_held(clients, CLIENT_A, held_row("S-1", seller_gstin=B, buyer_gstin=VENDOR, seller_name="Second Ltd",
                                           buyer_name="Customer Co", exception_reason="WRONG_CLIENT(x)"))

    exception_review.move_exception(PERIOD, "C999", held_row("S-1")["record_hash"], "C200")

    moved = canonical(clients, CLIENT_B).iloc[0]
    assert (moved["supply_direction"], moved["counterparty_gstin"], moved["counterparty_name"]) == (
        "SALES", VENDOR, "Customer Co")


def test_a_file_with_other_bills_still_here_keeps_its_original(clients: Workspace) -> None:
    original = archive_original(clients, CLIENT_A)
    write_held(clients, CLIENT_A, held_row("M-1", exception_reason="WRONG_CLIENT(x)", buyer_gstin=B),
               held_row("M-2", exception_reason="MISSING_INVOICE_NO"))

    exception_review.move_exception(PERIOD, "C999", held_row("M-1")["record_hash"], "C200")

    assert original.exists()  # M-2 still needs it to be shown
    assert (_dir(clients, CLIENT_B) / "02_Processed" / "raw_archive" / "bill.png").exists()
    assert [h.bill.invoice_no for h in exception_review.list_exceptions(PERIOD)] == ["M-2"]


@pytest.mark.parametrize(("target", "overrides", "message"), [
    ("C999", {}, "different client"),
    ("C300", {}, "does not belong to that client"),
    ("C999x", {}, "not found in the master data"),
    ("C200", {"seller_gstin": "", "buyer_gstin": ""}, "does not record the GSTINs"),
])
def test_unsafe_moves_are_refused_and_change_nothing(
    clients: Workspace, target: str, overrides: dict[str, str], message: str
) -> None:
    row = held_row("M-1", **{"buyer_gstin": B, "exception_reason": "WRONG_CLIENT(x)", **overrides})
    folder = write_held(clients, CLIENT_A, row)
    before = (folder / "intake_exceptions.csv").read_bytes()

    with pytest.raises(ValueError, match=message):
        exception_review.move_exception(PERIOD, "C999", row["record_hash"], target)

    assert (folder / "intake_exceptions.csv").read_bytes() == before


def test_a_move_is_refused_when_the_target_already_has_the_invoice(clients: Workspace) -> None:
    row = held_row("M-1", buyer_gstin=B, exception_reason="WRONG_CLIENT(x)")
    write_held(clients, CLIENT_A, row)
    exception_review.move_exception(PERIOD, "C999", row["record_hash"], "C200")
    write_held(clients, CLIENT_A, row)  # the same bill turns up again in A's folder

    with pytest.raises(ValueError, match="already has this invoice"):
        exception_review.move_exception(PERIOD, "C999", row["record_hash"], "C200")


def test_a_moved_bill_that_fails_a_check_for_the_new_client_is_held_there(clients: Workspace) -> None:
    row = held_row("M-1", buyer_gstin=B, taxable_value="0", grand_total="180", exception_reason="WRONG_CLIENT(x)")
    write_held(clients, CLIENT_A, row)

    result = exception_review.move_exception(PERIOD, "C999", row["record_hash"], "C200")

    assert result.released is False
    assert result.reasons == ["The taxable value is zero or negative"]
    held = pd.read_csv(_dir(clients, CLIENT_B) / "03_Exceptions" / "intake_exceptions.csv", dtype=str,
                       keep_default_na=False)
    assert held["client_gstin"].tolist() == [B]
    assert not (_dir(clients, CLIENT_B) / "02_Processed" / "canonical_ready.csv").exists()


# ---------- fix and release ----------
def test_a_corrected_bill_is_released_with_a_note_and_stops_blocking(clients: Workspace) -> None:
    row = held_row("")  # no invoice number
    folder = write_held(clients, CLIENT_A, row)

    new_hash = exception_review.release_exception(PERIOD, "C999", row["record_hash"], {"invoice_no": " INV-77 "}, "Op")

    assert new_hash == intake.make_hash(A, "PURCHASE", VENDOR, "INV-77", PERIOD)
    released = canonical(clients, CLIENT_A).iloc[0]
    assert (released["invoice_no"], released["record_hash"]) == ("INV-77", new_hash)
    assert released["review_notes"].startswith("[RELEASED] Was held back (The invoice number is missing)")
    assert "released by Op" in released["review_notes"]
    assert list(canonical(clients, CLIENT_A).columns) == intake.CANONICAL_COLUMNS
    assert not (folder / "intake_exceptions.csv").exists()
    log = action_log(clients, CLIENT_A).iloc[0]
    assert (log["action"], log["new_hash"], log["note"]) == ("RELEASED", new_hash, "Changed: invoice_no")
    assert bill_review.queue_processed_bills(PERIOD)


def test_a_guess_noted_on_a_held_bill_stays_after_release_until_the_operator_confirms(clients: Workspace) -> None:
    guess = "[INFERRED] The GST rate or HSN/SAC of Cake was guessed from the item name, not read from the bill."
    unchecked, checked = held_row("A-1", review_notes=guess), held_row("A-2", review_notes=guess)
    write_held(clients, CLIENT_A, unchecked, checked)

    exception_review.release_exception(PERIOD, "C999", unchecked["record_hash"], {}, "Op")
    exception_review.release_exception(PERIOD, "C999", checked["record_hash"], {"confirm_guess": "Y"}, "Op")

    released = canonical(clients, CLIENT_A).set_index("invoice_no")["review_notes"]
    assert guess in released["A-1"]
    assert "[INFERRED]" not in released["A-2"] and "[RELEASED]" in released["A-2"]


def test_a_bill_that_still_fails_is_refused_with_every_remaining_reason(clients: Workspace) -> None:
    row = held_row("", taxable_value="0", grand_total="180", exception_reason="MISSING_INVOICE_NO; ZERO_OR_NEGATIVE_TAXABLE")
    folder = write_held(clients, CLIENT_A, row)
    before = (folder / "intake_exceptions.csv").read_bytes()

    with pytest.raises(ValueError, match="still cannot be released") as error:
        exception_review.release_exception(PERIOD, "C999", row["record_hash"], {"invoice_no": "INV-1"})

    assert "- The taxable value is zero or negative" in str(error.value)
    assert "invoice number" not in str(error.value)  # the corrected part is no longer listed
    assert (folder / "intake_exceptions.csv").read_bytes() == before
    assert not (_dir(clients, CLIENT_A) / "02_Processed" / "canonical_ready.csv").exists()


def test_a_missing_direction_can_be_set_and_changes_the_bill_id(clients: Workspace) -> None:
    row = held_row("D-1", supply_direction="UNKNOWN", exception_reason="AMBIGUOUS_SUPPLY_DIRECTION")
    write_held(clients, CLIENT_A, row)

    new_hash = exception_review.release_exception(PERIOD, "C999", row["record_hash"], {"supply_direction": "purchase"})

    assert new_hash == intake.make_hash(A, "PURCHASE", VENDOR, "D-1", PERIOD)
    assert canonical(clients, CLIENT_A).iloc[0]["supply_direction"] == "PURCHASE"


def test_money_corrections_follow_the_same_rules_as_review(clients: Workspace) -> None:
    row = held_row("T-1", grand_total="9999", exception_reason="MATH_MISMATCH(calc=1180.00,doc=9999.00)")
    write_held(clients, CLIENT_A, row)

    with pytest.raises(ValueError, match="does not equal the taxable value plus taxes"):
        exception_review.release_exception(PERIOD, "C999", row["record_hash"], {"grand_total": "5000"})

    exception_review.release_exception(PERIOD, "C999", row["record_hash"], {"grand_total": "1180"})
    assert canonical(clients, CLIENT_A).iloc[0]["grand_total"] == "1180.00"


def test_a_wrong_client_bill_cannot_be_released_by_editing(clients: Workspace) -> None:
    row = held_row("W-1", buyer_gstin=B, exception_reason="WRONG_CLIENT(x)")
    write_held(clients, CLIENT_A, row)

    with pytest.raises(ValueError, match="different business than this client"):
        exception_review.release_exception(PERIOD, "C999", row["record_hash"], {"invoice_no": "W-2"})


def test_releasing_a_duplicate_of_a_processed_bill_is_refused(clients: Workspace) -> None:
    row = held_row("DUP-1")
    write_held(clients, CLIENT_A, row)
    exception_review.release_exception(PERIOD, "C999", row["record_hash"], {})
    write_held(clients, CLIENT_A, row)

    with pytest.raises(ValueError, match="already in the processed bills"):
        exception_review.release_exception(PERIOD, "C999", row["record_hash"], {})


def test_an_already_handled_bill_cannot_be_acted_on_twice(clients: Workspace) -> None:
    row = held_row("X-1")
    write_held(clients, CLIENT_A, row)
    exception_review.release_exception(PERIOD, "C999", row["record_hash"], {})

    for action in (
        lambda: exception_review.release_exception(PERIOD, "C999", row["record_hash"], {}),
        lambda: exception_review.discard_exception(PERIOD, "C999", row["record_hash"], "x"),
        lambda: exception_review.move_exception(PERIOD, "C999", row["record_hash"], "C200"),
    ):
        with pytest.raises(ValueError, match="could not be found"):
            action()


# ---------- discard ----------
def test_discarding_needs_a_reason_logs_it_and_keeps_the_original(clients: Workspace) -> None:
    original = archive_original(clients, CLIENT_A)
    row = held_row("N-1", exception_reason="INVALID_DATE")
    folder = write_held(clients, CLIENT_A, row)

    with pytest.raises(ValueError, match="Enter a reason"):
        exception_review.discard_exception(PERIOD, "C999", row["record_hash"], "  ")
    assert (folder / "intake_exceptions.csv").exists()

    exception_review.discard_exception(PERIOD, "C999", row["record_hash"], "Not an invoice, a delivery note", "Op")

    assert not (folder / "intake_exceptions.csv").exists()
    assert original.exists()
    assert not (_dir(clients, CLIENT_A) / "02_Processed" / "canonical_ready.csv").exists()  # never processed
    log = action_log(clients, CLIENT_A).iloc[0]
    assert (log["action"], log["note"], log["operator"], log["original_reason"]) == (
        "DISCARDED", "Not an invoice, a delivery note", "Op", "INVALID_DATE")


def test_discarding_one_bill_leaves_the_others(clients: Workspace) -> None:
    write_held(clients, CLIENT_A, held_row("A-1"), held_row("A-2"))

    exception_review.discard_exception(PERIOD, "C999", held_row("A-1")["record_hash"], "duplicate")

    assert [h.bill.invoice_no for h in exception_review.list_exceptions(PERIOD)] == ["A-2"]


# ---------- files that failed to read ----------
def _fail_file(workspace: Workspace, name: str = "scan.pdf") -> Path:
    folder = _dir(workspace, CLIENT_A) / "03_Exceptions"
    folder.mkdir(exist_ok=True)
    (folder / f"FAILED_{name}").write_bytes(b"pdf")
    exceptions_util.record_intake_failure(folder, name, "429 rate limit")
    return folder


def test_failed_files_are_listed_with_their_error(clients: Workspace) -> None:
    _fail_file(clients)

    (row,) = exception_review.list_failed_files(PERIOD)

    assert (row["source_file"], row["error"], row["client_code"], row["has_file"]) == (
        "scan.pdf", "429 rate limit", "C999", "yes")
    assert exception_review.count_open(PERIOD) == 1


def test_a_failed_file_can_be_set_aside_with_a_reason(clients: Workspace) -> None:
    folder = _fail_file(clients)

    with pytest.raises(ValueError, match="Enter a reason"):
        exception_review.discard_failed_file(PERIOD, "C999", "scan.pdf", "")
    exception_review.discard_failed_file(PERIOD, "C999", "scan.pdf", "Blank page", "Op")

    assert exception_review.list_failed_files(PERIOD) == []
    assert not (folder / "FAILED_scan.pdf").exists()
    assert (folder / "discarded" / "scan.pdf").read_bytes() == b"pdf"  # set aside, not deleted
    assert action_log(clients, CLIENT_A).iloc[0]["note"] == "Blank page"
    with pytest.raises(ValueError, match="could not be found"):
        exception_review.discard_failed_file(PERIOD, "C999", "scan.pdf", "again")


def test_action_log_survives_when_the_held_file_is_removed(clients: Workspace) -> None:
    row = held_row("L-1")
    folder = write_held(clients, CLIENT_A, row)
    exception_review.discard_exception(PERIOD, "C999", row["record_hash"], "mistake")

    assert not (folder / "intake_exceptions.csv").exists()
    assert (folder / exception_review.ACTION_LOG).exists()
    assert action_log(clients, CLIENT_A).columns.tolist() == exception_review.ACTION_COLUMNS


def test_held_bills_of_other_periods_are_not_listed(clients: Workspace) -> None:
    write_held(clients, CLIENT_A, held_row("P-1"))

    assert exception_review.list_exceptions("12-2026") == []
