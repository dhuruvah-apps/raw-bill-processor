"""Tests for preparing GSTR-1 for the screen: the status of each client, the confirmation, and the frozen snapshot."""
from __future__ import annotations

import json
from datetime import date
from typing import TYPE_CHECKING, Any, Self

import pandas as pd
import pytest

from gst_auto.pipeline import bill_review, exception_review, hygiene
from gst_auto.pipeline import filing_tracker_and_audit as ft
from gst_auto.pipeline import gstr1_builder as g1
from tests.sample_clients import DEMO_CLIENT, SECOND_CLIENT, held_row, write_held

if TYPE_CHECKING:
    from gst_auto.models import Gstr1Client, Gstr1Overview
    from tests.sample_clients import Workspace

PERIOD = "11-2026"
CLIENT_GSTIN = DEMO_CLIENT["gstin"]  # state 33
CUSTOMER_GSTIN = "27AAPFU0939F1ZV"  # state 27, checksum-valid
OPERATOR = "Asha"
COLUMNS = [
    "record_hash", "client_gstin", "return_period", "supply_direction", "voucher_type", "invoice_no",
    "invoice_date", "counterparty_gstin", "pos_state_code", "hsn_sac", "taxable_value", "cgst", "sgst",
    "igst", "cess", "grand_total", "source_file",
]


def bill(invoice_no: str, **overrides: str | float) -> dict[str, str | float]:
    """An inter-state sale of 1,000 plus 180 IGST that passes every GST check."""
    row: dict[str, str | float] = {
        "record_hash": f"hash-{invoice_no}", "client_gstin": CLIENT_GSTIN, "return_period": PERIOD,
        "supply_direction": "SALES", "voucher_type": "INV", "invoice_no": invoice_no, "invoice_date": "2026-11-05",
        "counterparty_gstin": CUSTOMER_GSTIN, "pos_state_code": "27", "hsn_sac": "8471", "taxable_value": 1000.0,
        "cgst": 0.0, "sgst": 0.0, "igst": 180.0, "cess": 0.0, "grand_total": 1180.0, "source_file": "sales.csv",
    }
    row.update(overrides)
    return row


class Books:
    """A client's bills for the period: what was read, and which of them the operator approved."""

    def __init__(self, workspace: Workspace, client: dict[str, str] = DEMO_CLIENT) -> None:
        self.folder = workspace.period_dir(client, PERIOD)
        self.processed = self.folder / "02_Processed"
        self.processed.mkdir(exist_ok=True)
        self.snapshots = self.folder / "04_GSTR1_Snapshot"

    def read(self, *rows: dict[str, str | float]) -> None:
        pd.DataFrame(list(rows), columns=COLUMNS).to_csv(self.processed / "canonical_ready.csv", index=False)

    def approve(self, *invoice_numbers: str) -> None:
        queue = [{"record_hash": f"hash-{number}", "approval_status": "APPROVED"} for number in invoice_numbers]
        pd.DataFrame(queue, columns=["record_hash", "approval_status"]).to_csv(
            self.processed / bill_review.QUEUE_FILE, index=False)

    def manifest(self) -> list[dict[str, Any]]:
        saved = json.loads((self.snapshots / g1.MANIFEST_FILE).read_text(encoding="utf-8"))
        snapshots: list[dict[str, Any]] = saved["snapshots"]
        return snapshots


@pytest.fixture
def books(workspace: Workspace) -> Books:
    for module in (g1, hygiene, bill_review, exception_review):
        workspace.bind(module)
    workspace.write_master(DEMO_CLIENT, SECOND_CLIENT)
    return Books(workspace)


def client(overview: Gstr1Overview, code: str = "C999") -> Gstr1Client:
    return next(row for row in overview.clients if row.code == code)


def freeze(period: str = PERIOD, *codes: str, nil: tuple[str, ...] = ()) -> Gstr1Overview:
    return g1.prepare_gstr1(period, freeze_codes=codes, nil_codes=nil, operator=OPERATOR, confirmed=True)


# ---------- confirmation ----------
def test_nothing_is_frozen_until_the_operator_confirms(books: Books) -> None:
    books.read(bill("S-1"))
    books.approve("S-1")

    with pytest.raises(ValueError, match="Confirm first"):
        g1.prepare_gstr1(PERIOD, freeze_codes=["C999"], operator=OPERATOR)
    with pytest.raises(ValueError, match="Confirm first"):
        g1.prepare_gstr1(PERIOD, nil_codes=["C999"], operator=OPERATOR)

    assert not books.snapshots.exists()
    assert client(g1.prepare_gstr1(PERIOD)).status == g1.READY  # looking needs no confirmation


