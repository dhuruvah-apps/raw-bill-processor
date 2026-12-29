"""Tests for operator corrections to queued bills."""
from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pandas as pd
import pytest

from gst_auto.models import Bill
from gst_auto.pipeline import bill_edit, bill_review, intake

if TYPE_CHECKING:
    from pathlib import Path

    from tests.sample_clients import Workspace

CLIENT = "33AABCT1234D1Z1"
VENDOR = "27AAPFU0939F1ZV"
OTHER_VENDOR = "29AAACB1234C1Z5"
MISREAD = "27AAPFU0939F1ZX"

HEADER = (
    "record_hash,client_gstin,return_period,supply_direction,voucher_type,invoice_no,invoice_date,"
    "counterparty_gstin,counterparty_name,pos_state_code,hsn_sac,taxable_value,cgst,sgst,igst,cess,"
    "grand_total,items_json,source_file,review_notes"
)


def _hash(gstin: str, invoice_no: str) -> str:
    return intake.make_hash(CLIENT, "PURCHASE", gstin, invoice_no, "11-2026")


def _bill_line(gstin: str, invoice_no: str, notes: str = "") -> str:
    return (
        f"{_hash(gstin, invoice_no)},{CLIENT},11-2026,PURCHASE,INV,{invoice_no},2026-11-05,{gstin},Vendor,"
        f"27,9983,1000,0,0,180,0,1180,[],purchase.png,{notes}"
    )


