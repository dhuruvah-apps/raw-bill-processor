"""Exceptions screen: bills held back at intake and files that could not be read.

A held bill can be corrected and released to the review queue, moved to the client it belongs to (after the
operator confirms), or discarded with a reason. Nothing can be released without passing the same checks as
a fresh bill. Reading the files again is left to the main window, which runs it in the background.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from gst_auto.pipeline import exception_review
from gst_auto.pipeline.bill_checks import NOTE_SEPARATOR
from gst_auto.ui.bill_edit_dialog import BillEditDialog
from gst_auto.ui.formatting import render_preview, source_file_path
from gst_auto.ui.translations import text

if TYPE_CHECKING:
    from PySide6.QtCore import QModelIndex

    from gst_auto.models import HeldBill

# (row field, text key for its heading)
BILL_COLUMNS = [
    ("client_code", "client"),
    ("invoice_no", "invoice"),
    ("counterparty_name", "party"),
    ("invoice_date", "date"),
    ("grand_total", "grand_total"),
    ("reason_text", "reason"),
]
FILE_COLUMNS = [
    ("client_code", "client"),
    ("source_file", "source_file"),
    ("failed_at", "failed_at"),
    ("error", "error"),
]


def _table(columns: list[tuple[str, str]], language: str) -> QTableWidget:
    table = QTableWidget(0, len(columns))
    table.setHorizontalHeaderLabels([text(key, language) for _, key in columns])
    table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    table.horizontalHeader().setStretchLastSection(True)
    return table


def _bill_cells(held: HeldBill) -> dict[str, str]:
    """What the held-bills table shows for one bill, by column field."""
    bill = held.bill
    return {
        "client_code": held.client_code, "invoice_no": bill.invoice_no, "counterparty_name": bill.counterparty_name,
        "invoice_date": bill.invoice_date, "grand_total": bill.to_row()["grand_total"],
        "reason_text": held.reason_text, "exception_reason": held.exception_reason,
    }


def _fill(table: QTableWidget, columns: list[tuple[str, str]], rows: list[dict[str, str]], tooltip_field: str) -> None:
    table.setRowCount(len(rows))
    for row_index, row in enumerate(rows):
        for column_index, (field, _) in enumerate(columns):
            item = QTableWidgetItem(row.get(field, ""))
            item.setToolTip(row.get(tooltip_field, ""))
            table.setItem(row_index, column_index, item)
    table.resizeColumnsToContents()


class ExceptionsDialog(QDialog):
    """Lists the period's held bills and failed files. `changed` tells the caller the review queue may have
    new bills; `retry_requested` asks it to read the failed files again."""

    def __init__(
        self, period: str, language: str, operator: str, can_retry: bool, parent: QWidget | None = None,
        *, client_code: str = "",
    ) -> None:
        super().__init__(parent)
        self.period = period
        self.language = language
        self.operator = operator
        self.changed = False
        self.retry_requested = False
        self.bills: list[HeldBill] = []
        self.files: list[dict[str, str]] = []
        self.setWindowTitle(text("exceptions_title", language) + f" - {period}")
        self.resize(1100, 600)

        layout = QVBoxLayout(self)
        self.summary = QLabel()
        layout.addWidget(self.summary)
        self.tabs = QTabWidget()
        self.tabs.addTab(self._bills_tab(), text("tab_held_bills", language))
        self.tabs.addTab(self._files_tab(can_retry), text("tab_failed_files", language))
        layout.addWidget(self.tabs, 1)
        close = QPushButton(text("close", language))
        close.clicked.connect(self.accept)
        layout.addWidget(close, alignment=Qt.AlignmentFlag.AlignRight)
        self._reload()
        if client_code:
            self._focus_client(client_code)

    # ----- building the tabs -----
    def _bills_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.bills_table = _table(BILL_COLUMNS, self.language)
        self.bills_table.currentCellChanged.connect(self._show_preview)
        self.bills_table.doubleClicked.connect(self._release_from_click)
        splitter.addWidget(self.bills_table)
        self.preview = QLabel(text("preview_prompt", self.language))
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumSize(320, 300)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.preview)
        splitter.addWidget(scroll)
        splitter.setSizes([700, 380])
        layout.addWidget(splitter, 1)

        buttons = QHBoxLayout()
        self.release_button = QPushButton(text("fix_release", self.language))
        self.release_button.clicked.connect(self._release)
        self.move_button = QPushButton(text("move_to_client", self.language))
        self.move_button.clicked.connect(self._move)
        self.discard_button = QPushButton(text("discard", self.language))
        self.discard_button.clicked.connect(self._discard_bill)
        for button in (self.release_button, self.move_button, self.discard_button):
            buttons.addWidget(button)
        buttons.addStretch()
        layout.addLayout(buttons)
        return tab

    def _files_tab(self, can_retry: bool) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        self.files_table = _table(FILE_COLUMNS, self.language)
        layout.addWidget(self.files_table, 1)

        buttons = QHBoxLayout()
        self.retry_button = QPushButton(text("retry", self.language))
        self.retry_button.setEnabled(can_retry)
        self.retry_button.clicked.connect(self._retry)
        self.discard_file_button = QPushButton(text("discard", self.language))
        self.discard_file_button.clicked.connect(self._discard_file)
        buttons.addWidget(self.retry_button)
        buttons.addWidget(self.discard_file_button)
        buttons.addStretch()
        layout.addLayout(buttons)
        return tab

    # ----- data -----
    def _reload(self) -> None:
        self.bills = exception_review.list_exceptions(self.period)
        self.files = exception_review.list_failed_files(self.period)
        _fill(self.bills_table, BILL_COLUMNS, [_bill_cells(held) for held in self.bills], "exception_reason")
        _fill(self.files_table, FILE_COLUMNS, self.files, "error")
        self.summary.setText(text("exceptions_summary", self.language, bills=len(self.bills), files=len(self.files)))
        if not self.bills:
            self.preview.clear()
            self.preview.setText(text("preview_prompt", self.language))

    def _focus_client(self, client_code: str) -> None:
        """Select the client's first held bill, or its first failed file when it has no held bill."""
        for index, held in enumerate(self.bills):
            if held.client_code == client_code:
                self.tabs.setCurrentIndex(0)
                self.bills_table.selectRow(index)
                return
        for index, failed in enumerate(self.files):
            if failed["client_code"] == client_code:
                self.tabs.setCurrentIndex(1)
                self.files_table.selectRow(index)
                return

    def _selected_bill(self) -> HeldBill | None:
        row = self.bills_table.currentRow()
        if 0 <= row < len(self.bills):
            return self.bills[row]
        QMessageBox.information(self, self.windowTitle(), text("manage_select_first", self.language))
        return None

    def _selected_file(self) -> dict[str, str] | None:
        row = self.files_table.currentRow()
        if 0 <= row < len(self.files):
            return self.files[row]
        QMessageBox.information(self, self.windowTitle(), text("manage_select_first", self.language))
        return None

    def _show_preview(self, row_index: int, *_: object) -> None:
        if not 0 <= row_index < len(self.bills):
            return
        held = self.bills[row_index]
        path = source_file_path(str(held.period_dir), held.bill.source_file)
        pixmap = render_preview(path)
        if pixmap is None:
            self.preview.clear()
            self.preview.setText(text("preview_unavailable", self.language, path=path))
        else:
            self.preview.setPixmap(pixmap.scaled(
                self.preview.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
            ))

    # ----- held bills -----
    def _release_from_click(self, _index: QModelIndex) -> None:
        self._release()

    def _release(self) -> None:
        held = self._selected_bill()
        if held is None:
            return
        client_code, record_hash = held.client_code, held.record_hash
        notes = held.reason_text.replace("; ", NOTE_SEPARATOR)

        def save(changes: dict[str, str], items: list[dict[str, str]]) -> None:
            exception_review.release_exception(self.period, client_code, record_hash, changes, self.operator, items)

        if BillEditDialog(held.bill, self.language, save, self, notes=notes, held=True).exec() == QDialog.DialogCode.Accepted:
            self.changed = True
            QMessageBox.information(self, self.windowTitle(), text("released", self.language))
            self._reload()

    def _move(self) -> None:
        held = self._selected_bill()
        if held is None:
            return
        targets = [(code, gstin) for code, gstin in exception_review.move_targets(self.period) if code != held.client_code]
        if not targets:
            QMessageBox.information(self, self.windowTitle(), text("move_no_clients", self.language))
            return

        labels = [f"{code} - {gstin}" for code, gstin in targets]
        suggested = exception_review.suggest_target(self.period, held)
        start = next((i for i, (code, _) in enumerate(targets) if code == suggested), 0)
        label, accepted = QInputDialog.getItem(
            self, text("move_to_client", self.language), text("choose_client_label", self.language), labels, start, False
        )
        if not accepted:
            return
        target_code, target_gstin = targets[labels.index(label)]

        matches = [
            text(f"move_match_{role}", self.language, target=target_code)
            for role, gstin in (("buyer", held.bill.buyer_gstin), ("seller", held.bill.seller_gstin))
            if gstin.upper() == target_gstin
        ]
        question = text(
            "move_confirm", self.language, invoice=held.bill.invoice_no or "-", source=held.client_code,
            target=target_code, gstin=target_gstin, match=" ".join(matches) or text("move_no_match", self.language),
        )
        if QMessageBox.question(self, text("move_to_client", self.language), question) != QMessageBox.StandardButton.Yes:
            return
        try:
            result = exception_review.move_exception(
                self.period, held.client_code, held.record_hash, target_code, self.operator
            )
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, text("action_error_title", self.language), str(exc))
            return

        self.changed = True
        if result.released:
            message = text("move_done_review", self.language, target=target_code)
        else:
            message = text("move_done_held", self.language, target=target_code, reasons="\n".join(result.reasons))
        QMessageBox.information(self, text("move_to_client", self.language), message)
        self._reload()

    def _ask_reason(self) -> str | None:
        reason, accepted = QInputDialog.getText(
            self, text("discard", self.language), text("discard_prompt", self.language) + "\n\n" + text("discard_note", self.language)
        )
        return reason if accepted else None

    def _discard_bill(self) -> None:
        held = self._selected_bill()
        reason = self._ask_reason() if held else None
        if held is None or reason is None:
            return
        try:
            exception_review.discard_exception(self.period, held.client_code, held.record_hash, reason, self.operator)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, text("action_error_title", self.language), str(exc))
            return
        self._reload()

    # ----- failed files -----
    def _discard_file(self) -> None:
        failed = self._selected_file()
        reason = self._ask_reason() if failed else None
        if failed is None or reason is None:
            return
        try:
            exception_review.discard_failed_file(
                self.period, failed["client_code"], failed["source_file"], reason, self.operator
            )
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, text("action_error_title", self.language), str(exc))
            return
        self._reload()

    def _retry(self) -> None:
        self.retry_requested = True
        self.accept()
