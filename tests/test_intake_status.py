"""Tests for gst_auto.pipeline.intake_status: per-client intake dashboard and pending-reminder report."""
from pathlib import Path
from types import ModuleType

import pandas as pd
import pytest

from gst_auto.pipeline import intake_status
from tests.sample_clients import Workspace

PERIOD = "11-2026"
CLIENT_COLUMNS = ["client_code", "legal_name", "gstin", "filing_frequency", "client_email", "client_whatsapp"]


def make_client(code: str, gstin: str, name: str | None = None, **extra: str) -> dict[str, str]:
    return {"client_code": code, "legal_name": name or f"{code} Traders", "gstin": gstin,
            "filing_frequency": "Monthly", "client_email": f"{code.lower()}@example.com",
            "client_whatsapp": "919800000000", **extra}


CLIENTS = {
    "pending": make_client("C001", "33AABCT1234D1Z1"),
    "queued": make_client("C002", "27AAPFU0939F1ZV"),
    "review": make_client("C003", "29AAACB1234C1Z5"),
    "ready": make_client("C004", "07AAACB1234C1Z5"),
    "failed": make_client("C005", "24AAACB1234C1Z5"),
    "missing": make_client("C006", "19AAACB1234C1Z5"),
}


@pytest.fixture
def ist(workspace: Workspace) -> ModuleType:
    return workspace.bind(intake_status)


def folders(workspace: Workspace, client: dict[str, str]) -> list[Path]:
    period = workspace.period_dir(client, period=PERIOD)
    paths = [period / "01_Raw_Uploads", period / "02_Processed" / "raw_archive", period / "03_Exceptions"]
    for p in paths:
        p.mkdir(parents=True, exist_ok=True)
    return paths


def pending_csv(workspace: Workspace) -> Path:
    return workspace.reports / PERIOD / "01_Intake" / f"pending_reminders_{PERIOD}.csv"


def table_rows(output: str) -> dict[str, list[str]]:
    """Parse the dashboard table printed by scan_intake_status into {code: [tokens...]}."""
    lines = output.splitlines()
    start = next(i for i, line in enumerate(lines) if line.split()[:1] == ["Code"])
    result: dict[str, list[str]] = {}
    for line in lines[start + 1:]:
        if not line.strip():
            break
        parts = line.split()
        result[parts[0]] = parts
    return result


def status_by_code(output: str) -> dict[str, str]:
    return {code: parts[-1] for code, parts in table_rows(output).items()}