@pytest.fixture
def processed(workspace: Workspace) -> Path:
    workspace.bind(bill_review)
    workspace.write_master()
    folder = workspace.period_dir() / "02_Processed"
    folder.mkdir()
    lines = [
        HEADER,
        _bill_line(MISREAD, "INV-1", "[GSTIN] old note | [TOTALS] keep me"),
        _bill_line(OTHER_VENDOR, "INV-2"),
    ]
    (folder / "canonical_ready.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    bill_review.queue_processed_bills("11-2026")
    return folder


def _read(path: Path) -> pd.DataFrame:
    return pd.read_csv(path, dtype=str, keep_default_na=False)


def test_correcting_the_gstin_updates_both_files_the_hash_and_the_notes(processed: Path) -> None:
    old_hash = _hash(MISREAD, "INV-1")

    new_hash = bill_edit.update_bill("11-2026", old_hash, {"counterparty_gstin": " 27aapfu0939f1zv "}, "Tester")

    assert new_hash == _hash(VENDOR, "INV-1") != old_hash
    for file in ("canonical_ready.csv", "bill_approval_queue.csv"):
        frame = _read(processed / file)
        row = frame[frame["invoice_no"] == "INV-1"].iloc[0]
        assert (row["record_hash"], row["counterparty_gstin"]) == (new_hash, VENDOR)
        assert row["review_notes"] == "[TOTALS] keep me"  # the GSTIN note is gone, the other stays
    queue = _read(processed / "bill_approval_queue.csv")
    assert set(queue["approval_status"]) == {"PENDING"}
    assert old_hash not in set(queue["record_hash"])


def test_every_change_is_logged_with_old_and_new_values(processed: Path) -> None:
    old_hash = _hash(MISREAD, "INV-1")

    new_hash = bill_edit.update_bill(
        "11-2026", old_hash, {"counterparty_gstin": VENDOR, "invoice_no": "INV-1A", "counterparty_name": "Vendor"},
        "Tester",
    )

    log = _read(processed / bill_edit.EDIT_LOG)
    assert log.columns.tolist() == bill_edit.EDIT_LOG_COLUMNS
    changed = {row["field"]: (row["old_value"], row["new_value"]) for _, row in log.iterrows()}
    assert changed == {"counterparty_gstin": (MISREAD, VENDOR), "invoice_no": ("INV-1", "INV-1A")}
    assert set(log["operator"]) == {"Tester"}
    assert set(log["old_hash"]) == {old_hash}
    assert set(log["new_hash"]) == {new_hash}


def test_dates_are_normalised_and_a_late_bill_gets_a_note(processed: Path) -> None:
    bill_hash = _hash(MISREAD, "INV-1")

    bill_edit.update_bill("11-2026", bill_hash, {"invoice_date": "30-10-2026"})

    row = _read(processed / "canonical_ready.csv").query("invoice_no == 'INV-1'").iloc[0]
    assert row["invoice_date"] == "2026-10-30"
    tags = [note.split("]")[0] for note in row["review_notes"].split(" | ")]
    assert tags == ["[GSTIN", "[DATE", "[TOTALS"]  # fresh notes for the details, the old [TOTALS] note kept


def test_the_invoice_a_note_corrects_and_the_answer_about_it_are_saved_in_both_files(processed: Path) -> None:
    bill_hash = _hash(OTHER_VENDOR, "INV-2")

    new_hash = bill_edit.update_bill(
        "11-2026", bill_hash,
        {"original_invoice_no": " INV/26-27/009 ", "original_invoice_date": "05-10-2026", "against_b2cl": "yes"}, "Tester",
    )

    assert new_hash == bill_hash  # the hash is made from the invoice number of the bill itself
    for file in ("canonical_ready.csv", "bill_approval_queue.csv"):
        row = _read(processed / file).query("invoice_no == 'INV-2'").iloc[0]
        assert (row["original_invoice_no"], row["original_invoice_date"], row["against_b2cl"]) == (
            "INV/26-27/009", "2026-10-05", "Y")
    log = _read(processed / bill_edit.EDIT_LOG)
    assert {row["field"]: row["new_value"] for _, row in log.iterrows()} == {
        "original_invoice_no": "INV/26-27/009", "original_invoice_date": "2026-10-05", "against_b2cl": "Y"}
    bill_edit.update_bill("11-2026", bill_hash, {"original_invoice_date": "", "against_b2cl": ""})
    row = _read(processed / "canonical_ready.csv").query("invoice_no == 'INV-2'").iloc[0]
    assert (row["original_invoice_date"], row["against_b2cl"]) == ("", "")
    with pytest.raises(ValueError, match="Yes or No"):
        bill_edit.update_bill("11-2026", bill_hash, {"against_b2cl": "perhaps"})


def test_a_guess_must_be_confirmed_before_the_bill_can_be_approved(processed: Path) -> None:
    bill_hash = _hash(OTHER_VENDOR, "INV-2")
    guess = "[INFERRED] The GST rate or HSN/SAC of Cake was guessed from the item name, not read from the bill."
    for name in ("canonical_ready.csv", "bill_approval_queue.csv"):
        frame = _read(processed / name)
        frame.loc[frame["invoice_no"] == "INV-2", "review_notes"] = f"[TOTALS] keep me | {guess}"
        frame.to_csv(processed / name, index=False)

    with pytest.raises(ValueError, match="guessed from the item names"):
        bill_review.decide_bill("11-2026", bill_hash, "APPROVED", "Tester")
    assert bill_review.decide_bill("11-2026", bill_hash, "REJECTED", "Tester", "wrong")  # rejecting is always allowed
    queue = _read(processed / "bill_approval_queue.csv")
    queue.loc[queue["invoice_no"] == "INV-2", "approval_status"] = "PENDING"
    queue.to_csv(processed / "bill_approval_queue.csv", index=False)

    # saving without the confirmation changes nothing about the guess
    bill_edit.update_bill("11-2026", bill_hash, {"counterparty_name": "Other Vendor"})
    assert "[INFERRED]" in _read(processed / "canonical_ready.csv").query("invoice_no == 'INV-2'").iloc[0]["review_notes"]

    assert bill_edit.update_bill("11-2026", bill_hash, {"confirm_guess": "Y"}, "Tester") == bill_hash
    for name in ("canonical_ready.csv", "bill_approval_queue.csv"):
        notes = _read(processed / name).query("invoice_no == 'INV-2'").iloc[0]["review_notes"]
        assert "[INFERRED]" not in notes and "[TOTALS] keep me" in notes  # only the guess is cleared
    log = _read(processed / bill_edit.EDIT_LOG)
    assert ("rate_and_hsn_checked", "Y") in set(zip(log["field"], log["new_value"], strict=True))
    assert bill_review.decide_bill("11-2026", bill_hash, "APPROVED", "Tester")


def test_confirming_with_nothing_guessed_changes_nothing(processed: Path) -> None:
    bill_hash = _hash(OTHER_VENDOR, "INV-2")
    before = (processed / "canonical_ready.csv").read_bytes()

    assert bill_edit.update_bill("11-2026", bill_hash, {"confirm_guess": "Y"}) == bill_hash

    assert (processed / "canonical_ready.csv").read_bytes() == before
    assert not (processed / bill_edit.EDIT_LOG).exists()


def test_nothing_is_written_when_nothing_changed(processed: Path) -> None:
    bill_hash = _hash(OTHER_VENDOR, "INV-2")
    before = (processed / "canonical_ready.csv").read_bytes()

    assert bill_edit.update_bill("11-2026", bill_hash, {"counterparty_gstin": OTHER_VENDOR}) == bill_hash

    assert (processed / "canonical_ready.csv").read_bytes() == before
    assert not (processed / bill_edit.EDIT_LOG).exists()


@pytest.mark.parametrize(("changes", "message"), [
    ({"counterparty_gstin": "BADGSTIN"}, "15 characters"),
    ({"invoice_no": "  "}, "cannot be empty"),
    ({"invoice_date": "tomorrow"}, "YYYY-MM-DD"),
    ({"supply_direction": "SALES"}, "cannot be edited"),
])
def test_unacceptable_values_are_rejected_and_nothing_changes(
    processed: Path, changes: dict[str, str], message: str
) -> None:
    before = (processed / "canonical_ready.csv").read_bytes()

    with pytest.raises(ValueError, match=message):
        bill_edit.update_bill("11-2026", _hash(MISREAD, "INV-1"), changes)

    assert (processed / "canonical_ready.csv").read_bytes() == before


def test_an_edit_that_would_duplicate_another_bill_is_refused(processed: Path) -> None:
    with pytest.raises(ValueError, match="already exists"):
        bill_edit.update_bill(
            "11-2026", _hash(MISREAD, "INV-1"), {"counterparty_gstin": OTHER_VENDOR, "invoice_no": "INV-2"}
        )


def test_only_pending_bills_can_be_edited(processed: Path) -> None:
    bill_hash = _hash(MISREAD, "INV-1")
    bill_review.decide_bill("11-2026", bill_hash, "APPROVED", "Tester")

    with pytest.raises(ValueError, match="still pending"):
        bill_edit.update_bill("11-2026", bill_hash, {"invoice_no": "X"})
    with pytest.raises(ValueError, match="could not be found"):
        bill_edit.update_bill("11-2026", "nosuchhash", {"invoice_no": "X"})


def test_bills_queued_before_review_notes_existed_can_still_be_edited(workspace: Workspace) -> None:
    workspace.bind(bill_review)
    workspace.write_master()
    folder = workspace.period_dir() / "02_Processed"
    folder.mkdir()
    old_header = HEADER.removesuffix(",review_notes")
    old_line = _bill_line(MISREAD, "INV-1").removesuffix(",")
    (folder / "canonical_ready.csv").write_text(f"{old_header}\n{old_line}\n", encoding="utf-8")
    bill_review.queue_processed_bills("11-2026")

    new_hash = bill_edit.update_bill("11-2026", _hash(MISREAD, "INV-1"), {"counterparty_gstin": VENDOR})

    queue = _read(folder / "bill_approval_queue.csv")
    assert queue["record_hash"].tolist() == [new_hash]
    assert queue["review_notes"].tolist() == [""]


# ---------- amounts and line items ----------
ITEMS = [{"item_description": "Widget", "hsn_sac": "998311", "quantity": 1, "unit": "NOS", "rate": 1000,
          "taxable_value": 1000, "tax_rate": 18, "cgst": 0, "sgst": 0, "igst": 180, "cess": 0}]


@pytest.fixture
def consistent(workspace: Workspace) -> Path:
    """One purchase from Maharashtra (27) to a Tamil Nadu client (33): inter-state, so IGST."""
    workspace.bind(bill_review)
    workspace.write_master()
    folder = workspace.period_dir() / "02_Processed"
    folder.mkdir()
    row = dict(zip(HEADER.split(","), _bill_line(VENDOR, "INV-9").split(",", 18), strict=False))
    row.update({"pos_state_code": "33", "hsn_sac": "998311", "items_json": json.dumps(ITEMS),
                "review_notes": "[TOTALS] stale note"})
    pd.DataFrame([row]).to_csv(folder / "canonical_ready.csv", index=False)
    bill_review.queue_processed_bills("11-2026")
    return folder


def _consistent_hash() -> str:
    return _hash(VENDOR, "INV-9")


def _canonical_row(folder: Path) -> pd.Series:
    return _read(folder / "canonical_ready.csv").iloc[0]


def test_editing_items_takes_the_taxable_value_from_them_and_redoes_their_tax(consistent: Path) -> None:
    items = [
        {"item_description": "Widget", "hsn_sac": "998311", "quantity": "1", "unit": "NOS", "rate": "600",
         "taxable_value": "600", "tax_rate": "18"},
        {"item_description": "Gadget", "hsn_sac": "", "quantity": "2", "unit": "", "rate": "200",
         "taxable_value": "", "tax_rate": "18"},  # taxable defaults to quantity x rate
    ]

    bill_edit.update_bill("11-2026", _consistent_hash(), {}, "Tester", items=items)

    row = _canonical_row(consistent)
    saved = json.loads(row["items_json"])
    assert [(i["item_description"], i["taxable_value"], i["igst"]) for i in saved] == [
        ("Widget", 600.0, 108.0), ("Gadget", 400.0, 72.0),
    ]
    assert saved[0]["cess"] == 0
    assert row["taxable_value"] == "1000"  # the items still add up to it, so it is left as it was
    assert "[TOTALS]" not in row["review_notes"]  # the stale note is replaced by a fresh check
    queue = _read(consistent / "bill_approval_queue.csv").iloc[0]
    assert queue["items_json"] == row["items_json"]


def test_unchanged_items_are_not_a_change(consistent: Path) -> None:
    before = (consistent / "canonical_ready.csv").read_bytes()
    same = [{"item_description": "Widget", "hsn_sac": "998311", "quantity": "1.0", "unit": "NOS", "rate": "1,000",
             "taxable_value": "1000", "tax_rate": "18"}]

    assert bill_edit.update_bill("11-2026", _consistent_hash(), {}, items=same) == _consistent_hash()

    assert (consistent / "canonical_ready.csv").read_bytes() == before
    assert not (consistent / bill_edit.EDIT_LOG).exists()


def test_amounts_can_be_corrected_when_they_stay_consistent(consistent: Path) -> None:
    changes = {"taxable_value": "2,000", "igst": "360", "grand_total": "2360", "hsn_sac": "998312"}

    bill_edit.update_bill("11-2026", _consistent_hash(), changes, "Tester")

    row = _canonical_row(consistent)
    assert (row["taxable_value"], row["igst"], row["grand_total"], row["hsn_sac"]) == ("2000.00", "360.00", "2360.00", "998312")
    assert row["review_notes"].startswith("[TOTALS]")  # the items still add up to 1000, which is now flagged
    log = _read(consistent / bill_edit.EDIT_LOG)
    assert {r["field"]: (r["old_value"], r["new_value"]) for _, r in log.iterrows()}["grand_total"] == ("1180", "2360.00")


@pytest.mark.parametrize(("changes", "message"), [
    ({"taxable_value": "2000"}, "does not equal the taxable value plus taxes"),
    ({"grand_total": "5"}, "does not equal"),
    ({"cgst": "90", "sgst": "90", "igst": "0"}, "must be IGST"),  # inter-state supply taxed as CGST + SGST
    ({"pos_state_code": "27"}, "within state 27"),  # now intra-state, but the tax is IGST
    ({"taxable_value": "0", "grand_total": "180"}, "greater than zero"),
    ({"pos_state_code": "55"}, "valid 2-digit state code"),
    ({"cess": "ten"}, "Cess must be a number"),
    ({"igst": "-1"}, "cannot be negative"),
    ({"hsn_sac": "12"}, "4, 6 or 8 digits"),
])
def test_inconsistent_amounts_are_refused_and_nothing_is_written(
    consistent: Path, changes: dict[str, str], message: str
) -> None:
    before = (consistent / "canonical_ready.csv").read_bytes()

    with pytest.raises(ValueError, match=message):
        bill_edit.update_bill("11-2026", _consistent_hash(), changes)

    assert (consistent / "canonical_ready.csv").read_bytes() == before
    assert not (consistent / bill_edit.EDIT_LOG).exists()


def test_intrastate_split_is_accepted_when_the_place_of_supply_is_the_suppliers_state(consistent: Path) -> None:
    bill_edit.update_bill(
        "11-2026", _consistent_hash(), {"pos_state_code": "27", "igst": "0", "cgst": "90", "sgst": "90"}
    )

    row = _canonical_row(consistent)
    assert (row["pos_state_code"], row["cgst"], row["sgst"], row["igst"]) == ("27", "90.00", "90.00", "0.00")


def test_bad_items_are_refused(consistent: Path) -> None:
    with pytest.raises(ValueError, match="at least one line item"):
        bill_edit.update_bill("11-2026", _consistent_hash(), {}, items=[])
    with pytest.raises(ValueError, match="needs a description"):
        bill_edit.update_bill("11-2026", _consistent_hash(), {}, items=[{"item_description": "", "taxable_value": "5"}])


def test_a_bill_without_stored_items_can_be_saved_with_none(processed: Path) -> None:
    # The forms always send the item list; an empty list for a bill that has none is not a change.
    assert bill_edit.prepare_edit(Bill(record_hash="h"), {}, items=[]) is None


def test_items_that_break_the_total_are_refused(consistent: Path) -> None:
    items = [{"item_description": "Widget", "taxable_value": "1500", "tax_rate": "18"}]

    with pytest.raises(ValueError, match="does not equal"):  # taxable becomes 1500 but the total stays 1180
        bill_edit.update_bill("11-2026", _consistent_hash(), {}, items=items)


def test_items_and_amounts_can_be_fixed_together(consistent: Path) -> None:
    items = [{"item_description": "Widget", "taxable_value": "1500", "tax_rate": "18"}]

    bill_edit.update_bill("11-2026", _consistent_hash(), {"igst": "270", "grand_total": "1770"}, items=items)

    row = _canonical_row(consistent)
    assert (row["taxable_value"], row["igst"], row["grand_total"]) == ("1500.00", "270.00", "1770.00")
    assert row["review_notes"] == ""
    assert "items_json" in set(_read(consistent / bill_edit.EDIT_LOG)["field"])


def test_detail_only_edits_skip_the_amount_rules_for_bills_that_were_already_odd(processed: Path) -> None:
    # INV-1 has IGST although the supply is within one state; fixing its GSTIN must still be possible.
    assert bill_edit.update_bill("11-2026", _hash(MISREAD, "INV-1"), {"counterparty_gstin": VENDOR}) != ""
