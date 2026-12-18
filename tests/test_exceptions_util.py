from pathlib import Path

import pandas as pd
import pytest

from gst_auto.core import exceptions_util as ex


@pytest.fixture
def exc_dir(tmp_path: Path) -> Path:
    return tmp_path


def test_rerun_of_file_replaces_its_exceptions_and_clears_resolved_records(exc_dir: Path) -> None:
    pd.DataFrame([
        {"record_hash": "h1", "source_file": "a.csv", "exception_reason": "x"},
        {"record_hash": "h2", "source_file": "b.csv", "exception_reason": "y"},
        {"record_hash": "h3", "source_file": "c.csv", "exception_reason": "z"},
    ]).to_csv(exc_dir / ex.INTAKE_EXCEPTIONS, index=False)

    assert ex.resolve_intake_exceptions(exc_dir, "a.csv", {"h3"})
    assert list(pd.read_csv(exc_dir / ex.INTAKE_EXCEPTIONS).record_hash) == ["h2"]

    assert ex.resolve_intake_exceptions(exc_dir, "b.csv", set())
    assert not (exc_dir / ex.INTAKE_EXCEPTIONS).exists()


def test_intake_failure_is_recorded_once_per_file_and_cleared_on_success(exc_dir: Path) -> None:
    ex.record_intake_failure(exc_dir, "f.pdf", "boom")
    ex.record_intake_failure(exc_dir, "f.pdf", "boom again")
    ex.record_intake_failure(exc_dir, "g.pdf", "bad")
    (exc_dir / "FAILED_f.pdf").write_text("x")
    assert len(pd.read_csv(exc_dir / ex.INTAKE_FAILURES)) == 2

    ex.clear_intake_failure(exc_dir, "f.pdf")
    assert not (exc_dir / "FAILED_f.pdf").exists()
    assert list(pd.read_csv(exc_dir / ex.INTAKE_FAILURES).source_file) == ["g.pdf"]

    ex.clear_intake_failure(exc_dir, "g.pdf")
    assert not (exc_dir / ex.INTAKE_FAILURES).exists()


def test_stage_issue_file_lifecycle(exc_dir: Path) -> None:
    path = ex.record_stage_issue(exc_dir, "gstr1_issue", "BLOCKED", {"a": 1})
    assert path.exists()
    assert ex.clear_stage_issue(exc_dir, "gstr1_issue")
    assert not path.exists()
    assert not ex.clear_stage_issue(exc_dir, "gstr1_issue")


def test_clear_report_csv_keeps_header_only(tmp_path: Path) -> None:
    report = tmp_path / "r.csv"
    pd.DataFrame([{"a": 1, "b": 2}]).to_csv(report, index=False)

    assert ex.clear_report_csv(report)
    cleared = pd.read_csv(report)
    assert cleared.empty and list(cleared.columns) == ["a", "b"]
