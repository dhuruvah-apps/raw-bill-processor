"""Tests for gst_auto.pipeline.hygiene: GSTIN checksum, per-row rules and the period run."""
from datetime import date
from pathlib import Path
from types import ModuleType
from typing import Any

import pandas as pd
import pytest

from gst_auto.core.gstin import verify_gstin_checksum
from gst_auto.models import HsnRules
from gst_auto.pipeline import hygiene
from tests.sample_clients import Workspace

CLIENT_GSTIN = "33AABCT1234D1Z1"
VENDOR_GSTIN = "27AAPFU0939F1ZV"  # Maharashtra, checksum-valid
PERIOD = "11-2026"
MAX_DATE = date(2026, 11, 30)

CANONICAL_COLUMNS = [
    "record_hash", "client_gstin", "return_period", "supply_direction", "voucher_type", "invoice_no",
    "invoice_date", "counterparty_gstin", "pos_state_code", "hsn_sac", "taxable_value", "cgst", "sgst",
    "igst", "cess", "grand_total", "source_file",
]


def canon_row(invoice_no: str | float = "INV-1", **overrides: str | float) -> dict[str, Any]:
    """An inter-state sale (client in 33, customer in 27) that passes every hygiene rule."""
    row = {
        "record_hash": f"hash-{invoice_no}", "client_gstin": CLIENT_GSTIN, "return_period": PERIOD,
        "supply_direction": "SALES", "voucher_type": "INV", "invoice_no": invoice_no,
        "invoice_date": "2026-11-05", "counterparty_gstin": VENDOR_GSTIN, "pos_state_code": "27",
        "hsn_sac": "8471", "taxable_value": 1000.0, "cgst": 0.0, "sgst": 0.0, "igst": 180.0, "cess": 0.0,
        "grand_total": 1180.0, "source_file": "sales.csv",
    }
    row.update(overrides)
    return row


def hygiene_of(**overrides: str | float) -> str:
    row = pd.Series(canon_row(**overrides))
    return hygiene.run_row_hygiene(row, MAX_DATE)


def test_a_sale_must_have_the_hsn_digits_the_clients_turnover_needs() -> None:
    def errors(rules: HsnRules, **overrides: str | float) -> list[str]:
        row = pd.Series(canon_row(**overrides))
        found = hygiene.run_row_hygiene(row, MAX_DATE, rules)
        return found.split("; ") if found else []

    four, six = HsnRules(min_digits=4), HsnRules(min_digits=6)
    assert errors(four) == [] and errors(HsnRules()) == []
    assert errors(six)[0].startswith("HSN_RULE(the HSN/SAC code 8471 has 4 digits, but this client's turnover needs at least 6)")
    assert errors(six, hsn_sac="847130") == [] and errors(six, hsn_sac="84713010") == []
    assert errors(HsnRules(eight_digit_prefixes=("2710",)), hsn_sac="271012")[0].startswith("HSN_RULE(the HSN code 271012 must have 8 digits")
    # purchases are not reported in Table 12, so only the usual 4, 6 or 8 digits apply to them
    assert errors(six, supply_direction="PURCHASE", counterparty_gstin=CLIENT_GSTIN, pos_state_code="33",
                  cgst=90.0, sgst=90.0, igst=0.0) == []
    assert errors(six, hsn_sac="12345")[0].startswith("INVALID_HSN_LENGTH")  # a wrong length is reported once


def test_a_sale_to_an_unregistered_buyer_may_have_no_hsn_when_the_client_may_leave_it_out() -> None:
    def errors(rules: HsnRules, **overrides: str | float) -> list[str]:
        found = hygiene.run_row_hygiene(pd.Series(canon_row(**overrides)), MAX_DATE, rules)
        return found.split("; ") if found else []

    optional = HsnRules(min_digits=4, b2c_optional=True)
    unregistered = {"counterparty_gstin": "", "hsn_sac": ""}
    assert errors(optional, **unregistered) == []
    assert errors(optional, hsn_sac="")[0].startswith("INVALID_HSN_LENGTH")  # a registered buyer still needs one
    assert errors(HsnRules(min_digits=6), **unregistered)[0].startswith("INVALID_HSN_LENGTH")  # above 5 crore
    assert errors(optional, counterparty_gstin="", hsn_sac="12")[0].startswith("INVALID_HSN_LENGTH")  # a wrong code is not "none"
    assert errors(optional, supply_direction="PURCHASE", counterparty_gstin="", hsn_sac="")[0] != ""  # purchases are never relaxed


