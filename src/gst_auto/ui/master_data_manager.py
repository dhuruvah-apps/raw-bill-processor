"""Manage clients and vendors in the app: browse, search, add, edit and delete master-data records."""
from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from gst_auto.core import turnover
from gst_auto.pipeline import master_data, setup_clients
from gst_auto.ui.translations import text

if TYPE_CHECKING:
    from PySide6.QtCore import QModelIndex

    from gst_auto.models import Dataset

# These name client folders and reports, so an existing record cannot change them.
LOCKED_COLUMNS = {"gstin", "supplier_gstin", "client_code"}


class RecordDialog(QDialog):
    """Form for one client or vendor. Saves on OK and stays open when validation fails."""

    def __init__(
        self,
        dataset: Dataset,
        language: str,
        record: dict[str, str] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.dataset = dataset
        self.language = language
        self.original_key = record[dataset.key] if record else None
        self.setWindowTitle(text("record_edit" if record else "record_add", language))
        self.setMinimumWidth(480)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.inputs: dict[str, QLineEdit | QComboBox] = {}
        for column in dataset.columns:
            value = (record or {}).get(column, "")
            widget: QLineEdit | QComboBox
            if column == "filing_frequency":
                widget = QComboBox()
                widget.addItems(["Monthly", "Quarterly"])
                widget.setCurrentText(value or "Monthly")
            elif column == "turnover_band":
                widget = QComboBox()
                widget.addItems(["", *turnover.BANDS])  # blank: not set yet
                widget.setCurrentText(value)
            else:
                widget = QLineEdit(value)
                widget.setPlaceholderText(dataset.hints.get(column, ""))
                if record is not None and column in LOCKED_COLUMNS:
                    widget.setEnabled(False)
            label = text(f"col_{column}", language) + (" *" if column in dataset.required else "")
            form.addRow(label, widget)
            self.inputs[column] = widget
        layout.addLayout(form)
        if record is not None:
            hint = QLabel(text("locked_hint", language))
            hint.setWordWrap(True)
            layout.addWidget(hint)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(text("save", language))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(text("cancel", language))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self) -> dict[str, str]:
        return {
            column: widget.currentText() if isinstance(widget, QComboBox) else widget.text().strip()
            for column, widget in self.inputs.items()
        }

    def accept(self) -> None:
        try:
            master_data.save_record(self.dataset, self.values(), self.original_key)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, text("record_error_title", self.language), str(exc))
            return
        super().accept()


class ManageDialog(QDialog):
    """Searchable table of a master-data file with Add / Edit / Delete."""

    def __init__(self, dataset: Dataset, language: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.dataset = dataset
        self.language = language
        self.records: list[dict[str, str]] = []
        self.visible: list[dict[str, str]] = []
        self.setWindowTitle(text(f"manage_{dataset.name}_title", language))
        self.resize(900, 520)

        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText(text("search", language))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._apply_filter)
        top.addWidget(self.search, 1)
        self.add_button = QPushButton(text("add", language))
        self.edit_button = QPushButton(text("edit", language))
        self.delete_button = QPushButton(text("delete", language))
        for button in (self.add_button, self.edit_button, self.delete_button):
            top.addWidget(button)
        layout.addLayout(top)

        self.table = QTableWidget(0, len(dataset.columns))
        self.table.setHorizontalHeaderLabels([text(f"col_{column}", language) for column in dataset.columns])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.doubleClicked.connect(self._edit_from_click)
        layout.addWidget(self.table)

        bottom = QHBoxLayout()
        self.count_label = QLabel()
        bottom.addWidget(self.count_label, 1)
        close = QPushButton(text("close", language))
        close.clicked.connect(self.accept)
        bottom.addWidget(close)
        layout.addLayout(bottom)

        self.add_button.clicked.connect(self._add)
        self.edit_button.clicked.connect(self._edit)
        self.delete_button.clicked.connect(self._delete)
        self._reload()

    def _reload(self) -> None:
        self.records = master_data.list_records(self.dataset)
        self._apply_filter()

    def _apply_filter(self) -> None:
        needle = self.search.text().strip().lower()
        self.visible = [
            record for record in self.records if not needle or any(needle in v.lower() for v in record.values())
        ]
        self.table.setRowCount(len(self.visible))
        for row_index, record in enumerate(self.visible):
            for column_index, column in enumerate(self.dataset.columns):
                self.table.setItem(row_index, column_index, QTableWidgetItem(record.get(column, "")))
        self.table.resizeColumnsToContents()
        self.count_label.setText(
            text("manage_count", self.language, shown=len(self.visible), total=len(self.records))
        )

    def _selected(self) -> dict[str, str] | None:
        row = self.table.currentRow()
        if 0 <= row < len(self.visible):
            return self.visible[row]
        return None

    def _add(self) -> None:
        dialog = RecordDialog(self.dataset, self.language, parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._reload()
        if self.dataset is master_data.CLIENTS:
            self._create_client_folders()

    def _create_client_folders(self) -> None:
        # Intake looks for uploads inside each client's folders.
        try:
            setup_clients.generate_folders()
        except OSError as exc:
            QMessageBox.warning(
                self,
                text("record_error_title", self.language),
                text("manage_folders_error", self.language, error=exc),
            )

    def _edit_from_click(self, _index: QModelIndex) -> None:
        self._edit()

    def _edit(self) -> None:
        record = self._selected()
        if record is None:
            QMessageBox.information(self, self.windowTitle(), text("manage_select_first", self.language))
            return
        dialog = RecordDialog(self.dataset, self.language, record, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._reload()

    def _delete(self) -> None:
        record = self._selected()
        if record is None:
            QMessageBox.information(self, self.windowTitle(), text("manage_select_first", self.language))
            return
        key = record[self.dataset.key]
        name = record.get("legal_name") or record.get("supplier_name") or key
        message = text("manage_delete_confirm", self.language, name=name, identifier=key)
        if self.dataset is master_data.CLIENTS:
            message += "\n\n" + text("manage_delete_client_note", self.language)
        answer = QMessageBox.question(self, text("manage_delete_title", self.language), message)
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            master_data.delete_record(self.dataset, key)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, text("record_error_title", self.language), str(exc))
            return
        self._reload()
