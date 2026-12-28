"""Practice overview: every client's standing for the period in one table, with the next step and its priority.

The table lists the most urgent clients first. A double-click opens that client's held bills; the other buttons open
the client's folder and save the table as an Excel sheet.
"""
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

from gst_auto.pipeline import practice_overview
from gst_auto.ui.desktop import open_path
from gst_auto.ui.filing_tracker_dialog import FILING_STATUS_KEYS, OVERDUE_COLOR
from gst_auto.ui.hygiene_dialog import ATTENTION
from gst_auto.ui.translations import text
from gst_auto.ui.upload_status_dialog import STATUS_KEYS

if TYPE_CHECKING:
    from collections.abc import Callable

    from gst_auto.models import ClientOverview, PracticeOverview

COLUMNS = (
    "po_priority", "client", "po_upload", "po_review", "po_approved", "po_held", "po_gstr1", "po_gstr3b",
    "po_notices", "po_next",
)
PRIORITY_COLUMN = 0
PRIORITY_COLORS = {practice_overview.URGENT: OVERDUE_COLOR, practice_overview.ATTENTION: ATTENTION}


def _filing_text(status: str, language: str) -> str:
    if not status:
        return "-"  # no return of this kind falls due in the period
    return text(FILING_STATUS_KEYS[status], language) if status in FILING_STATUS_KEYS else status


def row_cells(client: ClientOverview, language: str) -> list[str]:
    """One client's row as shown on the screen (and saved to Excel), in the order of COLUMNS."""
    return [
        text(f"po_pr_{client.priority}", language),
        f"{client.code} - {client.name}",
        text(STATUS_KEYS[client.upload], language),
        str(client.review.waiting),
        str(client.review.approved),
        str(client.held),
        _filing_text(client.gstr1, language),
        _filing_text(client.gstr3b, language),
        str(client.open_notices),
        text(f"po_act_{client.action}", language, count=client.action_count),
    ]


def headers(language: str) -> list[str]:
    return [text(key, language) for key in COLUMNS]


class PracticeOverviewDialog(QDialog):
    """`exceptions_for` is set to a client code when the operator asked for that client's held bills; the caller
    opens them after this dialog closes. `reload` reads the overview again."""

    def __init__(
        self,
        overview: PracticeOverview,
        language: str,
        reload: Callable[[], PracticeOverview],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.overview = overview
        self.language = language
        self._reload_overview = reload
        self.exceptions_for = ""
        self.setWindowTitle(text("po_title", language, period=overview.period, fy=overview.fy))
        self.resize(1180, 520)

        layout = QVBoxLayout(self)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.hint = QLabel(text("po_hint", language))
        layout.addWidget(self.hint)

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(headers(language))
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.doubleClicked.connect(self._open_held)
        layout.addWidget(self.table, 1)

        buttons = QHBoxLayout()
        self.refresh_button = self._button("refresh", self._refresh)
        self.export_button = self._button("po_export", self._export)
        self.folder_button = self._button("po_open_client", self._open_folder)
        self.held_button = self._button("po_open_exceptions", self._open_held)
        close = self._button("close", self.accept)
        for button in (self.refresh_button, self.export_button, self.folder_button, self.held_button):
            buttons.addWidget(button)
        buttons.addStretch()
        buttons.addWidget(close)
        layout.addLayout(buttons)
        self._fill()

    def _button(self, key: str, handler: Callable[[], None]) -> QPushButton:
        button = QPushButton(text(key, self.language))
        button.clicked.connect(handler)
        return button

    # ----- showing -----
    def _fill(self) -> None:
        overview, language = self.overview, self.language
        self.table.setRowCount(len(overview.clients))
        for row, client in enumerate(overview.clients):
            for column, value in enumerate(row_cells(client, language)):
                item = QTableWidgetItem(value)
                if column == PRIORITY_COLUMN and client.priority in PRIORITY_COLORS:
                    item.setBackground(QColor(PRIORITY_COLORS[client.priority]))
                self.table.setItem(row, column, item)
        self.table.resizeColumnsToContents()
        if overview.clients:
            self.summary.setText(text(
                "po_summary", language,
                urgent=overview.count(practice_overview.URGENT), attention=overview.count(practice_overview.ATTENTION),
                on_track=overview.count(practice_overview.ON_TRACK), done=overview.count(practice_overview.DONE),
                g1=overview.gstr1_filed, g3=overview.gstr3b_filed,
            ))
        else:
            self.summary.setText(text("us_none", language))
        for button in (self.export_button, self.folder_button, self.held_button):
            button.setEnabled(bool(overview.clients))

    def _selected(self) -> ClientOverview | None:
        row = self.table.currentRow()
        if 0 <= row < len(self.overview.clients):
            return self.overview.clients[row]
        QMessageBox.information(self, self.windowTitle(), text("po_select_client", self.language))
        return None

    # ----- actions -----
    def _refresh(self) -> None:
        try:
            self.overview = self._reload_overview()
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, self.windowTitle(), str(exc))
            return
        self._fill()

    def _export(self) -> None:
        rows = [row_cells(client, self.language) for client in self.overview.clients]
        try:
            path = practice_overview.write_workbook(
                practice_overview.workbook_path(self.overview.period), headers(self.language), rows
            )
        except OSError as exc:  # for example, the sheet is open in Excel
            QMessageBox.warning(self, self.windowTitle(), str(exc))
            return
        QMessageBox.information(self, self.windowTitle(), text("po_exported", self.language, path=path))

    def _open_folder(self) -> None:
        client = self._selected()
        if client is not None and not open_path(client.folder):
            QMessageBox.warning(self, self.windowTitle(), str(client.folder))

    def _open_held(self) -> None:
        client = self._selected()
        if client is None:
            return
        if not client.held:
            QMessageBox.information(self, self.windowTitle(), text("po_no_held", self.language))
            return
        self.exceptions_for = client.code
        self.accept()
