"""Dialog for correcting the details of a pending bill that were misread (GSTIN, party, invoice number, date)."""
from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from gst_auto.pipeline.bill_checks import NOTE_SEPARATOR
from gst_auto.ui.translations import text

if TYPE_CHECKING:
    from collections.abc import Callable

# (bill field, text key for its label)
EDIT_FIELDS = [
    ("counterparty_gstin", "party_gstin"),
    ("counterparty_name", "party"),
    ("invoice_no", "invoice"),
    ("invoice_date", "date"),
]


class BillEditDialog(QDialog):
    """Form with the editable details. `save` applies the change and raises ValueError if it is not valid."""

    def __init__(
        self,
        row: dict[str, str],
        language: str,
        save: Callable[[dict[str, str]], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.language = language
        self._save = save
        self.setWindowTitle(text("edit_bill_title", language))
        self.setMinimumWidth(520)

        layout = QVBoxLayout(self)
        notes = [note for note in row.get("review_notes", "").split(NOTE_SEPARATOR) if note]
        if notes:
            heading = QLabel(text("review_notes", language) + ":\n" + "\n".join(notes))
            heading.setWordWrap(True)
            heading.setStyleSheet("background: #fff4ce; border: 1px solid #e0b000; padding: 6px;")
            layout.addWidget(heading)

        form = QFormLayout()
        self.inputs: dict[str, QLineEdit] = {}
        for field, label_key in EDIT_FIELDS:
            self.inputs[field] = QLineEdit(row.get(field, ""))
            form.addRow(text(label_key, language), self.inputs[field])
        layout.addLayout(form)
        layout.addWidget(QLabel(text("edit_bill_hint", language)))

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(text("save", language))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(text("cancel", language))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self) -> dict[str, str]:
        return {field: widget.text().strip() for field, widget in self.inputs.items()}

    def accept(self) -> None:
        try:
            self._save(self.values())
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, text("edit_error_title", self.language), str(exc))
            return
        super().accept()
