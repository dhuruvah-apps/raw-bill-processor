"""Background worker used to keep the GUI responsive."""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QRunnable, Signal

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)


class WorkerSignals(QObject):
    finished = Signal(object)
    error = Signal(str)


class Worker(QRunnable):
    def __init__(self, function: Callable[..., object], *args: object, **kwargs: object) -> None:
        super().__init__()
        self.function = function
        self.args = args
        self.kwargs = kwargs
        self.signals = WorkerSignals()

    def run(self) -> None:
        name = getattr(self.function, "__qualname__", repr(self.function))
        logger.info("Task started: %s", name)
        try:
            result = self.function(*self.args, **self.kwargs)
        except Exception as exc:
            logger.exception("Task failed: %s", name)
            self.signals.error.emit(f"{type(exc).__name__}: {exc}")
        else:
            logger.info("Task finished: %s", name)
            self.signals.finished.emit(result)
