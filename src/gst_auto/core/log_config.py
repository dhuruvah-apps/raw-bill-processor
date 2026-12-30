"""Run logging.

Everything the program prints (stdout and stderr, including tracebacks) and everything written through Python's
``logging`` goes to ``logs/<script_name>/<script_name>_YYYY-MM-DD.log``, one line per entry::

    2026-12-29 20:47:03 | INFO | gst_auto.pipeline.intake | Processed 12 bills

Lines that are printed rather than logged carry the level INFO (stdout) or ERROR (stderr) and the source
``console``. Secrets (the API key, the Gmail password, the Phase token) are masked before anything is written.

Usage, first thing in a command's entry point::

    from gst_auto.core.log_config import setup_logging
    setup_logging()

and in a module::

    logger = logging.getLogger(__name__)
    logger.info("...")
"""
import atexit
import logging
import os
import re
import sys
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, TextIO, cast

from gst_auto.core import app_settings
from gst_auto.core.workspace import LOG_ROOT

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import TracebackType

APP_LOGGER = "gst_auto"
AUDIT_LOGGER = "gst_auto.audit"
SECRET_VARIABLES = ("GEMINI_API_KEY", "GMAIL_APP_PASSWORD", "PHASE_TOKEN")
MIN_SECRET_LENGTH = 6  # a shorter value would mask ordinary text
MASK = "***"
_KEY_SHAPES = (
    re.compile(r"AIza[0-9A-Za-z_\-]{30,}"),  # a Google API key
    re.compile(r"(?i)\b(key|token|password|passwd)=[^&\s'\"]+"),  # a secret in a URL or a pasted setting
)

_active_dir: Path | None = None
_handlers: list[logging.Handler] = []
_console_handlers: list[logging.Handler] = []


class _ConsoleOnly(logging.Filter):
    """Which records the console shows: steps below WARNING go to stdout, warnings and errors to stderr; the audit
    trail is for the log file only."""

    def __init__(self, *, warnings: bool) -> None:
        super().__init__()
        self._warnings = warnings

    def filter(self, record: logging.LogRecord) -> bool:
        return record.name != AUDIT_LOGGER and (record.levelno >= logging.WARNING) == self._warnings


def redact(text: str) -> str:
    """The text with secrets masked: the values of the secret settings, and anything shaped like an API key."""
    for name in SECRET_VARIABLES:
        value = os.environ.get(name, "").strip()
        for form in {value, value.replace(" ", "")}:  # the Gmail password is shown with spaces and used without
            if len(form) >= MIN_SECRET_LENGTH:
                text = text.replace(form, MASK)
    text = _KEY_SHAPES[0].sub(MASK, text)
    return _KEY_SHAPES[1].sub(lambda match: f"{match.group(1)}={MASK}", text)


class _DailyLogFile:
    """Append-only log file that rolls over to a new dated file at midnight."""

    def __init__(self, name: str) -> None:
        self._name = name
        self.directory = LOG_ROOT / name
        self.directory.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._date: date | None = None
        self._fh: TextIO | None = None
        self._at_line_start = True
        self._prune()

    def _prune(self) -> None:
        cutoff = datetime.now() - timedelta(days=app_settings.integer("log_retention_days"))
        for old in self.directory.glob(f"{self._name}_*.log"):
            if datetime.fromtimestamp(old.stat().st_mtime) < cutoff:
                old.unlink(missing_ok=True)

    def _ensure_open(self, now: datetime) -> TextIO:
        today = now.date()
        if self._fh is None or self._date != today:
            if self._fh:
                self._fh.close()
            self._fh = open(self.directory / f"{self._name}_{today:%Y-%m-%d}.log", "a", encoding="utf-8")
            self._date = today
            self._at_line_start = True
        return self._fh

    def write(self, text: str, level: str = "INFO", source: str = "console") -> None:
        """Add text to the log. Each line that starts an entry gets the time, level and source in front."""
        if not text:
            return
        text = redact(text)
        with self._lock:
            now = datetime.now()
            fh = self._ensure_open(now)
            stamp = f"{now:%Y-%m-%d %H:%M:%S} | {level} | {source} | "
            for line in text.splitlines(keepends=True):
                if self._at_line_start and line.strip():
                    fh.write(stamp)
                fh.write(line)
                self._at_line_start = line.endswith(("\n", "\r"))
            fh.flush()

    def close(self) -> None:
        with self._lock:
            if self._fh:
                self._fh.close()
                self._fh = None
                self._date = None


class _Tee:
    """Passes what is printed on to the real stream and copies it to the log (stderr as ERROR)."""

    def __init__(self, stream: TextIO | None, log_file: _DailyLogFile, level: str = "INFO") -> None:
        self._stream = stream
        self._log_file = log_file
        self._level = level

    def write(self, text: str) -> int:
        if self._stream is not None:
            self._stream.write(text)
        self._log_file.write(text, self._level, "console")
        return len(text)

    def flush(self) -> None:
        if self._stream is not None:
            self._stream.flush()

    def __getattr__(self, attr: str) -> object:
        return getattr(self._stream, attr)