# ---------- freezing ----------
def test_approved_sales_are_frozen_with_the_json_a_review_workbook_and_a_manifest(books: Books) -> None:
    books.read(bill("S-1"), bill("S-2"))
    books.approve("S-1", "S-2")

    row = client(freeze(PERIOD, "C999"))

    assert (row.status, row.version, row.bills, row.taxable, row.igst, row.tax) == (g1.FROZEN, 1, 2, 2000.0, 360.0, 360.0)
    assert row.json_file == f"GSTR1_{CLIENT_GSTIN}_112026_v1.json"
    assert row.review_file == f"GSTR1_Review_{CLIENT_GSTIN}_112026_v1.xlsx"
    assert (books.snapshots / row.json_file).exists()
    assert (books.snapshots / row.review_file).exists()
    payload = json.loads((books.snapshots / row.json_file).read_text(encoding="utf-8"))
    assert payload["gstin"] == CLIENT_GSTIN and payload["fp"] == "112026"
    [snapshot] = books.manifest()
    assert snapshot["version"] == 1
    assert snapshot["operator"] == OPERATOR
    assert snapshot["confirmed_standard_supplies_only"] is True
    assert snapshot["source_csv_sha256"] == g1.sha256_file(books.processed / g1.SALES_FILE)
    assert snapshot["gstr1_json_sha256"] == g1.sha256_file(books.snapshots / row.json_file)


def test_only_approved_bills_are_in_the_return_and_waiting_ones_are_counted(books: Books) -> None:
    books.read(bill("S-1"), bill("S-2"))
    books.approve("S-1")

    row = client(freeze(PERIOD, "C999"))

    assert (row.bills, row.taxable, row.waiting) == (1, 1000.0, 1)


def test_freezing_again_changes_nothing_until_the_bills_change(books: Books) -> None:
    books.read(bill("S-1"))
    books.approve("S-1")
    freeze(PERIOD, "C999")

    assert client(freeze(PERIOD, "C999")).version == 1  # nothing changed: no second version
    books.read(bill("S-1"), bill("S-2"))
    books.approve("S-1", "S-2")

    changed = client(g1.prepare_gstr1(PERIOD))  # the error check picks up the new bill, nothing is frozen
    assert (changed.status, changed.version, changed.bills) == (g1.CHANGED, 1, 2)

    again = client(freeze(PERIOD, "C999"))
    assert (again.status, again.version, again.bills) == (g1.FROZEN, 2, 2)
    assert [snapshot["version"] for snapshot in books.manifest()] == [1, 2]
    assert (books.snapshots / f"GSTR1_{CLIENT_GSTIN}_112026_v1.json").exists()  # the earlier version is kept


# ---------- what blocks a freeze ----------
def test_held_bills_block_the_freeze(books: Books, workspace: Workspace) -> None:
    books.read(bill("S-1"))
    books.approve("S-1")
    write_held(workspace, DEMO_CLIENT, held_row("H-1"))

    row = client(freeze(PERIOD, "C999"))

    assert (row.status, row.held) == (g1.BLOCKED, 1)
    assert not books.snapshots.exists()


def test_approved_bills_with_gst_errors_block_the_freeze(books: Books) -> None:
    books.read(bill("S-1"), bill("S-2", hsn_sac="12"))  # a 2-digit HSN is not valid
    books.approve("S-1", "S-2")

    row = client(freeze(PERIOD, "C999"))

    assert (row.status, row.flagged) == (g1.BLOCKED, 1)
    assert not books.snapshots.exists()


def test_a_sales_file_that_cannot_be_read_blocks_with_the_reason(books: Books) -> None:
    pd.DataFrame([bill("S-1", invoice_date="05/11/2026")], columns=COLUMNS).to_csv(books.processed / g1.SALES_FILE, index=False)

    row = client(g1.gstr1_overview(PERIOD))

    assert row.status == g1.BLOCKED
    assert row.problem == "S-1: has no valid date"


