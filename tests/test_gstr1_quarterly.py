"""A quarterly (QRMP) client's GSTR-1: one return for the quarter, from three months of sales, leaving out what the IFF
already furnished."""
from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pandas as pd
import pytest

from gst_auto.core import periods
from gst_auto.pipeline import bill_review, exception_review, hygiene, iff_furnished
from gst_auto.pipeline import gstr1_builder as g1
from tests.sample_clients import DEMO_CLIENT, SECOND_CLIENT, Workspace

if TYPE_CHECKING:
    from gst_auto.models import Gstr1Client, Gstr1Overview

CLIENT = {**DEMO_CLIENT, "filing_frequency": "Quarterly"}
GSTIN = CLIENT["gstin"]  # state 33
BUYER = "27AAPFU0939F1ZV"  # a registered buyer in state 27, checksum-valid
QUARTER = ["10-2026", "11-2026", "12-2026"]
COLUMNS = [
    "record_hash", "client_gstin", "return_period", "supply_direction", "voucher_type", "invoice_no", "invoice_date",
    "counterparty_gstin", "pos_state_code", "hsn_sac", "taxable_value", "cgst", "sgst", "igst", "cess", "grand_total",
    "source_file",
]


def bill(number: str, period: str, **overrides: str | float) -> dict[str, str | float]:
    """An inter-state sale of 1,000 plus 180 IGST to a registered buyer, dated in the middle of the period."""
    month, year = period.split("-")
    row: dict[str, str | float] = {
        "record_hash": f"hash-{number}", "client_gstin": GSTIN, "return_period": period, "supply_direction": "SALES",
        "voucher_type": "INV", "invoice_no": number, "invoice_date": f"{year}-{month}-15", "counterparty_gstin": BUYER,
        "pos_state_code": "27", "hsn_sac": "8471", "taxable_value": 1000.0, "cgst": 0.0, "sgst": 0.0, "igst": 180.0,
        "cess": 0.0, "grand_total": 1180.0, "source_file": "sales.csv",
    }
    row.update(overrides)
    return row


class Quarter:
    """A client's bills for the three months, each month's read and approved."""

    def __init__(self, workspace: Workspace, client: dict[str, str] = CLIENT) -> None:
        self.workspace = workspace
        self.client = client
        self.folders = {period: workspace.period_dir(client, period) for period in QUARTER}

    def month(self, period: str, *rows: dict[str, str | float]) -> None:
        processed = self.folders[period] / "02_Processed"
        processed.mkdir(exist_ok=True)
        pd.DataFrame(list(rows), columns=COLUMNS).to_csv(processed / "canonical_ready.csv", index=False)
        queue = [{"record_hash": row["record_hash"], "approval_status": "APPROVED"} for row in rows]
        pd.DataFrame(queue, columns=["record_hash", "approval_status"]).to_csv(processed / bill_review.QUEUE_FILE, index=False)

    def snapshots(self) -> Path:
        return self.folders["12-2026"] / "04_GSTR1_Snapshot"

    def payload(self, state: Gstr1Client) -> dict[str, Any]:
        data: dict[str, Any] = json.loads((self.snapshots() / state.json_file).read_text(encoding="utf-8"))
        return data

    def iff_file(self, name: str, period: str, *numbers: str, gstin: str = GSTIN, notes: tuple[str, ...] = ()) -> Path:
        """An IFF file as filed on the portal for `period`, holding these invoices (and credit notes) of BUYER."""
        content = {
            "gstin": gstin, "fp": period.replace("-", ""), "version": "GST3.2.5",
            "b2b": [{"ctin": BUYER, "inv": [{"inum": number, "idt": "15-10-2026", "val": 1180.0} for number in numbers]}],
            "cdnr": [{"ctin": BUYER, "nt": [{"nt_num": number} for number in notes]}] if notes else [],
        }
        path = self.workspace.root / name
        path.write_text(json.dumps(content), encoding="utf-8")
        return path


@pytest.fixture
def quarter(workspace: Workspace) -> Quarter:
    for module in (g1, hygiene, bill_review, exception_review):
        workspace.bind(module)
    workspace.write_master(CLIENT, SECOND_CLIENT)
    return Quarter(workspace)


def client(overview: Gstr1Overview, code: str = "C999") -> Gstr1Client:
    return next(row for row in overview.clients if row.code == code)


def freeze(period: str = "12-2026") -> Gstr1Overview:
    return g1.prepare_gstr1(period, freeze_codes=["C999"], operator="Asha", confirmed=True)


