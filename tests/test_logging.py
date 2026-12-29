"""Logging: levels, masked secrets, unhandled errors and the audit trail."""
from __future__ import annotations

import atexit
import io
import logging
import sys
import threading
from typing import TYPE_CHECKING

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from gst_auto.core import app_settings, log_config, secrets
from gst_auto.ui import main_window
from gst_auto.ui.main_window import MainWindow
from gst_auto.ui.workers import Worker

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

API_KEY = "AIzaSyD-1234567890abcdefghijklmnopqrstuv"
APP_PASSWORD = "abcd efgh ijkl mnop"


@pytest.fixture
def secret_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", API_KEY)
    monkeypatch.setenv("GMAIL_APP_PASSWORD", APP_PASSWORD)


class Run:
    """Logging started the way a run does it, into a temporary folder: where the files are, and the console streams."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exit_hooks: list[Callable[[], object]]) -> None:
        monkeypatch.setattr(log_config, "LOG_ROOT", tmp_path / "logs")
        self.stdout, self.stderr = io.StringIO(), io.StringIO()
        monkeypatch.setattr(sys, "stdout", self.stdout)
        monkeypatch.setattr(sys, "stderr", self.stderr)
        monkeypatch.setattr(log_config, "_active_dir", None)
        monkeypatch.setattr(atexit, "register", exit_hooks.append)
        self.directory = log_config.setup_logging("demo")

    def text(self) -> str:
        return next(self.directory.glob("demo_*.log")).read_text(encoding="utf-8")


@pytest.fixture
def start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[], Run]]:
    """Starts logging inside the test (pytest swaps the console streams between fixture and test) and tears it down."""
    exit_hooks: list[Callable[[], object]] = []
    root = logging.getLogger()
    root_level = root.level

    def begin() -> Run:
        return Run(tmp_path, monkeypatch, exit_hooks)

    try:
        yield begin
    finally:
        for hook in exit_hooks:
            hook()
        logging.captureWarnings(False)
        root.setLevel(root_level)
        logging.getLogger(log_config.APP_LOGGER).setLevel(logging.NOTSET)


# ---------- secrets ----------
def test_secrets_are_masked_in_any_text(secret_env: None) -> None:
    cleaned = log_config.redact(
        f"key {API_KEY} and password {APP_PASSWORD} and {APP_PASSWORD.replace(' ', '')} "
        "and https://example.test/v1?key=AbC123xyz&alt=json and token=sekret99 but not an invoice INV-001"
    )

    assert API_KEY not in cleaned
    assert "abcd" not in cleaned and "mnop" not in cleaned
    assert "AbC123xyz" not in cleaned and "sekret99" not in cleaned
    assert "alt=json" in cleaned and "INV-001" in cleaned


def test_a_short_secret_is_not_masked_so_ordinary_text_survives(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PHASE_TOKEN", "abc")

    assert log_config.redact("abc def") == "abc def"


def test_secrets_never_reach_the_log_file(start: Callable[[], Run], secret_env: None) -> None:
    run = start()
    print(f"calling the service with {API_KEY}")
    logging.getLogger("gst_auto.test").error("login failed for %s", APP_PASSWORD)
    try:
        raise RuntimeError(f"bad key {API_KEY}")
    except RuntimeError:
        logging.getLogger("gst_auto.test").exception("it failed")

    text = run.text()
    assert API_KEY not in text and "abcd efgh" not in text
    assert text.count(log_config.MASK) == 3  # the printed key, the password, and the key in the error message


# ---------- levels and sources ----------
def test_logged_and_printed_lines_carry_level_and_source(start: Callable[[], Run]) -> None:
    run = start()
    logging.getLogger("gst_auto.pipeline.intake").warning("slow service")
    print("printed line")
    print("error line", file=sys.stderr)

    lines = run.text().splitlines()
    assert any(line.endswith("| WARNING | gst_auto.pipeline.intake | slow service") for line in lines)
    assert any(line.endswith("| INFO | console | printed line") for line in lines)
    assert any(line.endswith("| ERROR | console | error line") for line in lines)
    assert "[WARNING] slow service" in run.stderr.getvalue()  # warnings also reach the console


def test_the_console_shows_steps_and_problems_but_not_the_audit_trail(start: Callable[[], Run]) -> None:
    run = start()
    logging.getLogger("gst_auto.pipeline.tally_export").info("[Tally XML] C001 | 11-2026 | 3 vouchers")
    logging.getLogger("gst_auto.pipeline.intake").error("Failed on bad.pdf")
    log_config.audit("tally export", period="11-2026")

    assert "[Tally XML] C001 | 11-2026 | 3 vouchers\n" in run.stdout.getvalue()
    assert "Failed on bad.pdf" not in run.stdout.getvalue()
    assert "[ERROR] Failed on bad.pdf" in run.stderr.getvalue()
    assert "tally export" not in run.stdout.getvalue() + run.stderr.getvalue()
    assert "tally export | period=11-2026" in run.text()  # the file has all of it


def test_the_level_in_settings_decides_how_much_is_logged(start: Callable[[], Run]) -> None:
    run = start()
    logger = logging.getLogger("gst_auto.test")
    logger.debug("hidden detail")
    logger.info("an ordinary step")
    assert "hidden detail" not in run.text()
    assert "an ordinary step" in run.text()

    app_settings.save({"log_level": "debug"})
    log_config.set_level()
    logger.debug("shown detail")
    app_settings.save({"log_level": "ERROR"})
    log_config.set_level()
    logger.warning("hidden warning")

    text = run.text()
    assert "| DEBUG | gst_auto.test | shown detail" in text
    assert "hidden warning" not in text


def test_a_log_level_that_does_not_exist_is_refused() -> None:
    with pytest.raises(app_settings.SettingError, match="must be one of"):
        app_settings.save({"log_level": "LOUD"})


def test_library_noise_stays_out_of_the_log(start: Callable[[], Run]) -> None:
    run = start()
    app_settings.save({"log_level": "DEBUG"})
    log_config.set_level()

    logging.getLogger("urllib3.connectionpool").debug("connection chatter")

    assert "connection chatter" not in run.text()


# ---------- errors nothing caught ----------
def test_unhandled_errors_are_logged_with_traceback_and_shown(
    start: Callable[[], Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    run = start()
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    shown: list[str] = []
    log_config.install_exception_hooks(shown.append)

    try:
        raise ValueError("boom")
    except ValueError as error:
        sys.excepthook(type(error), error, error.__traceback__)

    text = run.text()
    assert "| CRITICAL | gst_auto | Unhandled error" in text
    assert "Traceback (most recent call last)" in text and "ValueError: boom" in text
    assert shown == ["ValueError: boom"]


def test_a_failing_error_window_does_not_hide_the_error(start: Callable[[], Run], monkeypatch: pytest.MonkeyPatch) -> None:
    run = start()
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)

    def broken(message: str) -> None:
        raise RuntimeError("no window")

    log_config.install_exception_hooks(broken)
    sys.excepthook(KeyError, KeyError("x"), None)

    text = run.text()
    assert "Unhandled error" in text and "Could not show the error to the operator" in text


def test_errors_in_other_threads_are_logged(start: Callable[[], Run], monkeypatch: pytest.MonkeyPatch) -> None:
    run = start()
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    log_config.install_exception_hooks()

    def fail() -> None:
        raise ValueError("thread boom")

    thread = threading.Thread(target=fail, name="helper")
    thread.start()
    thread.join()

    text = run.text()
    assert "Unhandled error in thread helper" in text and "thread boom" in text


# ---------- tasks, settings and the audit trail ----------
def test_a_failed_background_task_is_logged_with_its_traceback(caplog: pytest.LogCaptureFixture) -> None:
    def broken_task() -> None:
        raise ValueError("bad bill")

    errors: list[str] = []
    worker = Worker(broken_task)
    worker.signals.error.connect(errors.append)

    worker.run()

    assert errors == ["ValueError: bad bill"]
    failure = next(record for record in caplog.records if "Task failed" in record.getMessage())
    assert failure.levelname == "ERROR" and failure.exc_info
    assert "broken_task" in failure.getMessage()


def test_changed_settings_are_audited_but_secret_values_never(
    caplog: pytest.LogCaptureFixture, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    caplog.set_level(logging.INFO, logger="gst_auto.audit")

    app_settings.save({"notice_urgent_days": 9, "ai_delay_seconds": 6.0})  # the second is already the default
    secrets.save_settings({"GEMINI_API_KEY": API_KEY, "PRACTICE_NAME": "Dhuruvah"}, tmp_path / ".env")

    messages = [record.getMessage() for record in caplog.records]
    assert any(m.startswith("setting changed | notice_urgent_days=9 (was 7)") for m in messages)
    assert not any("ai_delay_seconds" in m for m in messages)
    saved = next(m for m in messages if m.startswith("settings saved"))
    assert "GEMINI_API_KEY" in saved and "PRACTICE_NAME" in saved
    assert not any(API_KEY in m or "Dhuruvah" in m for m in messages)


def test_audit_writes_one_line_of_identifiers(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="gst_auto.audit")

    log_config.audit("gstr1 frozen", client="C001", period="11-2026", version=2)
    log_config.audit("nothing to add")

    assert [record.getMessage() for record in caplog.records] == [
        "gstr1 frozen | client=C001 period=11-2026 version=2",
        "nothing to add | -",
    ]
    assert all(record.name == "gst_auto.audit" for record in caplog.records)


def test_the_help_menu_opens_the_logs_folder_and_errors_point_to_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    monkeypatch.setattr(log_config, "_active_dir", tmp_path)
    opened: list[Path] = []
    def record_open(path: Path) -> bool:
        opened.append(path)
        return True

    monkeypatch.setattr(main_window, "open_path", record_open)
    shown: list[str] = []
    monkeypatch.setattr(QMessageBox, "critical", lambda *args: shown.append(str(args[2])))

    window.open_logs_action.trigger()
    window._worker_error("ValueError: bad bill")

    assert opened == [tmp_path]
    assert window.open_logs_action.text() == "Open Logs Folder"
    assert shown and shown[0].startswith("ValueError: bad bill") and str(tmp_path) in shown[0]
    assert app is not None
