"""Result of the GST error check: one line per client, what needs attention, and where the details are."""
from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from gst_auto.core import report_paths
from gst_auto.pipeline import hygiene
from gst_auto.ui.desktop import open_path
from gst_auto.ui.tones import ATTENTION, shade
from gst_auto.ui.translations import text

if TYPE_CHECKING:
    from pathlib import Path

    from gst_auto.models import HygieneReport

COLUMNS = ("client", "hy_sales_ok", "hy_purchases_ok", "hy_flagged", "hy_waiting", "hy_status")
STATUS_KEYS = {
    hygiene.READY: "hy_status_ready",
    hygiene.NEEDS_REVIEW: "hy_status_review",
    hygiene.NO_DATA: "hy_status_no_data",
    hygiene.EMPTY_FILE: "hy_status_no_data",
    hygiene.NONE_APPROVED: "hy_status_none_approved",
}


def reports_folder(period: str) -> Path:
    """The period's reports folder, or the top reports folder when nothing was written for it yet."""
    folder = report_paths.REPORTS_ROOT / period
    return folder if folder.exists() else report_paths.REPORTS_ROOT


class HygieneDialog(QDialog):
    def __init__(self, report: HygieneReport, language: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.report = report
        self.language = language
        self.setWindowTitle(text("hy_title", language, period=report.period))
        self.resize(820, 460)

        layout = QVBoxLayout(self)
        self.summary = QLabel(self._summary_text())
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)

        self.table = QTableWidget(len(report.clients), len(COLUMNS))
        self.table.setHorizontalHeaderLabels([text(key, language) for key in COLUMNS])
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.horizontalHeader().setStretchLastSection(True)
        for row, client in enumerate(report.clients):
            cells = [
                f"{client.code} - {client.name}", str(client.sales_ok), str(client.purchases_ok),
                str(client.flagged), str(client.not_approved), text(STATUS_KEYS[client.status], language),
            ]
            for column, value in enumerate(cells):
                item = QTableWidgetItem(value)
                if client.flagged and column in (3, 5):
                    shade(item, ATTENTION)
                self.table.setItem(row, column, item)
        self.table.resizeColumnsToContents()
        layout.addWidget(self.table, 1)

        buttons = QHBoxLayout()
        self.errors_button = QPushButton(text("hy_open_errors", language))
        self.errors_button.setEnabled(report.exceptions_report is not None)
        self.errors_button.clicked.connect(self._open_errors)
        reports = QPushButton(text("open_reports_folder", language))
        reports.clicked.connect(self._open_reports)
        close = QPushButton(text("close", language))
        close.clicked.connect(self.accept)
        buttons.addWidget(self.errors_button)
        buttons.addWidget(reports)
        buttons.addStretch()
        buttons.addWidget(close)
        layout.addLayout(buttons)

    def _summary_text(self) -> str:
        report = self.report
        lines: list[str] = []
        if report.checked == 0:
            lines.append(text("hy_nothing", self.language))
        elif report.flagged:
            lines.append(text("hy_problems", self.language, flagged=report.flagged, checked=report.checked))
        else:
            lines.append(text("hy_clear", self.language, checked=report.checked))
        if report.not_approved:
            lines.append(text("hy_waiting_note", self.language, count=report.not_approved))
        return "\n".join(lines)

    def _open_errors(self) -> None:
        if report_file := self.report.exceptions_report:
            self._open(report_file)

    def _open_reports(self) -> None:
        self._open(reports_folder(self.report.period))

    def _open(self, path: Path) -> None:
        if not open_path(path):
            QMessageBox.warning(self, text("action_error_title", self.language), text("open_failed", self.language, path=path))