def register(workspace: Workspace, period: str, return_type: str, arn: str) -> None:
    """The filing register with one acknowledgement recorded, as the Filing Tracker would hold it."""
    folder = workspace.reports / "annual" / "2026-27"
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / "filing_register_2026-27.csv", "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["gstin", "period", "return_type", "arn"])
        writer.writeheader()
        writer.writerow({"gstin": GSTIN, "period": period, "return_type": return_type, "arn": arn})


# ---------- the quarter ----------
def test_the_months_of_a_quarter() -> None:
    assert periods.quarter_months("12-2026") == ["10-2026", "11-2026", "12-2026"]
    assert periods.quarter_months("03-2027") == ["01-2027", "02-2027", "03-2027"]
    assert periods.quarter_months("06-2026") == ["04-2026", "05-2026", "06-2026"]
    assert [periods.is_quarter_end(f"{m:02d}-2026") for m in (3, 6, 9, 12, 11, 1)] == [True, True, True, True, False, False]
    with pytest.raises(ValueError, match="not the last month of a quarter"):
        periods.quarter_months("11-2026")


def test_a_quarterly_client_is_prepared_in_the_last_month_of_the_quarter_not_before(quarter: Quarter) -> None:
    quarter.month("10-2026", bill("A-1", "10-2026"))
    quarter.month("11-2026", bill("A-2", "11-2026"))

    early = client(g1.prepare_gstr1("11-2026"))

    assert (early.status, early.months, early.version) == (g1.QUARTERLY, (), 0)
    assert early.bills == 1  # that month's own sales, for information
    with pytest.raises(ValueError, match="last month of the quarter"):
        g1.import_iff("11-2026", "C999", Path("any.json"))


def test_the_quarters_return_holds_all_three_months_and_is_filed_for_the_last_month(quarter: Quarter) -> None:
    quarter.month("10-2026", bill("A-1", "10-2026"))
    quarter.month("11-2026", bill("A-2", "11-2026"), bill("A-3", "11-2026"))
    quarter.month("12-2026", bill("A-4", "12-2026"))

    state = client(g1.prepare_gstr1("12-2026"))

    assert (state.status, state.months, state.bills, state.taxable, state.igst) == (g1.READY, tuple(QUARTER), 4, 4000.0, 720.0)
    frozen = client(freeze())
    payload = quarter.payload(frozen)
    assert (frozen.status, frozen.version, payload["fp"]) == (g1.FROZEN, 1, "122026")
    invoices = [inv["inum"] for party in payload["b2b"] for inv in party["inv"]]
    assert sorted(invoices) == ["A-1", "A-2", "A-3", "A-4"]
    assert (quarter.snapshots() / g1.MANIFEST_FILE).exists()
    assert not (quarter.folders["10-2026"] / "04_GSTR1_Snapshot").exists()  # filed from the quarter's last month only
    snapshot = json.loads((quarter.snapshots() / g1.MANIFEST_FILE).read_text(encoding="utf-8"))["snapshots"][0]
    assert snapshot["months"] == QUARTER and snapshot["iff_files"] == []
    doc_issue = payload["doc_issue"]["doc_det"][0]["docs"][0]  # one series across the months
    assert (doc_issue["from"], doc_issue["to"], doc_issue["totnum"]) == ("A-1", "A-4", 4)


def test_held_bills_and_errors_in_any_month_block_the_quarter(quarter: Quarter) -> None:
    quarter.month("10-2026", bill("A-1", "10-2026", hsn_sac="12"))  # an HSN code of two digits: a GST error
    quarter.month("12-2026", bill("A-4", "12-2026"))

    state = client(g1.prepare_gstr1("12-2026"))

    assert (state.status, state.flagged) == (g1.BLOCKED, 1)


def test_a_bill_of_an_earlier_year_is_refused_and_one_before_the_quarter_is_counted(quarter: Quarter) -> None:
    quarter.month("10-2026", bill("A-1", "10-2026"))
    quarter.month("12-2026", bill("A-4", "12-2026", invoice_date="2026-09-20"))  # filed late, dated before the quarter

    state = client(g1.prepare_gstr1("12-2026"))

    assert (state.status, state.earlier_dated) == (g1.READY, 1)  # only bills before October count: not October's own
    quarter.month("12-2026", bill("A-5", "12-2026", invoice_date="2026-03-31"))
    assert "earlier financial year" in client(g1.prepare_gstr1("12-2026")).problem