def test_a_sale_with_a_code_the_portal_does_not_list_is_flagged() -> None:
    rules = HsnRules(known_codes=frozenset({"8471", "847130"}))
    found = hygiene.run_row_hygiene(pd.Series(canon_row(hsn_sac="8472")), MAX_DATE, rules)

    assert found == "HSN_RULE(the code 8472 is not on the GST portal's HSN/SAC list)"
    assert hygiene.run_row_hygiene(pd.Series(canon_row(hsn_sac="847130")), MAX_DATE, rules) == ""


# ---------- verify_gstin_checksum ----------
@pytest.mark.parametrize("gstin", [CLIENT_GSTIN, VENDOR_GSTIN, " 27aapfu0939f1zv "])
def test_checksum_accepts_valid_gstin(gstin: str) -> None:
    assert verify_gstin_checksum(gstin)


@pytest.mark.parametrize("gstin", [
    "27AAPFU0939F1ZX",   # wrong check character
    "27AAPFU0939F1Z",    # too short
    "27AAPFU0939F1ZVV",  # too long
    "AAAAAAAAAAAAAAA",   # wrong layout
    "",
])
def test_checksum_rejects_invalid_gstin(gstin: str) -> None:
    assert not verify_gstin_checksum(gstin)


def test_period_end_date_handles_month_lengths() -> None:
    assert hygiene.period_end_date("11-2026") == date(2026, 11, 30)
    assert hygiene.period_end_date("02-2028") == date(2028, 2, 29)
    assert hygiene.period_end_date("12-2026") == date(2026, 12, 31)


# ---------- run_row_hygiene ----------
def test_clean_row_has_no_errors() -> None:
    assert hygiene_of() == ""


def test_clean_intra_state_purchase_passes() -> None:
    assert hygiene_of(supply_direction="PURCHASE", counterparty_gstin=CLIENT_GSTIN, pos_state_code="33",
                      cgst=90.0, sgst=90.0, igst=0.0) == ""


def test_blank_pos_is_derived_from_counterparty_state() -> None:
    assert hygiene_of(pos_state_code="00") == ""
    assert hygiene_of(pos_state_code="") == ""


def test_invalid_state_code_flagged() -> None:
    assert "INVALID_POS_STATE(50)" in hygiene_of(pos_state_code="50").split("; ")


def test_non_standard_tax_rate_flagged() -> None:
    errors = hygiene_of(igst=150.0, grand_total=1150.0).split("; ")
    assert "NON_STANDARD_TAX_RATE(15.00%)" in errors


def test_future_invoice_date_flagged() -> None:
    assert "FUTURE_INVOICE_DATE(2026-12-01)" in hygiene_of(invoice_date="2026-12-01").split("; ")
    assert hygiene_of(invoice_date="2026-11-30") == ""


@pytest.mark.parametrize("bad", ["05-11-2026", "", "nan"])
def test_bad_date_format_flagged(bad: str) -> None:
    assert f"BAD_DATE_FORMAT({bad})" in hygiene_of(invoice_date=bad).split("; ")


def test_checksum_failure_flagged() -> None:
    assert "GSTIN_CHECKSUM_FAIL(27AAPFU0939F1ZX)" in hygiene_of(counterparty_gstin="27AAPFU0939F1ZX").split("; ")


def test_unknown_direction_flagged() -> None:
    assert "MISSING_SUPPLY_DIRECTION" in hygiene_of(supply_direction="UNKNOWN").split("; ")


