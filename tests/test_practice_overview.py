import csv
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
from openpyxl import load_workbook

from gst_auto.pipeline import practice_overview as po
from tests.sample_clients import Workspace

PERIOD = "11-2026"
FY = po.FINANCIAL_YEAR
CLIENT_A: dict[str, str] = {
    "client_code": "C001", "legal_name": "Alpha Engineering Private Limited", "gstin": "33AABCA1111A1Z1",
    "filing_frequency": "Monthly", "client_email": "a@example.com", "client_whatsapp": "",
}
CLIENT_B: dict[str, str] = {
    "client_code": "C002", "legal_name": "Beta Traders", "gstin": "29AABCB2222B1Z2",
    "filing_frequency": "QRMP", "client_email": "b@example.com", "client_whatsapp": "",
}


def write_csv(path: Path, rows: Sequence[Mapping[str, object]], fieldnames: Sequence[str] | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = fieldnames or list(rows[0].keys())
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
    return path


def read_sheet(path: Path, sheet: str) -> list[dict[str, Any]]:
    ws = load_workbook(path)[sheet]
    header, *rows = [list(row) for row in ws.iter_rows(values_only=True)]
    return [dict(zip(map(str, header), row, strict=True)) for row in rows]


def dashboard_path(ws: Workspace) -> Path:
    return ws.reports / PERIOD / "10_Dashboard" / f"practice_health_dashboard_{PERIOD}.xlsx"


def stage_csv(ws: Workspace, folder: str, name: str, rows: Sequence[Mapping[str, object]]) -> Path:
    return write_csv(ws.reports / PERIOD / folder / f"{name}_{PERIOD}.csv", rows)


def register(ws: Workspace, *entries: tuple[str, str, str]) -> Path:
    rows = [
        {"gstin": gstin, "period": PERIOD, "return_type": rtype, "arn": arn}
        for gstin, rtype, arn in entries
    ]
    return write_csv(ws.reports / "annual" / FY / f"filing_register_{FY}.csv", rows)


@pytest.fixture
def overview(workspace: Workspace) -> Workspace:
    workspace.bind(po)
    return workspace


# ---------- helpers ----------

def test_count_csv_rows_handles_missing_empty_and_unreadable_files(tmp_path: Path) -> None:
    rows = write_csv(tmp_path / "rows.csv", [{"a": 1}, {"a": 2}, {"a": 3}])
    header_only = write_csv(tmp_path / "header.csv", [], fieldnames=["a"])
    blank = tmp_path / "blank.csv"
    blank.write_text("", encoding="utf-8")

    assert po.count_csv_rows(rows) == 3
    assert po.count_csv_rows(header_only) == 0
    assert po.count_csv_rows(blank) == 0
    assert po.count_csv_rows(tmp_path / "missing.csv") == 0


def test_count_files_ignores_directories_and_dotfiles(tmp_path: Path) -> None:
    (tmp_path / "a.pdf").write_text("x")
    (tmp_path / "b.csv").write_text("x")
    (tmp_path / ".hidden").write_text("x")
    (tmp_path / "sub").mkdir()

    assert po.count_files(tmp_path) == 2
    assert po.count_files(tmp_path / "missing") == 0


def test_load_lookup_csv_keys_rows_by_uppercase_gstin(tmp_path: Path) -> None:
    path = write_csv(tmp_path / "s.csv", [{"gstin": " 33aabca1111a1z1 ", "status": "OK"}])

    lookup = po.load_lookup_csv(path)

    assert list(lookup) == ["33AABCA1111A1Z1"]
    assert lookup["33AABCA1111A1Z1"]["status"] == "OK"
    assert po.load_lookup_csv(tmp_path / "missing.csv") == {}


# ---------- build_practice_overview ----------

def test_overview_requires_client_master(overview: Workspace) -> None:
    with pytest.raises(FileNotFoundError):
        po.build_practice_overview(PERIOD)


def test_overview_workbook_reflects_stage_summaries(overview: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    overview.write_master(CLIENT_A)
    gstin = CLIENT_A["gstin"]
    period_dir = overview.period_dir(CLIENT_A, PERIOD)
    (period_dir / "02_Processed" / "raw_archive").mkdir(parents=True)
    (period_dir / "02_Processed" / "raw_archive" / "sales.csv").write_text("x")
    write_csv(period_dir / "02_Processed" / "sales_hygiene_passed.csv", [{"a": 1}, {"a": 2}])
    write_csv(period_dir / "02_Processed" / "purchase_hygiene_passed.csv", [{"a": 1}])
    stage_csv(overview, "04_GSTR1", "gstr1_consolidated_summary",
              [{"gstin": gstin, "total_tax_liability": "28800.5", "status": "FROZEN"}])
    stage_csv(overview, "06_GSTR2B", "gstr2b_consolidated_summary",
              [{"gstin": gstin, "eligible_3b_itc": "12600", "held_itc_at_risk": "2700", "status": "RECONCILED"}])
    stage_csv(overview, "09_GSTR3B", "gstr3b_challan_summary",
              [{"gstin": gstin, "net_cash_challan_payable": "16200", "status": "CHALLAN_DUE"}])
    register(overview, (gstin, "GSTR1", "AA33112233445566"))

    po.build_practice_overview(PERIOD)

    out = capsys.readouterr().out
    assert "PRACTICE-WIDE GST HEALTH DASHBOARD | Period: 11-2026" in out
    assert "Clients Fully Completed : 0 / 1  (GSTR-1 Filed: 1 | GSTR-3B Filed: 0)" in out
    assert dashboard_path(overview).exists()
    wb = load_workbook(dashboard_path(overview))
    assert wb.sheetnames == ["All_20_Clients_Health", "Immediate_Action_Queue"]

    (row,) = read_sheet(dashboard_path(overview), "All_20_Clients_Health")
    assert row == {
        "Code": "C001", "Client": "Alpha Engineering ", "GSTIN": gstin, "Freq": "Monthly",
        "Step1_3_Intake": "CLEAN(2S/1P)", "Step4_GSTR1": "FILED(AA331122..)", "Outward_Tax": 28800.5,
        "Step6_2B": "RECONCILED", "Elig_ITC": 12600, "Held_ITC": 2700,
        "Step9_3B": "CHALLAN_DUE", "Cash_Due": 16200, "Notices": "-",
        "Next_Action": "AWAIT_APPROVAL(Rs.16,200)",
    }
    (queue_row,) = read_sheet(dashboard_path(overview), "Immediate_Action_Queue")
    assert queue_row["Code"] == "C001"
    assert queue_row["Priority_Action"] == "AWAIT_APPROVAL(Rs.16,200)"


def test_overview_counts_failed_files_and_exception_csvs(overview: Workspace) -> None:
    overview.write_master(CLIENT_A, CLIENT_B)
    exc = overview.period_dir(CLIENT_A, PERIOD) / "03_Exceptions"
    exc.mkdir()
    write_csv(exc / "intake_exceptions.csv", [{"e": 1}, {"e": 2}])
    write_csv(exc / "hygiene_exceptions.csv", [{"e": 1}])
    (exc / "FAILED_bad_scan.pdf").write_text("x")
    (exc / "notes.txt").write_text("not counted")
    overview.period_dir(CLIENT_B, PERIOD)  # empty period folder

    po.build_practice_overview(PERIOD)

    rows = {r["Code"]: r for r in read_sheet(dashboard_path(overview), "All_20_Clients_Health")}
    assert rows["C001"]["Step1_3_Intake"] == "EXC(4)"
    assert rows["C001"]["Next_Action"] == "FIX_4_EXCEPTIONS"
    assert rows["C002"]["Step1_3_Intake"] == "PENDING_UPLOAD"
    assert rows["C002"]["Next_Action"] == "CHASE_CLIENT_DATA"
    assert rows["C002"]["Step4_GSTR1"] == "NOT_BUILT"
    assert rows["C002"]["Step6_2B"] == "NOT_RECONCILED"
    assert rows["C002"]["Step9_3B"] == "NOT_COMPUTED"


def test_overview_queued_uploads_and_open_notice_take_priority(overview: Workspace) -> None:
    overview.write_master(CLIENT_A, CLIENT_B)
    raw = overview.period_dir(CLIENT_A, PERIOD) / "01_Raw_Uploads"
    raw.mkdir()
    (raw / "sales.xlsx").write_text("x")
    (raw / "purchases.xlsx").write_text("x")
    notices = [
        {"gstin": CLIENT_B["gstin"], "form_type": "REG-17", "reply_arn": "", "sla_status": "OVERDUE(3d)"},
        {"gstin": CLIENT_A["gstin"], "form_type": "DRC-01", "reply_arn": "ARN1", "sla_status": "REPLIED_CLOSED"},
    ]
    write_csv(overview.reports / "annual" / FY / f"gst_notices_register_{FY}.csv", notices)

    po.build_practice_overview(PERIOD)

    rows = {r["Code"]: r for r in read_sheet(dashboard_path(overview), "All_20_Clients_Health")}
    assert rows["C001"]["Step1_3_Intake"] == "QUEUED(2)"
    assert rows["C001"]["Notices"] == "-"  # replied notice is not open
    assert rows["C001"]["Next_Action"] == "RUN_STEP4_GSTR1"
    assert rows["C002"]["Notices"] == "REG-17:OVERDUE(3d)"
    assert rows["C002"]["Next_Action"] == "REPLY_NOTICE(REG-17:OVERDUE(3d))"


def test_overview_completed_client_has_no_action_queue_sheet(
    overview: Workspace, capsys: pytest.CaptureFixture[str]
) -> None:
    overview.write_master(CLIENT_A)
    gstin = CLIENT_A["gstin"]
    period_dir = overview.period_dir(CLIENT_A, PERIOD)
    (period_dir / "02_Processed" / "raw_archive").mkdir(parents=True)
    (period_dir / "02_Processed" / "raw_archive" / "sales.csv").write_text("x")
    stage_csv(overview, "06_GSTR2B", "gstr2b_consolidated_summary",
              [{"gstin": gstin, "eligible_3b_itc": "0", "held_itc_at_risk": "0", "status": "RECONCILED"}])
    register(overview, (gstin, "GSTR1", "ARN-ONE"), (gstin, "GSTR3B", "ARN-TWO"))

    po.build_practice_overview(PERIOD)

    assert "Clients Fully Completed : 1 / 1  (GSTR-1 Filed: 1 | GSTR-3B Filed: 1)" in capsys.readouterr().out
    assert load_workbook(dashboard_path(overview)).sheetnames == ["All_20_Clients_Health"]
    (row,) = read_sheet(dashboard_path(overview), "All_20_Clients_Health")
    assert row["Next_Action"] == "COMPLETED"


def test_overview_client_approved_draft_moves_to_portal_filing(overview: Workspace) -> None:
    overview.write_master(CLIENT_A)
    gstin = CLIENT_A["gstin"]
    period_dir = overview.period_dir(CLIENT_A, PERIOD)
    (period_dir / "02_Processed" / "raw_archive").mkdir(parents=True)
    (period_dir / "02_Processed" / "raw_archive" / "sales.csv").write_text("x")
    draft = period_dir / "07_GSTR3B_Draft"
    draft.mkdir()
    (draft / f"GSTR3B_Draft_{gstin}_112026.json").write_text(
        json.dumps({"client_approval": {"status": "CLIENT_APPROVED"}}), encoding="utf-8"
    )
    stage_csv(overview, "06_GSTR2B", "gstr2b_consolidated_summary",
              [{"gstin": gstin, "eligible_3b_itc": "1", "held_itc_at_risk": "0", "status": "RECONCILED"}])
    register(overview, (gstin, "GSTR1", "ARN-ONE"))

    po.build_practice_overview(PERIOD)

    (row,) = read_sheet(dashboard_path(overview), "All_20_Clients_Health")
    assert row["Step9_3B"] == "CLIENT_APPROVED"
    assert row["Next_Action"] == "FILE_GSTR3B_PORTAL"
