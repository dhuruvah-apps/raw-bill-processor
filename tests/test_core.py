"""Tests for gst_auto.core: workspace location, data/report paths and run logging."""
import atexit
import importlib
import os
import re
import sys
import time
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Protocol

import pytest

from gst_auto.core import app_settings, data_paths, log_config, report_paths, workspace


class ReloadWorkspace(Protocol):
    def __call__(self, home: str | Path | None = None, cwd: Path | None = None) -> ModuleType: ...


@pytest.fixture
def reload_workspace(monkeypatch: pytest.MonkeyPatch) -> Iterator[ReloadWorkspace]:
    """Reload gst_auto.core.workspace under a given env/cwd, then restore the real module state."""
    def _reload(home: str | Path | None = None, cwd: Path | None = None) -> ModuleType:
        if home is None:
            monkeypatch.delenv("GST_AUTO_HOME", raising=False)
        else:
            monkeypatch.setenv("GST_AUTO_HOME", str(home))
        if cwd is not None:
            monkeypatch.chdir(cwd)
        return importlib.reload(workspace)

    yield _reload
    monkeypatch.undo()
    importlib.reload(workspace)


# ---------- workspace ----------
def test_workspace_uses_gst_auto_home_env(tmp_path: Path, reload_workspace: ReloadWorkspace) -> None:
    ws = reload_workspace(home=tmp_path)
    root = tmp_path.resolve()
    assert ws.WORKSPACE == root
    assert ws.CLIENTS_DIR == root / "GST_Clients"
    assert ws.DATA_DIR == root / "data"
    assert ws.REPORTS_ROOT == root / "reports"
    assert ws.LOG_ROOT == root / "logs"
    assert ws.DOCS_DIR == root / "docs"
    assert ws.ENV_FILE == root / ".env"


def test_workspace_defaults_to_cwd_without_env(tmp_path: Path, reload_workspace: ReloadWorkspace) -> None:
    ws = reload_workspace(home=None, cwd=tmp_path)
    assert ws.WORKSPACE == tmp_path.resolve()
    assert ws.DATA_DIR == tmp_path.resolve() / "data"


def test_workspace_empty_env_falls_back_to_cwd(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reload_workspace: ReloadWorkspace) -> None:
    ws = reload_workspace(home="", cwd=tmp_path)
    assert ws.WORKSPACE == tmp_path.resolve()


# ---------- data_paths ----------
def test_data_file_creates_data_dir_and_returns_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "nested" / "data"
    monkeypatch.setattr(data_paths, "DATA_DIR", data_dir)

    path = data_paths.data_file("client_master.csv")

    assert path == data_dir / "client_master.csv"
    assert data_dir.is_dir()
    assert not path.exists()


