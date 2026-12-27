"""Exception lifecycle helpers shared by all pipeline stages.

Rule: a stage that finds a problem leaves a details file in the period's 03_Exceptions folder
(or a flag in a consolidated root report); when the same stage later succeeds, that file/flag
is removed so nothing stale blocks or misleads downstream steps.
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import TYPE_CHECKING, Any

import pandas as pd

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

INTAKE_EXCEPTIONS = "intake_exceptions.csv"
INTAKE_FAILURES = "intake_failures.csv"


# ---------- stage-level issue files (one JSON per stage, per client period) ----------
def record_stage_issue(exc_dir: Path, issue_name: str, status: str, details: dict[str, Any] | None = None) -> Path:
    exc_dir.mkdir(parents=True, exist_ok=True)
    path = exc_dir / f"{issue_name}.json"
    payload = {
        "stage": issue_name,
        "status": status,
        "detected_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "details": details or {},
    }
    path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    return path


def clear_stage_issue(exc_dir: Path, issue_name: str) -> bool:
    path = exc_dir / f"{issue_name}.json"
    if path.exists():
        path.unlink()
        return True
    return False


# ---------- consolidated root reports ----------
def clear_report_csv(path: Path) -> bool:
    """Reset a report to header-only so consumers read 'no items' instead of failing on a missing file."""
    if not path.exists():
        return False
    pd.read_csv(path, nrows=0).to_csv(path, index=False)
    return True


# ---------- intake (stage 1) ----------
def _drop_rows(csv_path: Path, mask_fn: Callable[[pd.DataFrame], pd.Series[bool]]) -> bool:
    """Remove rows matching mask_fn(df); delete the file if nothing is left. Returns True if changed."""
    if not csv_path.exists():
        return False
    df = pd.read_csv(csv_path, dtype=str)
    keep = df[~mask_fn(df)]
    if len(keep) == len(df):
        return False
    if keep.empty:
        csv_path.unlink()
    else:
        keep.to_csv(csv_path, index=False)
    return True


def resolve_intake_exceptions(exceptions_dir: Path, source_file: str, clean_hashes: set[str]) -> bool:
    """Drop stale intake exception rows: ones from a previous run of this file, or now-clean records."""
    def stale(df: pd.DataFrame) -> pd.Series[bool]:
        return (df["source_file"] == source_file) | df["record_hash"].isin(clean_hashes)

    return _drop_rows(exceptions_dir / INTAKE_EXCEPTIONS, stale)


def drop_intake_exception(exceptions_dir: Path, record_hash: str) -> bool:
    """Remove one held bill. The file goes when it was the last one, so it stops blocking the period."""
    return _drop_rows(exceptions_dir / INTAKE_EXCEPTIONS, lambda df: df["record_hash"] == record_hash)


def record_intake_failure(exceptions_dir: Path, source_file: str, error: str) -> None:
    exceptions_dir.mkdir(parents=True, exist_ok=True)
    path = exceptions_dir / INTAKE_FAILURES
    new_row = pd.DataFrame([{
        "failed_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source_file": source_file,
        "error": error,
    }])
    if path.exists():
        existing = pd.read_csv(path, dtype=str)
        new_row = pd.concat([existing[existing["source_file"] != source_file], new_row], ignore_index=True)
    new_row.to_csv(path, index=False)


def clear_intake_failure(exceptions_dir: Path, source_file: str) -> None:
    _drop_rows(exceptions_dir / INTAKE_FAILURES, lambda df: df["source_file"] == source_file)
    failed_copy = exceptions_dir / f"FAILED_{source_file}"
    if failed_copy.exists():
        failed_copy.unlink()
