"""Dialog for correcting a pending bill: details, amounts and line items that were misread."""
from __future__ import annotations

from dataclasses import asdict
from typing import TYPE_CHECKING

from PySide6.QtWidgets import (
    QCheckBox,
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
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from gst_auto.pipeline import bill_amounts
from gst_auto.pipeline.bill_checks import NOTE_SEPARATOR, has_guess
from gst_auto.pipeline.bill_edit import CONFIRM_GUESS
from gst_auto.ui.tones import notice_style
from gst_auto.ui.translations import text

if TYPE_CHECKING:
    from collections.abc import Callable

    from gst_auto.models import Amounts, Bill

# (bill field, text key for its label)
DETAIL_FIELDS = [
    ("counterparty_gstin", "party_gstin"),
    ("counterparty_name", "party"),
    ("invoice_no", "invoice"),
    ("invoice_date", "date"),
]
AMOUNT_FIELDS = [
    ("taxable_value", "taxable"),
    ("cgst", "cgst"),
    ("sgst", "sgst"),
    ("igst", "igst"),
    ("cess", "cess"),
    ("grand_total", "grand_total"),
    ("hsn_sac", "hsn_sac"),
    ("pos_state_code", "state"),
]
NOTE_TEXT_FIELDS = [("original_invoice_no", "note_original_invoice"), ("original_invoice_date", "note_original_date")]
NOTE_TYPES = {"CRN", "DBN"}
ITEM_COLUMNS = [
    ("item_description", "item_description"),
    ("hsn_sac", "hsn_sac"),
    ("quantity", "qty"),
    ("unit", "item_unit"),
    ("rate", "rate"),
    ("taxable_value", "taxable"),
    ("tax_rate", "item_gst_rate"),
]


def _show(value: object) -> str:
    if isinstance(value, bool) or value is None:
        return ""
    if isinstance(value, int | float):
        return f"{value:.2f}".rstrip("0").rstrip(".")
    return str(value)


class BillEditDialog(QDialog):
    """Edit form. `save(changes, items)` applies the correction and raises ValueError if it is refused.

    When the total does not equal the taxable value plus taxes, the first Save recalculates the total and
    leaves the form open for a check. If it still does not add up on a later Save, the save is refused.
    """

    def __init__(
        self,
        bill: Bill,
        language: str,
        save: Callable[[dict[str, str], list[dict[str, str]]], None],
        parent: QWidget | None = None,
        *,
        notes: str = "",
        held: bool = False,
    ) -> None:
        super().__init__(parent)
        self.bill = bill
        self._stored = bill.to_row()
        self.language = language
        self._save = save
        self._held = held
        self._total_recalculated = False
        self.setWindowTitle(text("edit_bill_title", language))
        self.resize(780, 560)

        layout = QVBoxLayout(self)
        shown_notes = [note for note in notes.split(NOTE_SEPARATOR) if note]
        if shown_notes:
            heading = QLabel(text("held_reasons" if held else "review_notes", language) + ":\n" + "\n".join(shown_notes))
            heading.setWordWrap(True)
            heading.setStyleSheet(notice_style())
            layout.addWidget(heading)
        self.guess_box: QCheckBox | None = None
        if has_guess(bill.review_notes):
            # Approval is refused until the operator has looked at the rates and codes the tool guessed
            self.guess_box = QCheckBox(text("guess_confirm", language))
            layout.addWidget(self.guess_box)

        self.inputs: dict[str, QLineEdit] = {}
        self.against_combo: QComboBox | None = None  # only for a note to an unregistered buyer
        tabs = QTabWidget()
        tabs.addTab(self._form_tab(DETAIL_FIELDS, with_direction=held, with_note=True), text("tab_details", language))
        tabs.addTab(self._form_tab(AMOUNT_FIELDS), text("tab_amounts", language))
        tabs.addTab(self._items_tab(), text("tab_items", language))
        layout.addWidget(tabs, 1)
        layout.addWidget(QLabel(text("edit_bill_hint", language)))

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(text("save", language))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(text("cancel", language))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _form_tab(
        self, fields: list[tuple[str, str]], *, with_direction: bool = False, with_note: bool = False,
    ) -> QWidget:
        tab = QWidget()
        form = QFormLayout(tab)
        if with_direction:
            # Blank when the direction could not be worked out, so the operator has to choose it.
            self.direction_combo = QComboBox()
            self.direction_combo.addItems(["", "SALES", "PURCHASE"])
            self.direction_combo.setCurrentText(self.bill.supply_direction)
            form.addRow(text("direction", self.language), self.direction_combo)
        for field, label_key in fields:
            self.inputs[field] = QLineEdit(self._stored.get(field, ""))
            form.addRow(text(label_key, self.language), self.inputs[field])
        if with_note and self.bill.voucher_type in NOTE_TYPES:
            for field, label_key in NOTE_TEXT_FIELDS:
                self.inputs[field] = QLineEdit(self._stored.get(field, ""))
                form.addRow(text(label_key, self.language), self.inputs[field])
            if not self.bill.counterparty_gstin and self.bill.supply_direction != "PURCHASE":
                # Decides whether a note to an unregistered buyer is reported in Table 9B (CDNUR) or with B2CS
                self.against_combo = QComboBox()
                for value, key in (("", "answer_unknown"), ("Y", "answer_yes"), ("N", "answer_no")):
                    self.against_combo.addItem(text(key, self.language), value)
                self.against_combo.setCurrentIndex(max(0, self.against_combo.findData(self.bill.against_b2cl)))
                form.addRow(text("note_against_b2cl", self.language), self.against_combo)
        return tab

    def _items_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        self.items_table = QTableWidget(0, len(ITEM_COLUMNS))
        self.items_table.setHorizontalHeaderLabels([text(key, self.language) for _, key in ITEM_COLUMNS])
        self.items_table.horizontalHeader().setStretchLastSection(True)
        self.items_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        layout.addWidget(self.items_table)

        for item in self.bill.items:
            values = item.to_dict()
            self._add_item_row({key: _show(values[key]) for key, _ in ITEM_COLUMNS})

        buttons = QHBoxLayout()
        add = QPushButton(text("add_item", self.language))
        add.clicked.connect(lambda: self._add_item_row({}))
        delete = QPushButton(text("delete_item", self.language))
        delete.clicked.connect(self._delete_selected_items)
        recalculate = QPushButton(text("recalc_from_items", self.language))
        recalculate.clicked.connect(self._recalculate_from_items)
        for button in (add, delete):
            buttons.addWidget(button)
        buttons.addStretch()
        buttons.addWidget(recalculate)
        layout.addLayout(buttons)
        return tab

    def _add_item_row(self, values: dict[str, str]) -> None:
        row_index = self.items_table.rowCount()
        self.items_table.insertRow(row_index)
        for column, (key, _) in enumerate(ITEM_COLUMNS):
            self.items_table.setItem(row_index, column, QTableWidgetItem(values.get(key, "")))

    def _delete_selected_items(self) -> None:
        for index in sorted({i.row() for i in self.items_table.selectedIndexes()}, reverse=True):
            self.items_table.removeRow(index)

    def values(self) -> dict[str, str]:
        values = {field: widget.text().strip() for field, widget in self.inputs.items()}
        if self._held and self.direction_combo.currentText():
            values["supply_direction"] = self.direction_combo.currentText()
        if self.against_combo is not None:
            values["against_b2cl"] = str(self.against_combo.currentData())
        if self.guess_box is not None and self.guess_box.isChecked():
            values[CONFIRM_GUESS] = "Y"
        return values

    def items(self) -> list[dict[str, str]]:
        """The line items as typed; completely empty rows are ignored."""
        items: list[dict[str, str]] = []
        for row_index in range(self.items_table.rowCount()):
            item: dict[str, str] = {}
            for column, (key, _) in enumerate(ITEM_COLUMNS):
                cell = self.items_table.item(row_index, column)
                item[key] = cell.text().strip() if cell else ""
            if any(item.values()):
                items.append(item)
        return items

    def _recalculate_from_items(self) -> None:
        """Fill the taxable value, taxes and total from the line items and their GST rates."""
        try:
            items = [bill_amounts.parse_item(item) for item in self.items()]
            origin = bill_amounts.origin_state(
                self.bill.supply_direction,
                self.bill.client_gstin,
                self.inputs["counterparty_gstin"].text(),
            )
            place = self.inputs["pos_state_code"].text().strip() or origin
            amounts = bill_amounts.amounts_from_items(
                items,
                inter_state=bill_amounts.is_inter_state(place, origin),
                cess=bill_amounts.parse_amount(self.inputs["cess"].text(), "Cess"),
            )
        except ValueError as exc:
            QMessageBox.warning(self, text("edit_error_title", self.language), str(exc))
            return
        for field, value in asdict(amounts).items():
            self.inputs[field].setText(bill_amounts.money(value))

    def _typed_amounts(self, values: dict[str, str]) -> Amounts | None:
        """The amounts as typed, or None when one is not a number (the save itself reports that)."""
        try:
            return bill_amounts.amounts_from_text(values)
        except ValueError:
            return None

    def accept(self) -> None:
        values = self.values()
        amounts = self._typed_amounts(values)
        if amounts is not None and not self._total_recalculated and not bill_amounts.total_matches(amounts):
            self._total_recalculated = True
            total = bill_amounts.money(bill_amounts.parts_total(amounts))
            self.inputs["grand_total"].setText(total)
            QMessageBox.information(
                self, text("edit_bill_title", self.language), text("edit_total_recalculated", self.language, total=total)
            )
            return
        try:
            self._save(values, self.items())
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, text("edit_error_title", self.language), str(exc))
            return
        super().accept()