class _FileHandler(logging.Handler):
    """Writes ``logging`` records to the day's log file, with the traceback when there is one."""

    def __init__(self, log_file: _DailyLogFile) -> None:
        super().__init__()
        self._log_file = log_file
        self.setFormatter(logging.Formatter("%(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._log_file.write(self.format(record) + "\n", record.levelname, record.name)
        except Exception:
            self.handleError(record)


def configured_level() -> int:
    """The level set in Settings (INFO unless changed)."""
    name = app_settings.text("log_level").upper()
    return logging.getLevelNamesMapping().get(name, logging.INFO)


def set_level() -> None:
    """Apply the level in Settings to the program's own loggers and the console. Libraries stay at WARNING."""
    level = configured_level()
    logging.getLogger(APP_LOGGER).setLevel(level)
    for handler in _console_handlers:
        handler.setLevel(max(level, logging.WARNING) if handler.get_name() == "console-errors" else level)


def log_root() -> Path:
    """The folder holding every program's log folder."""
    return LOG_ROOT


def log_directory() -> Path | None:
    """Where this run's log files are, or None before logging has started."""
    return _active_dir


def audit(action: str, **details: object) -> None:
    """Record something an operator did (approved a bill, froze a return, sent emails), as one line:
    ``action | key=value ...``. Never pass secrets or whole bills, only identifiers and counts."""
    shown = " ".join(f"{key}={value}" for key, value in details.items())
    logging.getLogger(AUDIT_LOGGER).info("%s | %s", action, shown or "-")


def install_exception_hooks(on_error: "Callable[[str], None] | None" = None) -> None:
    """Log errors nothing caught, in the main thread and in other threads, with their traceback. `on_error` is told
    the one-line message, so a window can show it. Without this a windowed program loses the error entirely."""
    logger = logging.getLogger(APP_LOGGER)

    def excepthook(kind: type[BaseException], error: BaseException, trace: "TracebackType | None") -> None:
        if issubclass(kind, KeyboardInterrupt):
            sys.__excepthook__(kind, error, trace)
            return
        logger.critical("Unhandled error", exc_info=(kind, error, trace))
        if on_error is not None:
            try:
                on_error(f"{kind.__name__}: {error}")
            except Exception:
                logger.exception("Could not show the error to the operator")

    def thread_hook(args: threading.ExceptHookArgs) -> None:
        if args.exc_type is not SystemExit and args.exc_value is not None:
            logger.critical(
                "Unhandled error in thread %s", args.thread.name if args.thread else "?",
                exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
            )

    sys.excepthook = excepthook
    threading.excepthook = thread_hook


def setup_logging(name: str | None = None) -> Path:
    """Start logging to the log file and mirroring console output into it. Returns the script's log directory."""
    global _active_dir
    if _active_dir:
        return _active_dir

    name = name or Path(sys.argv[0]).stem or "script"
    log_file = _DailyLogFile(name)
    _active_dir = log_file.directory

    console_out, console_err = sys.stdout, sys.stderr  # what the operator sees, before they are wrapped
    # _Tee forwards every other TextIO attribute to the wrapped stream through __getattr__
    sys.stdout = cast("TextIO", _Tee(sys.stdout, log_file))
    sys.stderr = cast("TextIO", _Tee(sys.stderr, log_file, "ERROR"))

    root = logging.getLogger()
    root.setLevel(logging.WARNING)
    file_handler = _FileHandler(log_file)
    _handlers.append(file_handler)
    root.addHandler(file_handler)
    # A windowed program has no console (the stream is None); a terminal gets the steps and the problems
    for stream, name_, warnings, form in (
        (console_out, "console-steps", False, "%(message)s"),
        (console_err, "console-errors", True, "[%(levelname)s] %(message)s"),
    ):
        if stream is None:
            continue
        console_handler = logging.StreamHandler(stream)
        console_handler.set_name(name_)
        console_handler.addFilter(_ConsoleOnly(warnings=warnings))
        console_handler.setFormatter(logging.Formatter(form))
        _handlers.append(console_handler)
        _console_handlers.append(console_handler)
        root.addHandler(console_handler)
    set_level()
    logging.captureWarnings(True)

    log_file.write(f"===== START {name} | args: {' '.join(sys.argv[1:]) or '-'} =====\n")

    def _finish() -> None:
        log_file.write(f"===== END {name} =====\n")
        for handler in _handlers:
            root.removeHandler(handler)
        _handlers.clear()
        _console_handlers.clear()
        log_file.close()

    atexit.register(_finish)
    return _active_dir