# ---------- the IFF ----------
def test_what_an_iff_file_holds(quarter: Quarter) -> None:
    path = quarter.iff_file("iff.json", "10-2026", "inv/1", "INV-2", notes=("CN-1",))

    iff = iff_furnished.read_iff(path)

    assert (iff.gstin, iff.period, iff.invoices, iff.notes) == (GSTIN, "10-2026", 2, 1)
    assert iff.documents == {(BUYER, "INV1"), (BUYER, "INV2"), (BUYER, "CN1")}  # compared without punctuation or case


@pytest.mark.parametrize("content", ["not json", "[]", "{}", '{"b2b": [], "cdnr": []}'])
def test_a_file_that_is_not_an_iff_is_refused(quarter: Quarter, content: str) -> None:
    path = quarter.workspace.root / "odd.json"
    path.write_text(content, encoding="utf-8")

    with pytest.raises(ValueError, match=r"odd\.json"):
        iff_furnished.read_iff(path)


def test_invoices_furnished_through_the_iff_are_left_out_of_the_tables_but_not_of_12_and_13(quarter: Quarter) -> None:
    quarter.month("10-2026", bill("A-1", "10-2026"), bill("A-2", "10-2026"))
    quarter.month("11-2026", bill("A-3", "11-2026"))
    quarter.month("12-2026", bill("A-4", "12-2026"))
    before = client(g1.prepare_gstr1("12-2026"))
    assert before.iff_excluded == 0

    after = client(g1.import_iff("12-2026", "C999", quarter.iff_file("iff.json", "10-2026", "A-1")))
    frozen = client(freeze())

    payload = quarter.payload(frozen)
    invoices = [inv["inum"] for party in payload["b2b"] for inv in party["inv"]]
    assert sorted(invoices) == ["A-2", "A-3", "A-4"]  # A-1 was furnished in October
    assert (after.status, frozen.status, frozen.iff_excluded) == (g1.READY, g1.FROZEN, 1)
    hsn = payload["hsn"]["hsn_b2b"]
    assert (hsn[0]["txval"], hsn[0]["iamt"]) == (4000.0, 720.0)  # Table 12 covers the whole quarter
    doc_issue = payload["doc_issue"]["doc_det"][0]["docs"][0]  # and so does Table 13
    assert (doc_issue["from"], doc_issue["to"], doc_issue["totnum"]) == ("A-1", "A-4", 4)
    assert (frozen.taxable, frozen.igst) == (4000.0, 720.0)
    snapshot = json.loads((quarter.snapshots() / g1.MANIFEST_FILE).read_text(encoding="utf-8"))["snapshots"][0]
    assert snapshot["iff_files"] == ["IFF_102026.json"] and snapshot["totals"]["iff_excluded"] == 1
    assert (quarter.folders["10-2026"] / iff_furnished.IFF_DIR / "IFF_102026.json").exists()


def test_credit_notes_furnished_through_the_iff_are_left_out_of_table_9b(quarter: Quarter) -> None:
    quarter.month("10-2026", bill("A-1", "10-2026"), bill("CN-1", "10-2026", voucher_type="CRN", taxable_value=200.0, igst=36.0,
                                                          grand_total=236.0))
    quarter.month("12-2026", bill("CN-2", "12-2026", voucher_type="CRN", taxable_value=100.0, igst=18.0, grand_total=118.0))
    g1.import_iff("12-2026", "C999", quarter.iff_file("iff.json", "10-2026", "A-1", notes=("CN-1",)))

    payload = quarter.payload(client(freeze()))

    assert [note["nt_num"] for party in payload["cdnr"] for note in party["nt"]] == ["CN-2"]
    assert payload["b2b"] == []
    row = payload["hsn"]["hsn_b2b"][0]
    assert (row["txval"], row["iamt"]) == (700.0, 126.0)  # 1,000 less the two notes of 200 and 100


def test_importing_an_iff_after_freezing_marks_the_return_as_changed(quarter: Quarter) -> None:
    quarter.month("10-2026", bill("A-1", "10-2026"))
    quarter.month("12-2026", bill("A-2", "12-2026"))
    assert client(freeze()).status == g1.FROZEN

    changed = client(g1.import_iff("12-2026", "C999", quarter.iff_file("iff.json", "10-2026", "A-1")))

    assert (changed.status, changed.version) == (g1.CHANGED, 1)
    assert client(freeze()).version == 2  # the new version leaves A-1 out


