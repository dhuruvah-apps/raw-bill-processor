"""Run logging: mirrors everything a script prints (stdout + stderr, including tracebacks)
into logs/<script_name>/<script_name>_YYYY-MM-DD.log, while still printing to the console.

Usage (first thing in a command's entry point):
    from gst_auto.core.log_config import setup_logging
    setup_logging()
"""
import atexit
import sys
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, TextIO, cast

from gst_auto.core.workspace import LOG_ROOT

RETENTION_DAYS = 30

_active_dir: Path | None = None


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
        cutoff = datetime.now() - timedelta(days=RETENTION_DAYS)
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

    def write(self, text: str) -> None:
        if not text:
            return
        with self._lock:
            now = datetime.now()
            fh = self._ensure_open(now)
            stamp = f"{now:%Y-%m-%d %H:%M:%S} | "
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
    def __init__(self, stream: TextIO | None, log_file: _DailyLogFile) -> None:
        self._stream = stream
        self._log_file = log_file

    def write(self, text: str) -> int:
        if self._stream is not None:
            self._stream.write(text)
        self._log_file.write(text)
        return len(text)

    def flush(self) -> None:
        if self._stream is not None:
            self._stream.flush()

    def __getattr__(self, attr: str) -> object:
        return getattr(self._stream, attr)


def setup_logging(name: str | None = None) -> Path:
    """Start mirroring console output to the log file. Returns the script's log directory."""
    global _active_dir
    if _active_dir:
        return _active_dir

    name = name or Path(sys.argv[0]).stem or "script"
    log_file = _DailyLogFile(name)
    _active_dir = log_file.directory

    # _Tee forwards every other TextIO attribute to the wrapped stream through __getattr__
    sys.stdout = cast("TextIO", _Tee(sys.stdout, log_file))
    sys.stderr = cast("TextIO", _Tee(sys.stderr, log_file))

    log_file.write(f"===== START {name} | args: {' '.join(sys.argv[1:]) or '-'} =====\n")
    def _finish() -> None:
        log_file.write(f"===== END {name} =====\n")
        log_file.close()

    atexit.register(_finish)
    return _active_dir
