"""The Settings dialog: the secrets, language and theme (saved to .env) and tabs of values that tune the checks, the
timing and the statutory figures (saved to data/app_settings.json, see ``core/app_settings``)."""
from __future__ import annotations

import os
from typing import TYPE_CHECKING, cast

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from gst_auto.core import app_settings
from gst_auto.ui.theme import THEME_VARIABLE, THEMES, configured_theme
from gst_auto.ui.translations import text

if TYPE_CHECKING:
    from collections.abc import Callable

    from gst_auto.models import Setting

SETTINGS_FIELDS = [
    # (env key, text key, hide characters)
    ("GEMINI_API_KEY", "gemini_api_key", True),
    ("GMAIL_SENDER", "gmail_sender", False),
    ("GMAIL_APP_PASSWORD", "gmail_app_password", True),
    ("PARTNER_ALERT_EMAILS", "partner_alert_emails", False),
    ("PRACTICE_NAME", "practice_name", False),
]
TAB_GROUPS = ("reading", "checks", "timing", "statutory")  # the tabs built as a form of fields
HINT_COLUMNS = ("hint_col_word", "hint_col_code", "hint_col_rate")


class Editor:
    """One setting's input: the widget, and how to read it and to put a value in it."""

    def __init__(self, widget: QWidget, read: Callable[[], object], write: Callable[[object], None]) -> None:
        self.widget = widget
        self.read = read
        self.write = write


def _shown(setting: Setting, value: object, language: str) -> str:
    """A value as text for the 'Default: ...' note and for the list fields."""
    if setting.kind in {"numbers", "codes"}:
        return ", ".join(f"{item:g}" if isinstance(item, float) else str(item) for item in cast("list[object]", value))
    if setting.kind == "pairs":
        return ", ".join(f"{name}={days}" for name, days in cast("dict[str, int]", value).items())
    if setting.kind == "float":
        return f"{float(cast('float', value)):g}"
    return str(value) or text("settings_default_blank", language)


def _editor(setting: Setting, language: str) -> Editor:
    value = app_settings.current(setting.key)
    low = setting.minimum if setting.minimum is not None else 0
    high = setting.maximum if setting.maximum is not None else 1_000_000_000
    if setting.kind == "int":
        spin = QSpinBox()
        spin.setRange(int(low), int(high))
        spin.setValue(int(cast("int", value)))
        return Editor(spin, spin.value, lambda new: spin.setValue(int(cast("int", new))))
    if setting.kind == "float":
        double = QDoubleSpinBox()
        double.setDecimals(2)
        double.setRange(float(low), float(high))
        double.setSingleStep(0.1)
        double.setValue(float(cast("float", value)))
        return Editor(double, double.value, lambda new: double.setValue(float(cast("float", new))))
    if setting.kind == "pairs":
        box = QPlainTextEdit()
        box.setFixedHeight(120)
        box.setPlaceholderText(text("settings_pairs_hint", language))
        box.setPlainText("\n".join(f"{name}={days}" for name, days in cast("dict[str, int]", value).items()))
        return Editor(
            box, box.toPlainText,
            lambda new: box.setPlainText("\n".join(f"{name}={days}" for name, days in cast("dict[str, int]", new).items())),
        )
    line = QLineEdit(_shown(setting, value, language) if setting.kind != "text" else str(value))
    if setting.key == "default_period":
        line.setPlaceholderText(text("settings_period_hint", language))
    kind = setting.kind
    return Editor(
        line, line.text,
        lambda new: line.setText(str(new) if kind == "text" else _shown(setting, new, language)),
    )