def test_an_iff_recorded_as_filed_must_be_imported_before_the_quarter_can_be_frozen(quarter: Quarter) -> None:
    quarter.month("10-2026", bill("A-1", "10-2026"))
    quarter.month("12-2026", bill("A-4", "12-2026"))
    register(quarter.workspace, "10-2026", "IFF", "AA102026000001")

    blocked = client(freeze())

    assert (blocked.status, blocked.iff_missing, blocked.version) == (g1.BLOCKED, ("10-2026",), 0)
    after = client(g1.import_iff("12-2026", "C999", quarter.iff_file("iff.json", "10-2026", "A-1")))
    assert (after.status, after.iff_missing) == (g1.READY, ())


def test_an_iff_that_was_never_filed_changes_nothing(quarter: Quarter) -> None:
    quarter.month("10-2026", bill("A-1", "10-2026"))
    register(quarter.workspace, "11-2026", "GSTR1", "AA112026000001")  # something else recorded: not an IFF

    assert client(g1.prepare_gstr1("12-2026")).status == g1.READY


@pytest.mark.parametrize(
    ("period", "gstin", "message"),
    [("12-2026", GSTIN, "is for 12-2026, but this quarter's IFF months are 10-2026 and 11-2026"),
     ("10-2026", "27AAPFU0939F1ZV", "is for GSTIN 27AAPFU0939F1ZV, not this client's"),
     ("09-2026", GSTIN, "is for 09-2026")],
)
def test_an_iff_file_for_another_month_or_client_is_refused(quarter: Quarter, period: str, gstin: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        g1.import_iff("12-2026", "C999", quarter.iff_file("iff.json", period, "A-1", gstin=gstin))

    assert iff_furnished.imported_months([(p, f) for p, f in quarter.folders.items()]) == []


def test_only_a_quarterly_client_has_an_iff_and_the_client_must_exist(quarter: Quarter) -> None:
    other = quarter.iff_file("iff.json", "10-2026", "A-1")

    with pytest.raises(ValueError, match="C200 is not a quarterly filer"):
        g1.import_iff("12-2026", "C200", other)
    with pytest.raises(ValueError, match="C404 was not found"):
        g1.import_iff("12-2026", "C404", other)


def test_an_unreadable_imported_file_is_not_counted_as_imported(quarter: Quarter) -> None:
    g1.import_iff("12-2026", "C999", quarter.iff_file("iff.json", "10-2026", "A-1"))
    saved = quarter.folders["10-2026"] / iff_furnished.IFF_DIR / "IFF_102026.json"
    dirs = list(quarter.folders.items())
    assert iff_furnished.imported_months(dirs) == ["10-2026"]

    saved.write_text("damaged", encoding="utf-8")

    assert iff_furnished.imported_months(dirs) == [] and iff_furnished.furnished_documents(dirs) == frozenset()


# ---------- other things that go with the quarter ----------
def test_an_answer_about_a_note_reaches_a_bill_in_any_month_of_the_quarter(quarter: Quarter) -> None:
    note = bill("CN-1", "10-2026", voucher_type="CRN", counterparty_gstin="", taxable_value=400.0, igst=72.0, grand_total=472.0)
    quarter.month("10-2026", bill("A-1", "10-2026"), note)
    quarter.month("12-2026", bill("A-4", "12-2026"))
    blocked = client(g1.prepare_gstr1("12-2026"))
    assert blocked.unplaced_notes == (("CRN", "CN-1"),)

    answered = client(g1.answer_notes("12-2026", "C999", {("CRN", "CN-1"): "Y"}))

    assert (answered.status, answered.unplaced_notes) == (g1.READY, ())


def test_a_monthly_client_is_not_affected(workspace: Workspace) -> None:
    for module in (g1, hygiene, bill_review, exception_review):
        workspace.bind(module)
    workspace.write_master(DEMO_CLIENT)
    folder = workspace.period_dir(DEMO_CLIENT, "12-2026") / "02_Processed"
    folder.mkdir(exist_ok=True)
    row = bill("M-1", "12-2026")
    pd.DataFrame([row], columns=COLUMNS).to_csv(folder / "canonical_ready.csv", index=False)
    pd.DataFrame([{"record_hash": "hash-M-1", "approval_status": "APPROVED"}]).to_csv(folder / bill_review.QUEUE_FILE, index=False)

    state = client(g1.prepare_gstr1("12-2026"))

    assert (state.status, state.months, state.iff_missing, state.bills) == (g1.READY, (), (), 1)
    with pytest.raises(ValueError, match="not a quarterly filer"):
        g1.import_iff("12-2026", "C999", Path("any.json"))