def test_bills_that_cannot_be_reported_block_the_freeze_and_are_named(books: Books) -> None:
    books.read(bill("S-1"), bill("BAD 2"), bill("S-3", taxable_value=50000.0, igst=8870.0, grand_total=58870.0))
    books.approve("S-1", "BAD 2", "S-3")  # the error check passes all three: the rules here are stricter

    row = client(freeze(PERIOD, "C999"))

    assert row.status == g1.BLOCKED
    assert "BAD 2: not a valid document number" in row.problem
    assert "S-3: the tax is not a single GST rate" in row.problem
    assert not books.snapshots.exists()


def test_missing_numbers_must_be_confirmed_as_cancelled_before_the_freeze(books: Books) -> None:
    books.read(bill("S-1"), bill("S-2"), bill("S-5"))
    books.approve("S-1", "S-2", "S-5")

    unconfirmed = client(freeze(PERIOD, "C999"))

    assert unconfirmed.status == g1.READY and not books.snapshots.exists()
    [gap] = unconfirmed.gaps
    assert (gap.doc_num, gap.first, gap.last, gap.found, gap.missing) == (1, "S-1", "S-5", 3, ("S-3", "S-4"))

    row = client(g1.prepare_gstr1(PERIOD, freeze_codes=["C999"], gaps_confirmed=["C999"], operator=OPERATOR, confirmed=True))

    assert row.status == g1.FROZEN
    payload = json.loads((books.snapshots / row.json_file).read_text(encoding="utf-8"))
    assert payload["doc_issue"]["doc_det"][0]["docs"] == [
        {"num": 1, "from": "S-1", "to": "S-5", "totnum": 5, "cancel": 2, "net_issue": 3}]
    [snapshot] = books.manifest()
    assert snapshot["missing_numbers_confirmed_cancelled"] == [
        {"doc_num": 1, "series": "S-", "first": "S-1", "last": "S-5", "missing": ["S-3", "S-4"]}]


def test_the_frozen_file_is_in_the_current_format_with_the_hsn_in_two_parts(books: Books) -> None:
    books.read(bill("S-1"))
    books.approve("S-1")

    row = client(freeze(PERIOD, "C999"))

    payload = json.loads((books.snapshots / row.json_file).read_text(encoding="utf-8"))
    assert payload["version"] == "GST3.2.5"
    assert list(payload["hsn"]) == ["hsn_b2b"]  # the only buyer is registered
    assert payload["hsn"]["hsn_b2b"][0]["uqc"] == "OTH"  # the bill shows no unit
    assert "val" not in payload["hsn"]["hsn_b2b"][0]


@pytest.mark.parametrize("frequency", ["Quarterly", "QRMP", " quarterly "])
def test_a_quarterly_filer_is_never_prepared_a_month_at_a_time(
    books: Books, workspace: Workspace, frequency: str
) -> None:
    workspace.write_master({**DEMO_CLIENT, "filing_frequency": frequency})
    books.read(bill("S-1"))
    books.approve("S-1")

    row = client(freeze(PERIOD, "C999"))

    assert row.status == g1.QUARTERLY
    assert not books.snapshots.exists()


# ---------- clients with no sales ----------
def test_a_client_with_no_approved_sales_gets_a_nil_return_only_when_asked(books: Books) -> None:
    assert client(g1.gstr1_overview(PERIOD)).status == g1.NO_SALES

    assert client(freeze(PERIOD, "C999")).status == g1.NO_SALES  # asking to freeze sales is not asking for a nil return
    assert not books.snapshots.exists()

    row = client(freeze(PERIOD, nil=("C999",)))

    assert (row.status, row.version, row.nil_return, row.bills, row.tax) == (g1.FROZEN, 1, True, 0, 0.0)
    assert row.json_file == f"GSTR1_{CLIENT_GSTIN}_112026_NIL_v1.json"
    [snapshot] = books.manifest()
    assert snapshot["totals"]["nil_source"] == "NIL_CONFIRMED_BY_OPERATOR"
    assert client(freeze(PERIOD, "C999")).version == 1  # it stays frozen when the check runs again


def test_a_nil_return_is_refused_for_a_client_who_has_sales(books: Books) -> None:
    books.read(bill("S-1"))
    books.approve("S-1")

    row = client(freeze(PERIOD, nil=("C999",)))

    assert row.status == g1.READY
    assert not books.snapshots.exists()


def test_a_stale_sales_file_is_never_used_after_the_approvals_are_withdrawn(books: Books) -> None:
    books.read(bill("S-1"))
    books.approve("S-1")
    freeze(PERIOD, "C999")

    books.approve()  # every approval is withdrawn
    row = client(freeze(PERIOD, "C999"))

    assert not (books.processed / g1.SALES_FILE).exists()
    assert (row.status, row.version, row.bills) == (g1.NO_SALES, 1, 0)  # v1 is still there, but nothing new is frozen
    assert [snapshot["version"] for snapshot in books.manifest()] == [1]