def test_statuses_for_each_upload_state(
        ist: ModuleType, workspace: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    workspace.write_master(*CLIENTS.values())
    folders(workspace, CLIENTS["pending"])

    raw, archive, _ = folders(workspace, CLIENTS["queued"])
    (raw / "sales.csv").write_text("x", encoding="utf-8")

    raw, archive, exc = folders(workspace, CLIENTS["review"])
    (archive / "sales.csv").write_text("x", encoding="utf-8")
    (exc / "intake_exceptions.csv").write_text("record_hash,source_file\nh1,sales.csv\n", encoding="utf-8")

    raw, archive, exc = folders(workspace, CLIENTS["ready"])
    (archive / "sales.csv").write_text("x", encoding="utf-8")
    (archive.parent / "canonical_ready.csv").write_text("record_hash\nh1\nh2\n", encoding="utf-8")

    raw, archive, exc = folders(workspace, CLIENTS["failed"])
    (exc / "FAILED_bad.xlsx").write_text("x", encoding="utf-8")

    intake_status.scan_intake_status(PERIOD)

    out = capsys.readouterr().out
    assert status_by_code(out) == {
        "C001": "PENDING_UPLOAD", "C002": "IN_QUEUE", "C003": "NEEDS_REVIEW",
        "C004": "READY_FOR_STEP3", "C005": "NEEDS_REVIEW", "C006": "FOLDER_MISSING",
    }
    assert f"GST INTAKE DASHBOARD | Period: {PERIOD}" in out
    assert "PENDING_UPLOAD: 1 client(s)" in out
    assert "NEEDS_REVIEW: 2 client(s)" in out
    assert "[Action Needed] 1 client(s) have 0 uploads." in out


def test_dashboard_counts_files_clean_rows_and_exceptions(
        ist: ModuleType, workspace: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    client = CLIENTS["review"]
    workspace.write_master(client)
    _raw, archive, exc = folders(workspace, client)
    (archive / "a.csv").write_text("x", encoding="utf-8")
    (archive / ".hidden").write_text("x", encoding="utf-8")
    (exc / "intake_exceptions.csv").write_text("record_hash\nh1\nh2\n", encoding="utf-8")
    (exc / "FAILED_b.xlsx").write_text("x", encoding="utf-8")
    (archive.parent / "canonical_ready.csv").write_text("record_hash\nh3\n", encoding="utf-8")

    intake_status.scan_intake_status(PERIOD)

    parts = table_rows(capsys.readouterr().out)["C003"]
    # Files = archived + failed (hidden files ignored); Exceptions = exception rows + failed files
    files, clean, exceptions = (int(x) for x in parts[-4:-1])
    assert (files, clean, exceptions) == (2, 1, 3)


def test_pending_reminders_csv_written_for_clients_without_uploads(ist: ModuleType, workspace: Workspace) -> None:
    workspace.write_master(CLIENTS["pending"], CLIENTS["ready"])
    folders(workspace, CLIENTS["pending"])
    _, archive, _ = folders(workspace, CLIENTS["ready"])
    (archive / "sales.csv").write_text("x", encoding="utf-8")

    intake_status.scan_intake_status(PERIOD)

    report = pd.read_csv(pending_csv(workspace), dtype=str)
    assert report.columns.tolist() == [
        "client_code", "legal_name", "gstin", "period", "client_email", "client_whatsapp", "reminder_text"]
    assert report["client_code"].tolist() == ["C001"]
    assert report["period"].tolist() == [PERIOD]
    assert report["client_email"].tolist() == ["c001@example.com"]
    assert report["reminder_text"].iloc[0] == intake_status.build_reminder_message(
        "C001 Traders", "33AABCT1234D1Z1", PERIOD)


def test_pending_reminders_reset_to_header_only_when_nobody_pending(
        ist: ModuleType, workspace: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    workspace.write_master(CLIENTS["pending"])
    _raw, archive, _ = folders(workspace, CLIENTS["pending"])
    intake_status.scan_intake_status(PERIOD)
    assert len(pd.read_csv(pending_csv(workspace))) == 1

    (archive / "sales.csv").write_text("x", encoding="utf-8")
    capsys.readouterr()
    intake_status.scan_intake_status(PERIOD)

    report = pd.read_csv(pending_csv(workspace))
    assert report.empty
    assert report.columns.tolist()[:2] == ["client_code", "legal_name"]
    assert "[All Clear]" in capsys.readouterr().out


def test_no_reminder_file_created_when_nobody_ever_pending(ist: ModuleType, workspace: Workspace) -> None:
    workspace.write_master(CLIENTS["ready"])
    _, archive, _ = folders(workspace, CLIENTS["ready"])
    (archive / "sales.csv").write_text("x", encoding="utf-8")

    intake_status.scan_intake_status(PERIOD)

    assert not pending_csv(workspace).exists()


def test_empty_master_reports_no_clients(
        ist: ModuleType, workspace: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    workspace.write_master()
    (workspace.data / "client_master.csv").write_text(",".join(CLIENT_COLUMNS) + "\n", encoding="utf-8")

    intake_status.scan_intake_status(PERIOD)

    assert "No clients found in client_master.csv." in capsys.readouterr().out
    assert not pending_csv(workspace).exists()


def test_missing_master_raises(workspace: Workspace) -> None:
    workspace.bind(intake_status)
    with pytest.raises(FileNotFoundError, match=r"client_master\.csv"):
        intake_status.scan_intake_status(PERIOD)


def test_the_report_gives_each_client_and_the_ones_to_chase(ist: ModuleType, workspace: Workspace) -> None:
    workspace.write_master(CLIENTS["pending"], CLIENTS["ready"])
    folders(workspace, CLIENTS["pending"])
    _, archive, _ = folders(workspace, CLIENTS["ready"])
    (archive / "sales.csv").write_text("x", encoding="utf-8")
    (archive.parent / "canonical_ready.csv").write_text("record_hash\nh1\nh2\n", encoding="utf-8")

    report = intake_status.scan_intake_status(PERIOD)

    assert [(c.code, c.status, c.files, c.clean) for c in report.clients] == [
        ("C001", intake_status.PENDING_UPLOAD, 0, 0), ("C004", intake_status.READY, 1, 2)]
    assert [c.email for c in intake_status.pending_uploads(report)] == ["c001@example.com"]
    assert report.reminders_file == pending_csv(workspace)


def test_the_report_has_no_reminder_list_when_everyone_uploaded(ist: ModuleType, workspace: Workspace) -> None:
    workspace.write_master(CLIENTS["ready"])
    _, archive, _ = folders(workspace, CLIENTS["ready"])
    (archive / "sales.csv").write_text("x", encoding="utf-8")

    report = intake_status.scan_intake_status(PERIOD)

    assert intake_status.pending_uploads(report) == []
    assert report.reminders_file is None


def test_a_period_in_the_next_financial_year_looks_in_its_own_folders(ist: ModuleType, workspace: Workspace) -> None:
    client = CLIENTS["ready"]
    workspace.write_master(client)
    folder = workspace.period_dir(client, period="04-2027", fy="2027-28") / "02_Processed" / "raw_archive"
    folder.mkdir(parents=True)
    (folder / "sales.csv").write_text("x", encoding="utf-8")

    report = intake_status.scan_intake_status("04-2027")

    assert [(c.status, c.files) for c in report.clients] == [(intake_status.READY, 1)]


def test_count_helpers(tmp_path: Path) -> None:
    (tmp_path / "a.csv").write_text("h\n1\n2\n", encoding="utf-8")
    (tmp_path / ".hidden").write_text("x", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "broken.csv").write_bytes(b"")

    assert intake_status.count_csv_rows(tmp_path / "a.csv") == 2
    assert intake_status.count_csv_rows(tmp_path / "broken.csv") == 0
    assert intake_status.count_csv_rows(tmp_path / "missing.csv") == 0
    assert intake_status.count_files(tmp_path) == 2  # a.csv + broken.csv; hidden file and folder skipped
    assert intake_status.count_files(tmp_path / "missing") == 0