class SettingsDialog(QDialog):
    def __init__(self, language: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.language = language
        self.setWindowTitle(text("settings_title", language))
        self.setMinimumSize(680, 520)
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)

        self.inputs: dict[str, QLineEdit] = {}
        self.editors: dict[str, Editor] = {}
        self.group_tabs: dict[str, int] = {}
        self.hint_table = QTableWidget(0, len(HINT_COLUMNS))
        self.tabs.addTab(self._general_tab(), text("settings_tab_general", language))
        for group in TAB_GROUPS:
            self.group_tabs[group] = self.tabs.addTab(self._group_tab(group), text(f"settings_tab_{group}", language))
        self.group_tabs["hints"] = self.tabs.addTab(self._hints_tab(), text("settings_tab_hints", language))

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(text("save", language))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(text("cancel", language))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    # ---------- the tabs ----------
    def _general_tab(self) -> QWidget:
        language = self.language
        page = QWidget()
        layout = QVBoxLayout(page)
        form = QFormLayout()
        for key, text_key, hidden in SETTINGS_FIELDS:
            field = QLineEdit(os.environ.get(key, ""))
            if hidden:
                field.setEchoMode(QLineEdit.EchoMode.Password)
            self.inputs[key] = field
            form.addRow(text(text_key, language), field)
        self.language_combo = QComboBox()
        self.language_combo.addItem("English", "en")
        self.language_combo.addItem("தமிழ்", "ta")
        self.language_combo.setCurrentIndex(0 if language == "en" else 1)
        form.addRow(text("language", language), self.language_combo)
        self.theme_combo = QComboBox()
        for theme in THEMES:
            self.theme_combo.addItem(text(f"theme_{theme}", language), theme)
        self.theme_combo.setCurrentIndex(self.theme_combo.findData(configured_theme()))
        form.addRow(text("theme", language), self.theme_combo)
        layout.addLayout(form)
        hint = QLabel(text("settings_hint", language))
        hint.setWordWrap(True)
        layout.addWidget(hint)
        layout.addStretch()
        return page

    def _group_tab(self, group: str) -> QWidget:
        language = self.language
        page = QWidget()
        layout = QVBoxLayout(page)
        note = QLabel(text(f"settings_note_{group}", language))
        note.setWordWrap(True)
        layout.addWidget(note)

        form_page = QWidget()
        form = QFormLayout(form_page)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        for setting in app_settings.in_group(group):
            editor = _editor(setting, language)
            self.editors[setting.key] = editor
            cell = QWidget()
            row = QVBoxLayout(cell)
            row.setContentsMargins(0, 0, 0, 4)
            row.addWidget(editor.widget)
            default = QLabel(text("settings_default", language, value=_shown(setting, setting.default, language)))
            default.setEnabled(False)  # greyed, so it reads as a note and not as a field
            row.addWidget(default)
            label = QLabel(text(f"set_{setting.key}", language))
            label.setWordWrap(True)
            form.addRow(label, cell)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(form_page)
        layout.addWidget(scroll)

        key = "settings_reset_statutory" if group == "statutory" else "settings_reset"
        reset = QPushButton(text(key, language))
        reset.clicked.connect(lambda: self.reset_group(group))
        layout.addWidget(reset)
        return page

    def _hints_tab(self) -> QWidget:
        language = self.language
        page = QWidget()
        layout = QVBoxLayout(page)
        note = QLabel(text("settings_note_hints", language))
        note.setWordWrap(True)
        layout.addWidget(note)
        self.hint_table.setHorizontalHeaderLabels([text(key, language) for key in HINT_COLUMNS])
        self.hint_table.horizontalHeader().setStretchLastSection(True)
        self.hint_table.setColumnWidth(0, 220)
        self.hint_table.setColumnWidth(1, 130)
        self.hint_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._fill_hints(app_settings.hints("item_gst_hints"))
        layout.addWidget(self.hint_table)

        buttons = QHBoxLayout()
        add = QPushButton(text("hint_add", language))
        add.clicked.connect(lambda: self._add_hint_row("", "", ""))
        remove = QPushButton(text("hint_remove", language))
        remove.clicked.connect(self._remove_hint_row)
        reset = QPushButton(text("settings_reset", language))
        reset.clicked.connect(lambda: self.reset_group("hints"))
        for button in (add, remove):
            buttons.addWidget(button)
        buttons.addStretch()
        buttons.addWidget(reset)
        layout.addLayout(buttons)
        return page

    # ---------- the item hints table ----------
    def _add_hint_row(self, word: str, code: str, rate: str) -> None:
        row = self.hint_table.rowCount()
        self.hint_table.insertRow(row)
        for column, value in enumerate((word, code, rate)):
            self.hint_table.setItem(row, column, QTableWidgetItem(value))

    def _fill_hints(self, rows: list[tuple[str, str, float]]) -> None:
        self.hint_table.setRowCount(0)
        for word, code, rate in rows:
            self._add_hint_row(word, code, f"{rate:g}")

    def _remove_hint_row(self) -> None:
        for index in sorted({item.row() for item in self.hint_table.selectedItems()}, reverse=True):
            self.hint_table.removeRow(index)

    def _hint_rows(self) -> list[list[str]]:
        rows: list[list[str]] = []
        for row in range(self.hint_table.rowCount()):
            cells = [self.hint_table.item(row, column) for column in range(len(HINT_COLUMNS))]
            rows.append([cell.text() if cell else "" for cell in cells])
        return rows

    # ---------- reading and resetting ----------
    def reset_group(self, group: str) -> None:
        """Put the fields of a tab back to their defaults. Nothing is saved until Save."""
        if group == "hints":
            self._fill_hints(
                [(str(word), str(code), float(rate)) for word, code, rate in app_settings.definition("item_gst_hints").default],
            )
            return
        for setting in app_settings.in_group(group):
            self.editors[setting.key].write(setting.default)

    def app_values(self) -> dict[str, object]:
        """What the tuning tabs hold now, by setting key (not yet checked)."""
        values: dict[str, object] = {key: editor.read() for key, editor in self.editors.items()}
        values["item_gst_hints"] = self._hint_rows()
        return values

    def invalid_setting(self) -> app_settings.SettingError | None:
        """The first value that cannot be saved, or None when all are acceptable."""
        for key, value in self.app_values().items():
            try:
                app_settings.clean(app_settings.definition(key), value)
            except app_settings.SettingError as error:
                return error
        return None

    def accept(self) -> None:
        error = self.invalid_setting()
        if error is not None:
            self.tabs.setCurrentIndex(self.group_tabs[app_settings.definition(error.key).group])
            name = text(f"set_{error.key}", self.language)
            QMessageBox.warning(
                self, text("settings_invalid_title", self.language),
                text("settings_invalid", self.language, name=name, reason=error.reason),
            )
            return
        super().accept()

    def values(self) -> dict[str, str]:
        values = {key: field.text().strip() for key, field in self.inputs.items()}
        values["GST_AUTO_LANGUAGE"] = str(self.language_combo.currentData())
        values[THEME_VARIABLE] = str(self.theme_combo.currentData())
        return values