# ---------- the overview ----------
def test_clients_needing_attention_come_first(books: Books, workspace: Workspace) -> None:
    third = {**DEMO_CLIENT, "client_code": "C300", "legal_name": "Third Ltd", "gstin": "07AAACR5055K1Z4"}
    fourth = {**DEMO_CLIENT, "client_code": "C400", "legal_name": "Fourth Ltd", "gstin": "29AAACB1234C1Z5",
              "filing_frequency": "Quarterly"}
    workspace.write_master(DEMO_CLIENT, SECOND_CLIENT, third, fourth)
    pd.DataFrame([bill("S-1")], columns=COLUMNS).to_csv(books.processed / g1.SALES_FILE, index=False)  # C999 is ready
    write_held(workspace, third, held_row("H-1", client_gstin=third["gstin"]))  # C300 is blocked

    overview = g1.gstr1_overview(PERIOD)

    assert [(row.code, row.status) for row in overview.clients] == [
        ("C300", g1.BLOCKED), ("C200", g1.NO_SALES), ("C999", g1.READY), ("C400", g1.QUARTERLY)]
    assert overview.fy == "2026-27"
    assert overview.count(g1.READY) == 1


def test_the_financial_year_follows_the_period(workspace: Workspace) -> None:
    workspace.bind(g1)
    workspace.bind(bill_review)
    workspace.bind(exception_review)
    workspace.write_master(DEMO_CLIENT)

    overview = g1.gstr1_overview("04-2027")

    assert overview.fy == "2027-28"
    assert client(overview).folder == workspace.clients / f"C999_{CLIENT_GSTIN}" / "2027-28" / "04-2027" / "04_GSTR1_Snapshot"


def test_a_bad_period_or_missing_master_data_is_refused(workspace: Workspace) -> None:
    workspace.bind(g1)

    with pytest.raises(ValueError, match="MM-YYYY"):
        g1.gstr1_overview("13-2026")
    with pytest.raises(ValueError, match="MM-YYYY"):
        g1.prepare_gstr1("2026-11")
    with pytest.raises(FileNotFoundError):
        g1.gstr1_overview(PERIOD)