# ---------- report_paths ----------
def test_period_report_nests_period_category_and_creates_parents(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(report_paths, "REPORTS_ROOT", tmp_path / "reports")

    path = report_paths.period_report("11-2026", report_paths.HYGIENE, "x.csv")

    assert path == tmp_path / "reports" / "11-2026" / "03_Hygiene" / "x.csv"
    assert path.parent.is_dir()
    assert not path.exists()


def test_annual_report_nests_financial_year(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(report_paths, "REPORTS_ROOT", tmp_path / "reports")

    path = report_paths.annual_report("2026-27", "filing_register.csv")

    assert path == tmp_path / "reports" / "annual" / "2026-27" / "filing_register.csv"
    assert path.parent.is_dir()


def test_system_report_lives_under_system(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(report_paths, "REPORTS_ROOT", tmp_path / "reports")

    path = report_paths.system_report("run.log")

    assert path == tmp_path / "reports" / "system" / "run.log"
    assert path.parent.is_dir()


def test_report_category_constants() -> None:
    assert report_paths.INTAKE == "01_Intake"
    assert report_paths.GSTR3B == "09_GSTR3B"


# ---------- log_config ----------
@pytest.fixture
def log_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "logs"
    monkeypatch.setattr(log_config, "LOG_ROOT", root)
    return root


def test_daily_log_file_writes_timestamped_lines(log_root: Path) -> None:
    log = log_config._DailyLogFile("demo")
    try:
        log.write("hello\nworld\n")
    finally:
        log.close()

    log_file = log_root / "demo" / f"demo_{datetime.now():%Y-%m-%d}.log"
    lines = log_file.read_text(encoding="utf-8").splitlines()
    stamp = r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} \| INFO \| console \| "
    assert len(lines) == 2
    assert re.fullmatch(stamp + "hello", lines[0])
    assert re.fullmatch(stamp + "world", lines[1])


def test_daily_log_file_stamps_only_at_line_start(log_root: Path) -> None:
    log = log_config._DailyLogFile("demo")
    try:
        log.write("part one, ")
        log.write("part two\n\n")
        log.write("next\n")
    finally:
        log.close()

    text = next((log_root / "demo").glob("demo_*.log")).read_text(encoding="utf-8")
    lines = text.splitlines()
    assert lines[0].endswith("| part one, part two")
    assert lines[0].count("|") == 3  # time | level | source | text
    assert lines[1] == ""  # blank lines are not stamped
    assert lines[2].endswith("| next")


def test_daily_log_file_ignores_empty_text_and_appends_across_instances(log_root: Path) -> None:
    first = log_config._DailyLogFile("demo")
    first.write("")
    assert list((log_root / "demo").glob("*.log")) == []
    first.write("one\n")
    first.close()

    second = log_config._DailyLogFile("demo")
    second.write("two\n")
    second.close()

    text = next((log_root / "demo").glob("demo_*.log")).read_text(encoding="utf-8")
    assert text.count("\n") == 2
    assert "one" in text and "two" in text


def test_daily_log_file_rolls_over_to_new_dated_file(log_root: Path) -> None:
    log = log_config._DailyLogFile("demo")
    try:
        log._ensure_open(datetime(2026, 1, 1, 23, 59))
        log._ensure_open(datetime(2026, 1, 2, 0, 1))
    finally:
        log.close()

    names = sorted(p.name for p in (log_root / "demo").glob("*.log"))
    assert names == ["demo_2026-01-01.log", "demo_2026-01-02.log"]


def _age_file(path: Path, days: int) -> None:
    ts = time.time() - days * 86400
    os.utime(path, (ts, ts))


def test_old_log_files_are_pruned_on_start(log_root: Path) -> None:
    folder = log_root / "demo"
    folder.mkdir(parents=True)
    old = folder / "demo_2020-01-01.log"
    recent = folder / "demo_2026-01-01.log"
    other_script = folder / "other_2020-01-01.log"
    for f in (old, recent, other_script):
        f.write_text("x", encoding="utf-8")
    keep_days = app_settings.integer("log_retention_days")
    _age_file(old, keep_days + 5)
    _age_file(recent, keep_days - 5)
    _age_file(other_script, keep_days + 5)

    log_config._DailyLogFile("demo").close()

    assert not old.exists()
    assert recent.exists()
    assert other_script.exists()  # only this script's pattern is pruned


def test_how_long_log_files_are_kept_is_a_setting(log_root: Path) -> None:
    folder = log_root / "demo"
    folder.mkdir(parents=True)
    week_old = folder / "demo_2026-01-01.log"
    week_old.write_text("x", encoding="utf-8")
    _age_file(week_old, 7)
    app_settings.save({"log_retention_days": 3})

    log_config._DailyLogFile("demo").close()

    assert not week_old.exists()


def test_setup_logging_mirrors_console_output_to_log(log_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import io

    out, err = io.StringIO(), io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    monkeypatch.setattr(log_config, "_active_dir", None)
    exit_hooks: list[Callable[[], object]] = []
    monkeypatch.setattr(atexit, "register", exit_hooks.append)

    directory = log_config.setup_logging("demo")
    assert isinstance(sys.stdout, log_config._Tee)
    log_file = sys.stdout._log_file
    try:
        print("visible on console")
        print("an error line", file=sys.stderr)
        assert log_config.setup_logging("other") == directory  # idempotent
    finally:
        exit_hooks[0]()  # writes END marker and closes the file

    assert directory == log_root / "demo"
    assert "visible on console" in out.getvalue()
    assert "an error line" in err.getvalue()
    text = next(directory.glob("demo_*.log")).read_text(encoding="utf-8")
    assert "===== START demo" in text
    assert "visible on console" in text
    assert "an error line" in text
    assert "===== END demo =====" in text
    assert log_file._fh is None
