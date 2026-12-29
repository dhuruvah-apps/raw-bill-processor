"""Which clients have uploaded their bills for the period, with a one-click, confirmed reminder to those who haven't."""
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

from gst_auto.notify import send_reminders
from gst_auto.pipeline import intake_status
from gst_auto.ui.desktop import open_path
from gst_auto.ui.hygiene_dialog import reports_folder
from gst_auto.ui.tones import ATTENTION, shade
from gst_auto.ui.translations import text

if TYPE_CHECKING:
    from pathlib import Path

    from gst_auto.models import UploadStatusReport

COLUMNS = ("client", "us_files", "us_clean", "us_exceptions", "us_status")
STATUS_KEYS = {
    intake_status.FOLDER_MISSING: "us_st_folder_missing",
    intake_status.PENDING_UPLOAD: "us_st_pending",
    intake_status.IN_QUEUE: "us_st_queue",
    intake_status.NEEDS_REVIEW: "us_st_review",
    intake_status.READY: "us_st_ready",
}
NEEDS_ATTENTION = {intake_status.PENDING_UPLOAD, intake_status.FOLDER_MISSING}


class UploadStatusDialog(QDialog):
    """`send_requested` tells the caller to send the reminders (it does that in the background)."""

    def __init__(
        self, report: UploadStatusReport, language: str, can_email: bool, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.report = report
        self.language = language
        self.can_email = can_email
        self.send_requested = False
        self.setWindowTitle(text("us_title", language, period=report.period))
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
                f"{client.code} - {client.name}", str(client.files), str(client.clean), str(client.exceptions),
                text(STATUS_KEYS[client.status], language),
            ]
            for column, value in enumerate(cells):
                item = QTableWidgetItem(value)
                if client.status in NEEDS_ATTENTION:
                    shade(item, ATTENTION)
                self.table.setItem(row, column, item)
        self.table.resizeColumnsToContents()
        layout.addWidget(self.table, 1)

        buttons = QHBoxLayout()
        self.send_button = QPushButton(text("us_send", language))
        self.send_button.setEnabled(bool(intake_status.pending_uploads(report)))
        self.send_button.clicked.connect(self._send)
        reports = QPushButton(text("open_reports_folder", language))
        reports.clicked.connect(self._open_reports)
        close = QPushButton(text("close", language))
        close.clicked.connect(self.accept)
        buttons.addWidget(self.send_button)
        buttons.addWidget(reports)
        buttons.addStretch()
        buttons.addWidget(close)
        layout.addLayout(buttons)

    def _summary_text(self) -> str:
        report = self.report
        if not report.clients:
            return text("us_none", self.language)
        pending = intake_status.pending_uploads(report)
        if pending:
            return text("us_summary", self.language, pending=len(pending), total=len(report.clients))
        return text("us_all_in", self.language, total=len(report.clients))

    def _send(self) -> None:
        title = text("us_send_title", self.language)
        if not self.can_email:
            QMessageBox.warning(self, title, text("needs_gmail", self.language))
            return
        try:
            plan = send_reminders.plan_reminders(self.report.period)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, title, str(exc))
            return

        to_send = [target for target in plan if target.action == send_reminders.SEND]
        if not to_send:
            QMessageBox.information(self, title, text("us_nobody", self.language))
            return
        no_email = sum(target.action == send_reminders.NO_EMAIL for target in plan)
        already = sum(target.action == send_reminders.ALREADY_SENT for target in plan)
        message = text("us_confirm", self.language, count=len(to_send), period=self.report.period)
        if no_email or already:
            message += text("us_confirm_skipped", self.language, no_email=no_email, already=already)
        box = QMessageBox(QMessageBox.Icon.Question, title, message, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, self)
        box.setDetailedText("\n".join(f"{target.code} - {target.name} <{target.email}>" for target in to_send))
        if box.exec() == QMessageBox.StandardButton.Yes:
            self.send_requested = True
            self.accept()

    def _open_reports(self) -> None:
        folder: Path = reports_folder(self.report.period)
        if not open_path(folder):
            QMessageBox.warning(self, text("action_error_title", self.language), text("open_failed", self.language, path=folder))