def test_a_frozen_snapshot_makes_the_filing_tracker_show_gstr1_ready(
    books: Books, workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Frozen(date):
        @classmethod
        def today(cls) -> Self:
            return cls(2026, 12, 1)  # before the 11 December due date

    workspace.bind(ft)
    monkeypatch.setattr(ft, "date", Frozen)
    books.read(bill("S-1"))
    books.approve("S-1")

    def gstr1_status() -> str:
        rows = [f for f in ft.load_tracker(PERIOD).filings if f.client_code == "C999" and f.return_type == "GSTR1"]
        return rows[0].status

    assert gstr1_status() == "PENDING"
    freeze(PERIOD, "C999")
    assert gstr1_status() == "READY_SNAPSHOT_FROZEN"


# ---------- the client's turnover band ----------
def test_a_client_with_sales_but_no_turnover_band_cannot_be_frozen_until_it_is_set(
    books: Books, workspace: Workspace
) -> None:
    workspace.write_master({**DEMO_CLIENT, "turnover_band": ""})
    books.read(bill("S-1"))
    books.approve("S-1")

    blocked = client(freeze(PERIOD, "C999"))

    assert (blocked.status, blocked.band_missing, blocked.version) == (g1.BLOCKED, True, 0)
    assert not books.snapshots.exists()

    workspace.write_master({**DEMO_CLIENT, "turnover_band": "Above 5 crore"})  # 8471 has 4 digits: now it is the HSN
    after = client(g1.prepare_gstr1(PERIOD))
    assert (after.status, after.band_missing, after.turnover_band) == (g1.BLOCKED, False, "Above 5 crore")
    assert after.flagged == 1  # the GST error check names the bill

    workspace.write_master({**DEMO_CLIENT, "turnover_band": "Up to 1.5 crore"})
    assert client(g1.prepare_gstr1(PERIOD)).status == g1.READY


def test_a_client_with_no_sales_needs_no_band_for_a_nil_return(books: Books, workspace: Workspace) -> None:
    workspace.write_master({**DEMO_CLIENT, "turnover_band": ""})

    row = client(g1.prepare_gstr1(PERIOD))

    assert (row.status, row.band_missing) == (g1.NO_SALES, False)
    assert client(freeze(PERIOD, nil=("C999",))).status == g1.FROZEN


def test_the_six_digit_rule_for_a_larger_client_is_reported_in_the_error_check_and_met_by_six_digits(
    books: Books, workspace: Workspace
) -> None:
    workspace.write_master({**DEMO_CLIENT, "turnover_band": "Above 5 crore"})
    books.read(bill("S-1", hsn_sac="8471"), bill("S-2", hsn_sac="847130"))
    books.approve("S-1", "S-2")

    row = client(g1.prepare_gstr1(PERIOD))

    assert (row.status, row.flagged) == (g1.BLOCKED, 1)
    flagged = pd.read_csv(books.processed.parent / "03_Exceptions" / "hygiene_exceptions.csv", dtype=str)
    assert flagged["invoice_no"].tolist() == ["S-1"]
    assert "HSN_RULE(the HSN/SAC code 8471 has 4 digits, but this client's turnover needs at least 6)" in flagged["hygiene_errors"].iloc[0]


def test_codes_on_the_eight_digit_list_need_eight_digits(books: Books, workspace: Workspace) -> None:
    (workspace.data / "hsn_eight_digit_prefixes.csv").write_text("prefix,note\n8471,example\n", encoding="utf-8")
    books.read(bill("S-1", hsn_sac="847130"), bill("S-2", hsn_sac="84713010"))
    books.approve("S-1", "S-2")

    row = client(g1.prepare_gstr1(PERIOD))

    assert (row.status, row.flagged) == (g1.BLOCKED, 1)  # S-1 has six digits where the list asks for eight


def test_a_client_up_to_five_crore_can_freeze_a_retail_sale_with_no_hsn_and_the_totals_keep_it(
    books: Books, workspace: Workspace
) -> None:
    books.read(bill("S-1"), bill("R-1", counterparty_gstin="", hsn_sac="", taxable_value=500.0, igst=90.0, grand_total=590.0))
    books.approve("S-1", "R-1")

    row = client(freeze(PERIOD, "C999"))

    assert (row.status, row.taxable, row.igst) == (g1.FROZEN, 1500.0, 270.0)  # the retail sale is in the return's totals
    payload = json.loads((books.snapshots / row.json_file).read_text(encoding="utf-8"))
    assert [r["hsn_sc"] for r in payload["hsn"]["hsn_b2b"]] == ["8471"] and "hsn_b2c" not in payload["hsn"]
    assert payload["b2cs"][0]["txval"] == 500.0

    workspace.write_master({**DEMO_CLIENT, "turnover_band": "Above 5 crore"})  # above 5 crore: a code is needed
    again = client(g1.prepare_gstr1(PERIOD))
    assert (again.status, again.flagged) == (g1.BLOCKED, 2)  # the retail sale has no code, and S-1's 4 digits are too few


def test_codes_the_portal_does_not_list_are_reported_when_its_lists_are_installed(books: Books, workspace: Workspace) -> None:
    (workspace.data / "hsn_master.json").write_text('[{"HSN_CD": "8471"}]', encoding="utf-8")
    (workspace.data / "sac_master.json").write_text('[{"SAC_CD": 9983}]', encoding="utf-8")
    books.read(bill("S-1"), bill("S-2", hsn_sac="8472"))
    books.approve("S-1", "S-2")

    row = client(g1.prepare_gstr1(PERIOD))

    assert (row.status, row.flagged) == (g1.BLOCKED, 1)
    flagged = pd.read_csv(books.processed.parent / "03_Exceptions" / "hygiene_exceptions.csv", dtype=str)
    assert flagged["invoice_no"].tolist() == ["S-2"]
    assert "not on the GST portal's HSN/SAC list" in flagged["hygiene_errors"].iloc[0]


# ---------- credit and debit notes to unregistered buyers ----------
def note(number: str = "CN-1", **overrides: str | float) -> dict[str, str | float]:
    """A credit note of 472 to an unregistered buyer in another state."""
    values: dict[str, str | float] = {
        "voucher_type": "CRN", "counterparty_gstin": "", "pos_state_code": "27", "taxable_value": 400.0, "igst": 72.0,
        "grand_total": 472.0,
    }
    return bill(number, **(values | overrides))


def test_a_note_that_needs_an_answer_blocks_the_client_until_it_is_answered(books: Books) -> None:
    books.read(bill("S-1"), note())
    books.approve("S-1", "CN-1")

    blocked = client(freeze(PERIOD, "C999"))

    assert (blocked.status, blocked.version, blocked.unplaced_notes) == (g1.BLOCKED, 0, (("CRN", "CN-1"),))
    assert "CN-1" in blocked.problem
    with pytest.raises(ValueError, match="Each answer"):
        g1.answer_notes(PERIOD, "C999", {("CRN", "CN-1"): "maybe"})

    answered = client(g1.answer_notes(PERIOD, "C999", {("CRN", "CN-1"): "Y"}))
    assert (answered.status, answered.unplaced_notes) == (g1.READY, ())
    frozen = client(freeze(PERIOD, "C999"))
    payload = json.loads((books.snapshots / frozen.json_file).read_text(encoding="utf-8"))
    assert [row["nt_num"] for row in payload["cdnur"]] == ["CN-1"]
    queue = pd.read_csv(books.processed / bill_review.QUEUE_FILE, dtype=str, keep_default_na=False)
    assert list(queue.loc[queue["record_hash"] == "hash-CN-1", "approval_status"]) == ["APPROVED"]  # still approved


def test_a_note_to_an_invoice_of_an_earlier_period_is_placed_from_that_periods_bills(
    books: Books, workspace: Workspace
) -> None:
    earlier = workspace.period_dir(DEMO_CLIENT, "10-2026") / "02_Processed"
    earlier.mkdir(exist_ok=True)
    large = bill("INV/OCT-9", counterparty_gstin="", taxable_value=200000.0, igst=36000.0, grand_total=236000.0)
    small = bill("INV/OCT-8", counterparty_gstin="", grand_total=1180.0)
    pd.DataFrame([large, small], columns=COLUMNS).to_csv(earlier / "canonical_ready.csv", index=False)
    books.read(bill("S-1"), note("CN-1", original_invoice_no="inv oct 9"), note("CN-2", original_invoice_no="INV/OCT-8"))
    books.approve("S-1", "CN-1", "CN-2")
    frame = pd.read_csv(books.processed / "canonical_ready.csv", dtype=str, keep_default_na=False)
    frame["original_invoice_no"] = ["", "inv oct 9", "INV/OCT-8"]
    frame.to_csv(books.processed / "canonical_ready.csv", index=False)

    row = client(freeze(PERIOD, "C999"))

    payload = json.loads((books.snapshots / row.json_file).read_text(encoding="utf-8"))
    assert [n["nt_num"] for n in payload["cdnur"]] == ["CN-1"]  # the large invoice's note; the small one's adjusts B2CS
    assert payload["b2cs"][0]["txval"] == -400.0


def test_a_note_that_cannot_be_placed_cannot_be_approved(books: Books) -> None:
    pending = note()
    books.read(pending)
    queue = pd.DataFrame([{**pending, "approval_status": "PENDING"}])
    queue.to_csv(books.processed / bill_review.QUEUE_FILE, index=False)

    with pytest.raises(ValueError, match="Edit the bill and answer it, then approve it"):
        bill_review.decide_bill(PERIOD, "hash-CN-1", "APPROVED", OPERATOR)
    assert bill_review.decide_bill(PERIOD, "hash-CN-1", "REJECTED", OPERATOR, "duplicate")  # rejecting is always allowed

    queue["approval_status"] = "PENDING"
    queue["against_b2cl"] = "N"
    queue.to_csv(books.processed / bill_review.QUEUE_FILE, index=False)
    assert bill_review.decide_bill(PERIOD, "hash-CN-1", "APPROVED", OPERATOR)


def test_other_bills_are_approved_as_before(books: Books) -> None:
    books.read(bill("S-1"), bill("P-1", supply_direction="PURCHASE"), note("CN-2", counterparty_gstin=CUSTOMER_GSTIN))
    queue = pd.DataFrame([{**row, "approval_status": "PENDING"} for row in (bill("S-1"), bill("P-1", supply_direction="PURCHASE"))])
    queue.to_csv(books.processed / bill_review.QUEUE_FILE, index=False)

    assert bill_review.decide_bill(PERIOD, "hash-S-1", "APPROVED", OPERATOR)
    assert bill_review.decide_bill(PERIOD, "hash-P-1", "APPROVED", OPERATOR)