def test_purchase_with_tax_needs_supplier_gstin() -> None:
    errors = hygiene_of(supply_direction="PURCHASE", counterparty_gstin="", pos_state_code="33").split("; ")
    assert "PURCHASE_WITH_TAX_MISSING_SUPPLIER_GSTIN" in errors
    nan_errors = hygiene_of(supply_direction="PURCHASE", counterparty_gstin=float("nan"), pos_state_code="33")
    assert "PURCHASE_WITH_TAX_MISSING_SUPPLIER_GSTIN" in nan_errors.split("; ")


@pytest.mark.parametrize("bad_hsn", ["", "123", "12345", "abc"])
def test_hsn_length_flagged(bad_hsn: str) -> None:
    assert any(e.startswith("INVALID_HSN_LENGTH") for e in hygiene_of(hsn_sac=bad_hsn).split("; "))


@pytest.mark.parametrize("good_hsn", ["8471", "847130", "84713010"])
def test_valid_hsn_lengths_pass(good_hsn: str) -> None:
    assert hygiene_of(hsn_sac=good_hsn) == ""


def test_intra_state_supply_checks() -> None:
    intra = {"counterparty_gstin": CLIENT_GSTIN, "pos_state_code": "33"}
    assert any(e.startswith("INTRA_STATE_WITH_IGST") for e in
               hygiene_of(**intra, cgst=0.0, sgst=0.0, igst=180.0).split("; "))
    assert any(e.startswith("INTRA_STATE_MISSING_CGST_SGST") for e in
               hygiene_of(**intra, cgst=180.0, sgst=0.0, igst=0.0).split("; "))
    assert any(e.startswith("CGST_SGST_UNEQUAL") for e in
               hygiene_of(**intra, cgst=100.0, sgst=80.0, igst=0.0).split("; "))


def test_inter_state_supply_checks() -> None:
    assert any(e.startswith("INTER_STATE_WITH_CGST_SGST") for e in
               hygiene_of(cgst=90.0, sgst=90.0, igst=0.0).split("; "))
    assert hygiene_of(cgst=0.0, sgst=0.0, igst=0.0) == ""  # zero-rated: nothing to check


def test_multiple_errors_are_joined() -> None:
    errors = hygiene_of(invoice_date="bad", hsn_sac="1", pos_state_code="50").split("; ")
    assert len(errors) == 3


# ---------- run_hygiene_for_period ----------
@pytest.fixture
def hy(workspace: Workspace) -> ModuleType:
    workspace.write_master()
    return workspace.bind(hygiene)


class Client:
    def __init__(self, workspace: Workspace, client: dict[str, str] | None = None) -> None:
        self.proc = workspace.period_dir(client or workspace.client) / "02_Processed"
        self.exc = self.proc.parent / "03_Exceptions"
        self.proc.mkdir(exist_ok=True)

    def write_canonical(self, *rows: dict[str, Any]) -> None:
        pd.DataFrame(rows or [canon_row()], columns=CANONICAL_COLUMNS).to_csv(
            self.proc / "canonical_ready.csv", index=False)

    def passed(self, name: str = "hygiene_passed.csv") -> pd.DataFrame:
        return pd.read_csv(self.proc / name, dtype=str)


def consolidated(workspace: Workspace) -> Path:
    return workspace.reports / PERIOD / "03_Hygiene" / f"all_hygiene_exceptions_{PERIOD}.csv"


def purchase_row(invoice_no: str = "PUR-1", **overrides: str | float) -> dict[str, Any]:
    return canon_row(invoice_no, supply_direction="PURCHASE", counterparty_gstin=VENDOR_GSTIN,
                     pos_state_code="33", **overrides)


