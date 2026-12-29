from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Self

import pandas as pd
import pytest

from gst_auto.core import app_settings
from gst_auto.core.periods import fy_periods
from gst_auto.pipeline import filing_tracker_and_audit as ft

if TYPE_CHECKING:
    from email.message import EmailMessage

    from tests.sample_clients import Workspace

TODAY = date(2026, 12, 17)
FY = "2026-27"
GSTIN = "33AABCT1234D1Z1"  # state 33 -> QRMP "group 1"
OTHER_STATE_GSTIN = "07AABCT1234D1Z1"


class FrozenDate(date):
    @classmethod
    def today(cls) -> Self:
        return cls(TODAY.year, TODAY.month, TODAY.day)


@pytest.fixture
def tracker(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> Workspace:
    workspace.bind(ft)
    monkeypatch.setattr(ft, "date", FrozenDate)
    workspace.write_master()
    return workspace


def client(freq: str = "Monthly", gstin: str = GSTIN, code: str = "C999") -> dict[str, str]:
    return {"client_code": code, "legal_name": "Demo Engineering", "gstin": gstin, "filing_frequency": freq}


def read_register(ws: Workspace) -> pd.DataFrame:
    path = ws.reports / "annual" / FY / f"filing_register_{FY}.csv"
    return pd.read_csv(path, dtype=str).fillna("")


def register_row(df: pd.DataFrame, period: str, return_type: str, gstin: str = GSTIN) -> pd.Series[Any]:
    rows = df[(df["gstin"] == gstin) & (df["period"] == period) & (df["return_type"] == return_type)]
    assert len(rows) == 1
    return rows.iloc[0]


def read_notices(ws: Workspace) -> pd.DataFrame:
    return pd.read_csv(ws.reports / "annual" / FY / f"gst_notices_register_{FY}.csv", dtype=str).fillna("")


def iso(offset_days: int) -> str:
    return (TODAY + timedelta(days=offset_days)).isoformat()


# ---------- pure helpers ----------

@pytest.mark.parametrize(
    "period, rtype, freq, gstin, expected",
    [
        ("11-2026", "GSTR1", "Monthly", GSTIN, date(2026, 12, 11)),
        ("11-2026", "GSTR3B", "Monthly", GSTIN, date(2026, 12, 20)),
        ("12-2026", "GSTR1", "Monthly", GSTIN, date(2027, 1, 11)),
        ("12-2026", "GSTR3B", "Monthly", GSTIN, date(2027, 1, 20)),
        ("09-2026", "GSTR1", "QRMP", GSTIN, date(2026, 10, 13)),
        ("10-2026", "IFF", "QRMP", GSTIN, date(2026, 11, 13)),  # the optional invoice furnishing facility
        ("10-2026", "PMT06", "QRMP", GSTIN, date(2026, 11, 25)),  # the monthly payment of a quarterly filer
        ("11-2026", "PMT06", "Quarterly", GSTIN, date(2026, 12, 25)),
        ("09-2026", "GSTR3B", " qrmp ", GSTIN, date(2026, 10, 22)),
        ("09-2026", "GSTR3B", "QRMP", OTHER_STATE_GSTIN, date(2026, 10, 24)),
        ("09-2026", "GSTR3B", "Monthly", OTHER_STATE_GSTIN, date(2026, 10, 20)),
        ("03-2027", "GSTR3B", "QRMP", GSTIN, date(2027, 4, 22)),
        ("09-2026", "GSTR1", "Quarterly", GSTIN, date(2026, 10, 13)),  # what the master data stores
        ("09-2026", "GSTR3B", "Quarterly", OTHER_STATE_GSTIN, date(2026, 10, 24)),
    ],
)
def test_statutory_due_date(period: str, rtype: str, freq: str, gstin: str, expected: date) -> None:
    assert ft.get_statutory_due_date(period, rtype, freq, gstin) == expected


@pytest.mark.parametrize("month, year, expected", [(1, 2026, (2, 2026)), (12, 2026, (1, 2027))])
def test_next_month_year(month: int, year: int, expected: tuple[int, int]) -> None:
    assert ft.next_month_year(month, year) == expected


DUE = date(2026, 12, 20)


def test_late_fee_zero_when_filed_on_time_or_not_yet_due() -> None:
    assert ft.calculate_late_fee_and_interest(DUE, "2026-12-20", False, 1000, TODAY) == (0, 0.0, 0.0)
    assert ft.calculate_late_fee_and_interest(DUE, "", False, 1000, DUE) == (0, 0.0, 0.0)


def test_late_fee_and_18_percent_interest_for_filed_return() -> None:
    days, fee, interest = ft.calculate_late_fee_and_interest(DUE, "2026-12-23", False, 10000, TODAY)
    assert (days, fee) == (3, 150.0)
    assert interest == round(10000 * 0.18 * 3 / 365, 2) == 14.79


def test_unfiled_return_accrues_until_reference_date() -> None:
    days, fee, interest = ft.calculate_late_fee_and_interest(DUE, "", True, 0, date(2026, 12, 25))
    assert (days, fee, interest) == (5, 100.0, 0.0)


@pytest.mark.parametrize("is_nil, delay, expected_fee", [(True, 40, 500.0), (False, 150, 5000.0), (True, 10, 200.0)])
def test_late_fee_caps(is_nil: bool, delay: int, expected_fee: float) -> None:
    filed = (DUE + timedelta(days=delay)).isoformat()
    assert ft.calculate_late_fee_and_interest(DUE, filed, is_nil, 0, TODAY)[1] == expected_fee


@pytest.mark.parametrize(
    ("band", "is_nil", "expected"),
    [("Up to 1.5 crore", False, 2000.0), ("1.5 to 5 crore", False, 5000.0), ("Above 5 crore", False, 10000.0),
     ("", False, 5000.0), ("Above 5 crore", True, 500.0), ("Up to 1.5 crore", True, 500.0)],
)
def test_the_late_fee_cap_follows_the_turnover_band(band: str, is_nil: bool, expected: float) -> None:
    filed = (DUE + timedelta(days=400)).isoformat()  # long enough to reach any cap

    assert ft.calculate_late_fee_and_interest(DUE, filed, is_nil, 0, TODAY, band=band)[1] == expected


def test_a_late_fee_below_the_cap_is_the_daily_amount() -> None:
    assert ft.calculate_late_fee_and_interest(DUE, "2026-12-30", False, 0, TODAY, band="Up to 1.5 crore")[1] == 500.0
    assert ft.calculate_late_fee_and_interest(DUE, "2026-12-30", True, 0, TODAY, band="Above 5 crore")[1] == 200.0


@pytest.mark.parametrize(
    ("return_type", "is_nil", "interest"),
    [("GSTR3B", False, 14.79), ("GSTR3B", True, 0.0), ("GSTR1", False, 0.0), ("GSTR1", True, 0.0)],
)
def test_interest_is_worked_out_only_for_a_gstr3b_that_is_not_nil(return_type: str, is_nil: bool, interest: float) -> None:
    days, fee, charged = ft.calculate_late_fee_and_interest(DUE, "2026-12-23", is_nil, 10000, TODAY, return_type=return_type)

    assert days == 3 and fee == (60.0 if is_nil else 150.0)  # the late fee is charged either way
    assert charged == interest


def test_negative_cash_has_no_interest_and_bad_date_is_ignored() -> None:
    assert ft.calculate_late_fee_and_interest(DUE, "2026-12-30", False, -500, TODAY)[2] == 0.0
    assert ft.calculate_late_fee_and_interest(DUE, "30/12/2026", False, 500, TODAY) == (0, 0.0, 0.0)


def test_notice_default_sla_days() -> None:
    assert ft.notice_sla_days()["ASMT-10"] == 30
    assert ft.notice_sla_days()["DRC-01A"] == 15
    assert ft.notice_sla_days()["REG-17"] == 7


def test_changed_settings_change_due_dates_late_fee_and_interest() -> None:
    app_settings.save({"due_day_gstr3b": 18, "late_fee_daily": 100.0, "interest_rate_percent": 12.0})
    due = ft.get_statutory_due_date("11-2026", "GSTR3B", "MONTHLY", "33AAAAA0000A1Z5")
    assert due == date(2026, 12, 18)
    days, fee, interest = ft.calculate_late_fee_and_interest(date(2026, 12, 18), "2026-12-28", False, 36500.0, TODAY)
    assert (days, fee, interest) == (10, 1000.0, 120.0)


# ---------- filing register ----------

def test_sync_filing_register_creates_row_per_client_period_and_return(tracker: Workspace) -> None:
    df = ft.sync_filing_register([client(), client("QRMP", OTHER_STATE_GSTIN, "C998")], ["10-2026", "12-2026"])

    path = tracker.reports / "annual" / FY / f"filing_register_{FY}.csv"
    assert path.exists()
    assert len(df) == 8  # monthly: 2x2; QRMP: IFF and PMT-06 in 10-2026, GSTR-1 and GSTR-3B in the quarter-end 12-2026
    saved = read_register(tracker)
    assert list(saved.columns) == list(df.columns)
    assert saved[saved["gstin"] == OTHER_STATE_GSTIN]["return_type"].tolist() == ["IFF", "PMT06", "GSTR1", "GSTR3B"]
    assert (tracker.clients / f"C999_{GSTIN}" / FY / "10-2026" / "08_Filed_Acknowledgments").is_dir()


def test_a_quarterly_client_gets_the_same_returns_as_a_qrmp_one(tracker: Workspace) -> None:
    df = ft.sync_filing_register([client("Quarterly", OTHER_STATE_GSTIN, "C998")], ["10-2026", "12-2026"])

    assert df["return_type"].tolist() == ["IFF", "PMT06", "GSTR1", "GSTR3B"]  # no monthly GSTR-1 in the other months


@pytest.mark.parametrize(
    ("freq", "month", "expected"),
    [("Monthly", 10, ["GSTR1", "GSTR3B"]), ("QRMP", 10, ["IFF", "PMT06"]), ("Quarterly", 11, ["IFF", "PMT06"]),
     ("QRMP", 12, ["GSTR1", "GSTR3B"]), ("Quarterly", 3, ["GSTR1", "GSTR3B"])],
)
def test_the_returns_of_a_month(freq: str, month: int, expected: list[str]) -> None:
    assert ft.returns_for(freq, month) == expected


def test_the_registers_late_fee_uses_the_clients_band_and_gstr1_carries_no_interest(tracker: Workspace) -> None:
    big = {**client("Monthly", GSTIN, "C998"), "turnover_band": "Above 5 crore"}
    small = {**client("Monthly", OTHER_STATE_GSTIN, "C997"), "turnover_band": "Up to 1.5 crore"}
    df = ft.sync_filing_register([big, small], ["04-2026"])  # long overdue on 17 Dec 2026: every cap is reached

    fees = {(r["gstin"], r["return_type"]): (r["late_fee_rs"], r["interest_rs"]) for _, r in df.iterrows()}
    assert fees[(GSTIN, "GSTR1")] == ("10000.00", "0.00")
    assert fees[(OTHER_STATE_GSTIN, "GSTR1")] == ("2000.00", "0.00")
    assert fees[(GSTIN, "GSTR3B")][0] == "10000.00"


def test_the_optional_iff_and_the_conditional_payment_are_never_overdue_or_charged(tracker: Workspace) -> None:
    df = ft.sync_filing_register([client("QRMP", GSTIN, "C998")], ["10-2026"])  # both were due in November

    iff, pmt = register_row(df, "10-2026", "IFF"), register_row(df, "10-2026", "PMT06")
    assert (iff["due_date"], iff["filing_status"], iff["late_fee_rs"]) == ("2026-11-13", "OPTIONAL", "0.00")
    assert (pmt["due_date"], pmt["filing_status"], pmt["late_fee_rs"], pmt["interest_rs"]) == (
        "2026-11-25", "PAY_IF_DUE", "0.00", "0.00")
    assert not ft.is_unfiled("OPTIONAL") and not ft.is_unfiled("PAY_IF_DUE") and not ft.is_unfiled("FILED_LATE")
    assert ft.is_unfiled("PENDING") and ft.is_unfiled("OVERDUE")

    ft.log_arn_entry(GSTIN, "10-2026", "IFF", "ab123", "2026-11-12")
    assert register_row(ft.sync_filing_register([client("QRMP", GSTIN, "C998")], ["10-2026"]), "10-2026", "IFF")[
        "filing_status"] == "FILED_ON_TIME"


def test_a_monthly_gstr1_row_listed_for_a_quarterly_client_before_is_dropped_unless_it_was_filed(tracker: Workspace) -> None:
    ft.sync_filing_register([client("Monthly")], ["10-2026", "11-2026"])  # the client was filed as monthly at first
    ft.log_arn_entry(GSTIN, "11-2026", "GSTR1", "AB999", "2026-12-10")

    df = ft.sync_filing_register([client("QRMP")], ["10-2026", "11-2026"])

    assert df["return_type"].tolist() == ["IFF", "PMT06", "GSTR1", "IFF", "PMT06"]
    assert df[df["return_type"] == "GSTR1"]["arn"].tolist() == ["AB999"]  # kept: an acknowledgement was recorded on it


def test_sync_filing_register_statuses_and_late_fees(tracker: Workspace) -> None:
    ft.sync_filing_register([client()], ["11-2026", "12-2026"])
    reg = read_register(tracker)

    overdue = register_row(reg, "11-2026", "GSTR1")
    assert overdue["due_date"] == "2026-12-11"
    assert overdue["filing_status"] == "OVERDUE"
    assert (overdue["delay_days"], overdue["late_fee_rs"]) == ("6", "300.00")
    assert register_row(reg, "11-2026", "GSTR3B")["filing_status"] == "PENDING"  # due 20-Dec, today 17-Dec
    assert register_row(reg, "12-2026", "GSTR1")["filing_status"] == "PENDING"


def test_sync_filing_register_ready_states_and_ack_hash(tracker: Workspace) -> None:
    period_dir = tracker.period_dir(client(), "12-2026")
    snap = period_dir / "04_GSTR1_Snapshot"
    snap.mkdir()
    (snap / "snapshot_manifest.json").write_text(
        json.dumps({"snapshots": [{"totals": {"net_igst": 10, "net_cgst": 5, "net_sgst": 5}, "gstr1_json_sha256": "abc123"}]}),
        encoding="utf-8",
    )
    draft = period_dir / "07_GSTR3B_Draft"
    draft.mkdir()
    (draft / f"GSTR3B_Draft_{GSTIN}_122026.json").write_text(
        json.dumps({"client_approval": {"status": "CLIENT_APPROVED"}}), encoding="utf-8"
    )
    ack = period_dir / "08_Filed_Acknowledgments"
    ack.mkdir()
    (ack / "GSTR-3B_ack.pdf").write_bytes(b"pdf-bytes")

    ft.sync_filing_register([client()], ["12-2026"])
    reg = read_register(tracker)

    g1, g3b = register_row(reg, "12-2026", "GSTR1"), register_row(reg, "12-2026", "GSTR3B")
    assert g1["filing_status"] == "READY_SNAPSHOT_FROZEN"
    assert g1["snapshot_sha256"] == "abc123"
    assert g3b["filing_status"] == "READY_CLIENT_APPROVED"
    assert g3b["ack_pdf_sha256"] == ft.sha256_file(ack / "GSTR-3B_ack.pdf")
    assert g1["ack_pdf_sha256"] == ""


def test_log_arn_entry_marks_filed_on_time_or_late(tracker: Workspace) -> None:
    ft.sync_filing_register([client()], ["11-2026"])

    ft.log_arn_entry(GSTIN.lower(), "11-2026", "gstr1", "aa1234", "2026-12-10")
    ft.log_arn_entry(GSTIN, "11-2026", "GSTR3B", "bb5678", "2026-12-23")
    reg = ft.sync_filing_register([client()], ["11-2026"])

    g1, g3b = register_row(reg, "11-2026", "GSTR1"), register_row(reg, "11-2026", "GSTR3B")
    assert (g1["arn"], g1["filing_status"], g1["delay_days"]) == ("AA1234", "FILED_ON_TIME", "0")
    assert (g3b["arn"], g3b["filing_status"], g3b["delay_days"], g3b["late_fee_rs"]) == ("BB5678", "FILED_LATE", "3", "150.00")


def test_late_gstr3b_interest_uses_net_cash_from_draft(tracker: Workspace) -> None:
    draft = tracker.period_dir(client(), "11-2026") / "07_GSTR3B_Draft"
    draft.mkdir()
    (draft / f"GSTR3B_Draft_{GSTIN}_112026.json").write_text(
        json.dumps({"table_6_1_payment_setoff": {"net_cash_challan_payable": 10000}}), encoding="utf-8"
    )
    ft.sync_filing_register([client()], ["11-2026"])
    ft.log_arn_entry(GSTIN, "11-2026", "GSTR3B", "arn1", "2026-12-23")

    row = register_row(ft.sync_filing_register([client()], ["11-2026"]), "11-2026", "GSTR3B")
    assert row["interest_rs"] == "14.79"


def test_log_arn_entry_errors(tracker: Workspace) -> None:
    with pytest.raises(FileNotFoundError):
        ft.log_arn_entry(GSTIN, "11-2026", "GSTR1", "ARN1", "2026-12-01")

    ft.sync_filing_register([client()], ["11-2026"])
    with pytest.raises(ValueError, match="No matching entry"):
        ft.log_arn_entry(GSTIN, "04-2026", "GSTR1", "ARN1", "2026-12-01")


# ---------- notices ----------

def test_sync_notices_creates_empty_register_and_notice_folders(tracker: Workspace) -> None:
    df = ft.sync_and_evaluate_notices([client()])

    assert df.empty
    assert (tracker.reports / "annual" / FY / f"gst_notices_register_{FY}.csv").exists()
    assert (tracker.clients / f"C999_{GSTIN}" / FY / "09_Notices_And_Replies").is_dir()


def test_log_portal_notice_applies_default_sla_days_and_sections(
    tracker: Workspace, caplog: pytest.LogCaptureFixture
) -> None:
    ft.log_portal_notice(GSTIN.lower(), "asmt-10", "zd01", iso(-10), demand_rs=1500)
    ft.log_portal_notice(GSTIN, "DRC-01A", "zd02", iso(-10))
    ft.log_portal_notice(GSTIN, "OTHER", "zd03", iso(-10), section_invoked="Sec 16")

    notices = read_notices(tracker).set_index("notice_ref_id")
    assert notices.loc["ZD01", "reply_due_date"] == iso(20)  # ASMT-10: 30 days
    assert notices.loc["ZD01", "section_invoked"] == "Sec 61"
    assert notices.loc["ZD01", "demand_amount_rs"] == "1500.00"
    assert notices.loc["ZD01", "client_code"] == "C999"
    assert notices.loc["ZD02", "reply_due_date"] == iso(5)  # DRC-01A: 15 days
    assert notices.loc["ZD02", "section_invoked"] == "Sec 73/74"
    assert notices.loc["ZD03", "reply_due_date"] == iso(20)  # unknown form: 30 days
    assert notices.loc["ZD03", "section_invoked"] == "Sec 16"
    assert "[NOTICE LOGGED]" in caplog.text


def test_log_portal_notice_same_ref_replaces_row(tracker: Workspace) -> None:
    ft.log_portal_notice(GSTIN, "ASMT-10", "ZD01", iso(0), demand_rs=100)
    ft.log_portal_notice(GSTIN, "ASMT-10", "zd01", iso(0), demand_rs=250)

    notices = read_notices(tracker)
    assert len(notices) == 1
    assert notices.loc[0, "demand_amount_rs"] == "250.00"


def test_log_portal_notice_errors(tracker: Workspace) -> None:
    with pytest.raises(ValueError, match="not found in client_master"):
        ft.log_portal_notice("29AAAAA0000A1Z5", "ASMT-10", "ZD01", iso(0))

    tracker.data.joinpath("client_master.csv").unlink()
    with pytest.raises(FileNotFoundError):
        ft.log_portal_notice(GSTIN, "ASMT-10", "ZD01", iso(0))


@pytest.mark.parametrize(
    "due_offset, expected",
    [
        (-3, "OVERDUE(3d)"),
        (0, "URGENT_(0d_left)"),
        (7, "URGENT_(7d_left)"),
        (8, "OPEN(8d_left)"),
        (45, "OPEN(45d_left)"),
    ],
)
def test_notice_sla_status_from_days_remaining(tracker: Workspace, due_offset: int, expected: str) -> None:
    ft.log_portal_notice(GSTIN, "ASMT-10", "ZD01", iso(-30), due_date_str=iso(due_offset))

    row = read_notices(tracker).iloc[0]
    assert row["sla_status"] == expected
    assert row["days_remaining"] == str(due_offset)


def test_log_notice_reply_closes_notice(tracker: Workspace, caplog: pytest.LogCaptureFixture) -> None:
    ft.log_portal_notice(GSTIN, "ASMT-10", "ZD01", iso(-30), due_date_str=iso(-1))
    assert str(read_notices(tracker).loc[0, "sla_status"]).startswith("OVERDUE")

    ft.log_notice_reply("zd01", "reply-arn-9", iso(0))
    ft.sync_and_evaluate_notices([client()])

    row = read_notices(tracker).iloc[0]
    assert (row["reply_arn"], row["reply_filed_date"], row["sla_status"]) == ("REPLY-ARN-9", iso(0), "REPLIED_CLOSED")
    assert "[NOTICE REPLY LOGGED]" in caplog.text


def test_log_notice_reply_errors(tracker: Workspace) -> None:
    with pytest.raises(FileNotFoundError):
        ft.log_notice_reply("ZD01", "ARN", iso(0))

    ft.log_portal_notice(GSTIN, "ASMT-10", "ZD01", iso(0))
    with pytest.raises(ValueError, match="not found"):
        ft.log_notice_reply("NOPE", "ARN", iso(0))


def test_sync_notices_hashes_matching_pdf(tracker: Workspace) -> None:
    ft.log_portal_notice(GSTIN, "ASMT-10", "ZD-3301/26", iso(0))
    pdf = tracker.clients / f"C999_{GSTIN}" / FY / "09_Notices_And_Replies" / "Notice_ZD330126.pdf"
    pdf.write_bytes(b"notice")

    ft.sync_and_evaluate_notices([client()])

    assert read_notices(tracker).loc[0, "notice_pdf_sha256"] == ft.sha256_file(pdf)


def test_partner_alert_dry_run_lists_escalation_tiers(
    tracker: Workspace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PARTNER_ALERT_EMAILS", "partner@example.com")
    ft.log_portal_notice(GSTIN, "ASMT-10", "LATE1", iso(-30), due_date_str=iso(-2))
    ft.log_portal_notice(GSTIN, "ASMT-10", "SOON1", iso(-30), due_date_str=iso(1))
    ft.log_portal_notice(GSTIN, "ASMT-10", "WEEK1", iso(-30), due_date_str=iso(6))
    ft.log_portal_notice(GSTIN, "ASMT-10", "FAR1", iso(-30), due_date_str=iso(40))
    capsys.readouterr()

    ft.send_partner_notice_sla_alerts(read_notices(tracker), dry_run=True)

    out = capsys.readouterr().out
    assert "[DRY RUN] Would email partner alert to partner@example.com" in out
    assert "[OVERDUE]" in out and "[CRITICAL_48H]" in out and "[URGENT_7D]" in out
    assert "FAR1" not in out
    assert not (tracker.reports / "annual" / FY / "sent_notice_sla_alerts_log.csv").exists()


# ---------- run_step11 ----------

def test_run_step11_smoke_without_alerts(tracker: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    ft.log_portal_notice(GSTIN, "ASMT-10", "ZD01", iso(-30), due_date_str=iso(3))
    capsys.readouterr()

    ft.run_step11(period="11-2026", send_alerts=False)

    out = capsys.readouterr().out
    assert "STEP 11-N FILING & ARN TRACKER | Period: 11-2026" in out
    assert "ACTIVE PORTAL NOTICES" in out and "URGENT_(3d_left)" in out
    assert "[Saved] Filing Register" in out
    reg = read_register(tracker)
    assert set(reg["period"]) == {"11-2026"}
    assert len(reg) == 2


def test_run_step11_annual_writes_gstr9_workbook(tracker: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    ft.run_step11(period="11-2026", run_annual=True)

    reg = read_register(tracker)
    assert len(reg) == len(fy_periods(FY)) * 2
    xlsx = tracker.reports / "annual" / FY / f"GSTR9_Annual_Audit_{FY}.xlsx"
    sheets = pd.read_excel(xlsx, sheet_name=None)
    assert set(sheets) == {"GSTR9_9C_Annual_Rollup", "Monthly_ARN_Register", "Portal_Notices_Tracker"}
    rollup = sheets["GSTR9_9C_Annual_Rollup"].iloc[0]
    assert rollup["client_code"] == "C999"
    assert rollup["returns_filed"] == 0
    assert rollup["gstr9_readiness"] == "TALLIED_FOR_GSTR9"
    assert "ANNUAL GSTR-9" in capsys.readouterr().out


def test_run_step11_requires_client_master(tracker: Workspace) -> None:
    tracker.data.joinpath("client_master.csv").unlink()
    with pytest.raises(FileNotFoundError):
        ft.run_step11()


# ---------- the next financial year ----------
class NextYearDate(date):
    @classmethod
    def today(cls) -> Self:
        return cls(2027, 5, 10)


def test_a_period_in_the_next_financial_year_has_its_own_register(tracker: Workspace) -> None:
    ft.sync_filing_register([client()], ["04-2027"])
    ft.log_arn_entry(GSTIN, "04-2027", "GSTR1", "AA0427000001", "2027-05-09")

    register = pd.read_csv(tracker.reports / "annual" / "2027-28" / "filing_register_2027-28.csv", dtype=str).fillna("")
    assert not (tracker.reports / "annual" / FY / "filing_register_2026-27.csv").exists()
    assert register.loc[register["return_type"] == "GSTR1", "arn"].tolist() == ["AA0427000001"]


def test_notices_are_kept_in_the_current_financial_year_unless_told_otherwise(
    tracker: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ft, "date", NextYearDate)

    ft.log_portal_notice(GSTIN, "ASMT-10", "ZD-27", "2027-05-01")
    ft.log_portal_notice(GSTIN, "ASMT-10", "ZD-26", "2027-02-01", fy="2026-27")

    this_year = pd.read_csv(tracker.reports / "annual" / "2027-28" / "gst_notices_register_2027-28.csv", dtype=str)
    last_year = pd.read_csv(tracker.reports / "annual" / FY / f"gst_notices_register_{FY}.csv", dtype=str)
    assert this_year["notice_ref_id"].tolist() == ["ZD-27"]
    assert last_year["notice_ref_id"].tolist() == ["ZD-26"]
    ft.log_notice_reply("zd-26", "AA0001", "2027-04-01", fy="2026-27")
    assert pd.read_csv(tracker.reports / "annual" / FY / f"gst_notices_register_{FY}.csv", dtype=str)["reply_arn"].tolist() == ["AA0001"]


# ---------- partner alerts: plan, send, do not repeat ----------
class FakeSmtp:
    def __init__(self) -> None:
        self.sent: list[EmailMessage] = []
        self.closed = False

    def send_message(self, msg: EmailMessage) -> None:
        self.sent.append(msg)

    def quit(self) -> None:
        self.closed = True


def log_urgent_notices() -> None:
    ft.log_portal_notice(GSTIN, "ASMT-10", "LATE1", iso(-30), due_date_str=iso(-2), demand_rs=1500)
    ft.log_portal_notice(GSTIN, "ASMT-10", "SOON1", iso(-30), due_date_str=iso(1))
    ft.log_portal_notice(GSTIN, "ASMT-10", "FAR1", iso(-30), due_date_str=iso(40))


def test_the_alert_plan_lists_urgent_open_notices_without_sending(tracker: Workspace) -> None:
    log_urgent_notices()
    ft.log_portal_notice(GSTIN, "ASMT-10", "DONE1", iso(-30), due_date_str=iso(-5))
    ft.log_notice_reply("DONE1", "AA9", iso(-1))

    plan = ft.plan_notice_alerts(ft.sync_and_evaluate_notices([client()]))

    assert [(a.ref_id, a.tier, a.days_left) for a in plan] == [("LATE1", "OVERDUE", -2), ("SOON1", "CRITICAL_48H", 1)]
    assert (plan[0].client_code, plan[0].form_type, plan[0].demand) == ("C999", "ASMT-10", 1500.0)
    assert not (tracker.reports / "annual" / FY / "sent_notice_sla_alerts_log.csv").exists()


def test_alerts_are_emailed_once_per_level_and_reported(tracker: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GMAIL_SENDER", "firm@example.com")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "pw")
    monkeypatch.setenv("PARTNER_ALERT_EMAILS", "p1@example.com, p2@example.com")
    server = FakeSmtp()
    monkeypatch.setattr(ft, "open_smtp", lambda _sender, _password: server)
    log_urgent_notices()
    notices = ft.sync_and_evaluate_notices([client()])

    assert ft.send_partner_notice_sla_alerts(notices) == 2

    (message,) = server.sent
    assert message["To"] == "p1@example.com, p2@example.com"
    assert "LATE1" in message.get_content() and "FAR1" not in message.get_content()
    assert "Notices > Record Reply" in message.get_content()
    assert server.closed
    assert ft.send_partner_notice_sla_alerts(notices) == 0  # already emailed at those levels
    assert len(server.sent) == 1


def test_alerts_need_gmail_settings_and_someone_to_tell(tracker: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("GMAIL_SENDER", "GMAIL_APP_PASSWORD", "PARTNER_ALERT_EMAILS"):
        monkeypatch.delenv(name, raising=False)
    log_urgent_notices()

    with pytest.raises(RuntimeError, match="GMAIL_SENDER"):
        ft.send_partner_notice_sla_alerts(ft.sync_and_evaluate_notices([client()]))
    assert ft.alert_recipients() == []


# ---------- the typed view the desktop app shows ----------
def test_load_tracker_returns_the_periods_returns_notices_and_clients(tracker: Workspace) -> None:
    ft.log_portal_notice(GSTIN, "DRC-01", "ZD-1", iso(-3), demand_rs=2500.5)

    snapshot = ft.load_tracker("11-2026")

    assert (snapshot.period, snapshot.fy) == ("11-2026", "2026-27")
    assert [(f.return_type, f.due_date, f.status, f.arn) for f in snapshot.filings] == [
        ("GSTR1", "2026-12-11", "OVERDUE", ""), ("GSTR3B", "2026-12-20", "PENDING", "")]  # today is the 17th
    (notice,) = snapshot.notices
    assert (notice.ref_id, notice.form_type, notice.demand, notice.is_open) == ("ZD-1", "DRC-01", 2500.5, True)
    assert [(c.code, c.gstin) for c in snapshot.clients] == [("C999", GSTIN)]
    assert snapshot.registers_folder == tracker.reports / "annual" / FY


def test_a_recorded_filing_shows_in_the_next_view(tracker: Workspace) -> None:
    ft.load_tracker("11-2026")
    ft.log_arn_entry(GSTIN, "11-2026", "GSTR1", "AA1126000001", "2026-12-10")

    gstr1 = ft.load_tracker("11-2026").filings[0]

    assert (gstr1.status, gstr1.arn, gstr1.filed_date, gstr1.late_fee) == ("FILED_ON_TIME", "AA1126000001", "2026-12-10", 0.0)


def test_load_tracker_needs_the_client_master(tracker: Workspace) -> None:
    tracker.data.joinpath("client_master.csv").unlink()
    with pytest.raises(FileNotFoundError):
        ft.load_tracker("11-2026")


def test_an_arn_is_upper_case_letters_and_digits() -> None:
    assert ft.clean_arn(" aa1126000001 ") == "AA1126000001"
    for bad in ("", "  ", "AA-1126", "AA 1126"):
        with pytest.raises(ValueError, match="Enter the ARN"):
            ft.clean_arn(bad)
