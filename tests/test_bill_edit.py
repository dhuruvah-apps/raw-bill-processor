"""Tests for operator corrections to queued bills."""
from __future__ import annotations

from typing import TYPE_CHECKING

import pandas as pd
import pytest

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
    ({"grand_total": "5"}, "cannot be edited"),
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