def test_all_clear_splits_sales_and_purchases(
        hy: ModuleType, workspace: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    client = Client(workspace)
    client.write_canonical(canon_row("S-1"), purchase_row("P-1"))

    hy.run_hygiene_for_period(PERIOD)

    assert sorted(client.passed()["invoice_no"]) == ["P-1", "S-1"]
    assert client.passed("sales_hygiene_passed.csv")["invoice_no"].tolist() == ["S-1"]
    assert client.passed("purchase_hygiene_passed.csv")["invoice_no"].tolist() == ["P-1"]
    assert "hygiene_errors" not in client.passed().columns
    assert not (client.exc / "hygiene_exceptions.csv").exists()
    assert not consolidated(workspace).exists()
    out = capsys.readouterr().out
    assert "READY_FOR_STEP4" in out
    assert "[All Clear] Zero hygiene violations" in out


def test_flagged_rows_are_split_and_reported(
        hy: ModuleType, workspace: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    client = Client(workspace)
    client.write_canonical(canon_row("GOOD"), canon_row("BAD", invoice_date="2026-12-15"))

    hy.run_hygiene_for_period(PERIOD)

    assert client.passed()["invoice_no"].tolist() == ["GOOD"]
    flagged = pd.read_csv(client.exc / "hygiene_exceptions.csv", dtype=str)
    assert flagged["invoice_no"].tolist() == ["BAD"]
    assert flagged["hygiene_errors"].tolist() == ["FUTURE_INVOICE_DATE(2026-12-15)"]

    master = pd.read_csv(consolidated(workspace), dtype=str)
    assert master.columns[:2].tolist() == ["client_code", "legal_name"]
    assert master["client_code"].tolist() == ["C999"]
    assert master["legal_name"].tolist() == ["Demo Engineering Pvt Ltd"]
    assert master["invoice_no"].tolist() == ["BAD"]

    out = capsys.readouterr().out
    assert "HYGIENE_REVIEW" in out
    assert "[Action Needed]" in out


def test_exceptions_are_deleted_once_data_is_fixed(
        hy: ModuleType, workspace: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    client = Client(workspace)
    client.write_canonical(canon_row("BAD", invoice_date="2026-12-15"))
    hy.run_hygiene_for_period(PERIOD)
    assert (client.exc / "hygiene_exceptions.csv").exists()
    assert consolidated(workspace).exists()

    client.write_canonical(canon_row("BAD", invoice_date="2026-11-15"))
    hy.run_hygiene_for_period(PERIOD)

    assert not (client.exc / "hygiene_exceptions.csv").exists()
    assert not consolidated(workspace).exists()
    assert client.passed()["invoice_no"].tolist() == ["BAD"]
    assert "[All Clear]" in capsys.readouterr().out


def test_stale_exceptions_removed_when_canonical_disappears(
        hy: ModuleType, workspace: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    client = Client(workspace)
    client.write_canonical(canon_row("BAD", invoice_date="2026-12-15"))
    hy.run_hygiene_for_period(PERIOD)
    assert (client.exc / "hygiene_exceptions.csv").exists()

    (client.proc / "canonical_ready.csv").unlink()
    hy.run_hygiene_for_period(PERIOD)

    assert not (client.exc / "hygiene_exceptions.csv").exists()
    assert not consolidated(workspace).exists()
    assert "NO_DATA" in capsys.readouterr().out


def test_empty_canonical_clears_stale_exceptions(
        hy: ModuleType, workspace: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    client = Client(workspace)
    client.exc.mkdir(exist_ok=True)
    (client.exc / "hygiene_exceptions.csv").write_text("stale\n1\n", encoding="utf-8")
    pd.DataFrame(columns=CANONICAL_COLUMNS).to_csv(client.proc / "canonical_ready.csv", index=False)

    hy.run_hygiene_for_period(PERIOD)

    assert not (client.exc / "hygiene_exceptions.csv").exists()
    assert "EMPTY_FILE" in capsys.readouterr().out


def test_consolidated_report_lists_only_flagged_clients(hy: ModuleType, workspace: Workspace) -> None:
    second = {**workspace.client, "client_code": "C888", "legal_name": "Other Traders", "gstin": VENDOR_GSTIN}
    workspace.write_master(workspace.client, second)
    good, bad = Client(workspace), Client(workspace, second)
    good.write_canonical(canon_row("OK-1"))
    bad.write_canonical(canon_row("BAD-1", client_gstin=VENDOR_GSTIN, counterparty_gstin=CLIENT_GSTIN,
                                  pos_state_code="33", hsn_sac="1"))

    hy.run_hygiene_for_period(PERIOD)

    master = pd.read_csv(consolidated(workspace), dtype=str)
    assert master["client_code"].tolist() == ["C888"]
    assert not (good.exc / "hygiene_exceptions.csv").exists()
    assert (bad.exc / "hygiene_exceptions.csv").exists()


def test_run_requires_master_csv(workspace: Workspace) -> None:
    workspace.bind(hygiene)
    with pytest.raises(FileNotFoundError, match=r"client_master\.csv"):
        hygiene.run_hygiene_for_period(PERIOD)


def test_the_report_counts_what_was_found_per_client(hy: ModuleType, workspace: Workspace) -> None:
    client = Client(workspace)
    client.write_canonical(canon_row("S-1"), purchase_row("P-1"), canon_row("BAD", invoice_date="2026-12-15"))

    report = hy.run_hygiene_for_period(PERIOD)

    (result,) = report.clients
    assert (result.code, result.sales_ok, result.purchases_ok, result.flagged, result.status) == (
        "C999", 1, 1, 1, hygiene.NEEDS_REVIEW)
    assert (report.checked, report.flagged, report.not_approved) == (3, 1, 0)
    assert report.exceptions_report == consolidated(workspace)


def approve(client: Client, *hashes: str) -> None:
    rows = [{"record_hash": h, "approval_status": "APPROVED"} for h in hashes]
    pd.DataFrame(rows, columns=["record_hash", "approval_status"]).to_csv(client.proc / "bill_approval_queue.csv", index=False)


def test_an_approved_only_run_leaves_out_bills_nobody_has_approved(hy: ModuleType, workspace: Workspace) -> None:
    client = Client(workspace)
    client.write_canonical(canon_row("S-1"), canon_row("S-2"), canon_row("S-3"))
    approve(client, "hash-S-1", "hash-S-2")

    report = hy.run_hygiene_for_period(PERIOD, approved_only=True)

    assert client.passed()["invoice_no"].tolist() == ["S-1", "S-2"]
    (result,) = report.clients
    assert (result.sales_ok, result.not_approved) == (2, 1)
    assert report.exceptions_report is None


def test_an_approved_only_run_with_nothing_approved_says_so(hy: ModuleType, workspace: Workspace) -> None:
    client = Client(workspace)
    client.write_canonical(canon_row("S-1"))

    report = hy.run_hygiene_for_period(PERIOD, approved_only=True)

    (result,) = report.clients
    assert (result.status, result.not_approved, report.checked) == (hygiene.NONE_APPROVED, 1, 0)


def test_files_from_an_earlier_run_are_removed_when_nothing_is_approved_any_more(hy: ModuleType, workspace: Workspace) -> None:
    client = Client(workspace)
    client.write_canonical(canon_row("S-1"), purchase_row("P-1"))
    approve(client, "hash-S-1", "hash-P-1")
    hy.run_hygiene_for_period(PERIOD, approved_only=True)
    assert (client.proc / "sales_hygiene_passed.csv").exists()

    approve(client)  # every approval is withdrawn
    report = hy.run_hygiene_for_period(PERIOD, approved_only=True)

    assert report.clients[0].status == hygiene.NONE_APPROVED
    for name in hygiene.PASSED_FILES:
        assert not (client.proc / name).exists()  # a stale sales file must never feed a return


def test_a_period_in_the_next_financial_year_uses_its_own_folders(hy: ModuleType, workspace: Workspace) -> None:
    folder = workspace.period_dir(period="04-2027", fy="2027-28") / "02_Processed"
    folder.mkdir()
    pd.DataFrame([canon_row("S-1", invoice_date="2027-04-05", return_period="04-2027")], columns=CANONICAL_COLUMNS).to_csv(
        folder / "canonical_ready.csv", index=False)

    report = hy.run_hygiene_for_period("04-2027")

    assert report.clients[0].sales_ok == 1
    assert (folder / "sales_hygiene_passed.csv").exists()
