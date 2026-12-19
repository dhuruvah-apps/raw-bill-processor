"""Tests for operator approval queue and review."""
from __future__ import annotations

from typing import TYPE_CHECKING

import pandas as pd

from gst_auto.pipeline import bill_review

if TYPE_CHECKING:
    from pathlib import Path

    from tests.sample_clients import Workspace


def _canonical_csv(processed_dir: Path) -> None:
    processed_dir.mkdir()
    (processed_dir / "canonical_ready.csv").write_text(
        "record_hash,client_gstin,return_period,supply_direction,voucher_type,"
        "invoice_no,invoice_date,counterparty_gstin,counterparty_name,pos_state_code,"
        "hsn_sac,taxable_value,cgst,sgst,igst,cess,grand_total,items_json,source_file\n"
        "abc,33AABCT1234D1Z1,11-2026,PURCHASE,INV,INV-1,2026-11-05,"
        "27AAPFU0939F1ZV,Vendor,27,9983,1000,0,0,180,0,1180,"
        "\"[{\"\"item_description\"\":\"\"Consulting\"\",\"\"tax_rate\"\":18}]\",purchase.png\n",
        encoding="utf-8",
    )


def test_queue_processed_bills_creates_pending_row(workspace: Workspace) -> None:
    workspace.bind(bill_review)
    workspace.write_master()
    processed = workspace.period_dir() / "02_Processed"
    _canonical_csv(processed)

    paths = bill_review.queue_processed_bills("11-2026")

    assert paths == [processed / "bill_approval_queue.csv"]
    queue = pd.read_csv(paths[0], dtype=str, keep_default_na=False)
    assert queue["approval_status"].tolist() == ["PENDING"]
    assert queue["invoice_no"].tolist() == ["INV-1"]


def test_review_pending_bills_records_approval_and_rejection(
    workspace: Workspace,
) -> None:
    workspace.bind(bill_review)
    workspace.write_master()
    processed = workspace.period_dir() / "02_Processed"
    _canonical_csv(processed)
    bill_review.queue_processed_bills("11-2026")

    answers = iter(["A"])
    bill_review.review_pending_bills(
        "11-2026",
        operator="Tester",
        input_fn=lambda _: next(answers),
    )

    queue = pd.read_csv(processed / "bill_approval_queue.csv", dtype=str, keep_default_na=False)
    assert queue["approval_status"].tolist() == ["APPROVED"]
    assert queue["operator"].tolist() == ["Tester"]
    assert queue["decided_at"].notna().all()


def test_review_pending_bills_records_rejection_reason(workspace: Workspace) -> None:
    workspace.bind(bill_review)
    workspace.write_master()
    processed = workspace.period_dir() / "02_Processed"
    _canonical_csv(processed)
    bill_review.queue_processed_bills("11-2026")

    answers = iter(["R", "Wrong HSN"])
    bill_review.review_pending_bills(
        "11-2026",
        operator="Tester",
        input_fn=lambda _: next(answers),
    )

    queue = pd.read_csv(processed / "bill_approval_queue.csv", dtype=str, keep_default_na=False)
    assert queue["approval_status"].tolist() == ["REJECTED"]
    assert queue["rejection_reason"].tolist() == ["Wrong HSN"]


def test_approved_bill_hashes_only_includes_approved(workspace: Workspace) -> None:
    workspace.bind(bill_review)
    processed = workspace.period_dir() / "02_Processed"
    processed.mkdir()
    pd.DataFrame([
        {"record_hash": "approved", "approval_status": "APPROVED"},
        {"record_hash": "pending", "approval_status": "PENDING"},
        {"record_hash": "rejected", "approval_status": "REJECTED"},
    ]).to_csv(processed / "bill_approval_queue.csv", index=False)

    assert bill_review.approved_bill_hashes(processed) == {"approved"}


def test_pending_rows_and_decide_bill_are_programmatic(workspace: Workspace) -> None:
    workspace.bind(bill_review)
    workspace.write_master()
    processed = workspace.period_dir() / "02_Processed"
    _canonical_csv(processed)
    bill_review.queue_processed_bills("11-2026")

    rows = bill_review.pending_bill_rows("11-2026")

    assert len(rows) == 1
    assert rows[0]["client_code"] == "C999"
    assert rows[0]["invoice_no"] == "INV-1"
    assert bill_review.decide_bill(
        "11-2026",
        "abc",
        "APPROVED",
        "GUI Operator",
    )
    assert bill_review.pending_bill_rows("11-2026") == []
