"""Dialog for entering the settings the app needs (saved to .env)."""
from __future__ import annotations

import os

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from gst_auto.ui.theme import THEME_VARIABLE, THEMES, configured_theme
from gst_auto.ui.translations import text

SETTINGS_FIELDS = [
    # (env key, text key, hide characters)
    ("GEMINI_API_KEY", "gemini_api_key", True),
    ("GMAIL_SENDER", "gmail_sender", False),
    ("GMAIL_APP_PASSWORD", "gmail_app_password", True),
    ("PARTNER_ALERT_EMAILS", "partner_alert_emails", False),
    ("PRACTICE_NAME", "practice_name", False),
]


class SettingsDialog(QDialog):
    def __init__(self, language: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(text("settings_title", language))
        self.setMinimumWidth(520)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.inputs: dict[str, QLineEdit] = {}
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
        layout.addWidget(QLabel(text("settings_hint", language)))

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(text("save", language))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(text("cancel", language))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self) -> dict[str, str]:
        values = {key: field.text().strip() for key, field in self.inputs.items()}
        values["GST_AUTO_LANGUAGE"] = str(self.language_combo.currentData())
        values[THEME_VARIABLE] = str(self.theme_combo.currentData())
        return values
