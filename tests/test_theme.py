"""The theme option in Settings: system, light or dark."""
from __future__ import annotations

import pytest
from PySide6.QtWidgets import QApplication, QDialog

from gst_auto.ui import main_window
from gst_auto.ui.main_window import MainWindow
from gst_auto.ui.settings_dialog import SettingsDialog
from gst_auto.ui.theme import THEME_VARIABLE, configured_theme


@pytest.mark.parametrize(
    ("saved", "expected"),
    [(None, "system"), ("", "system"), ("dark", "dark"), (" Light ", "light"), ("DARK", "dark"), ("purple", "system")],
)
def test_the_saved_theme_falls_back_to_the_system_theme(monkeypatch: pytest.MonkeyPatch, saved: str | None, expected: str) -> None:
    if saved is None:
        monkeypatch.delenv(THEME_VARIABLE, raising=False)
    else:
        monkeypatch.setenv(THEME_VARIABLE, saved)

    assert configured_theme() == expected


def test_settings_offers_the_three_themes_and_returns_the_chosen_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    monkeypatch.setenv(THEME_VARIABLE, "dark")

    dialog = SettingsDialog("en")

    assert [dialog.theme_combo.itemData(i) for i in range(dialog.theme_combo.count())] == ["system", "light", "dark"]
    assert dialog.theme_combo.currentData() == "dark"  # the saved theme is preselected
    dialog.theme_combo.setCurrentIndex(dialog.theme_combo.findData("light"))
    assert dialog.values()[THEME_VARIABLE] == "light"
    assert SettingsDialog("ta").theme_combo.itemText(0) == "கணினியைப் பின்பற்று"
    assert app is not None


def test_saving_settings_applies_the_chosen_theme_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    saved: list[dict[str, str]] = []
    applied: list[str] = []

    class ChooseLight(SettingsDialog):
        def exec(self) -> int:
            self.theme_combo.setCurrentIndex(self.theme_combo.findData("light"))
            return int(QDialog.DialogCode.Accepted)

    def save(values: dict[str, str]) -> None:
        saved.append(values)
        monkeypatch.setenv(THEME_VARIABLE, values[THEME_VARIABLE])  # what the real save does for this process

    monkeypatch.setattr(main_window, "SettingsDialog", ChooseLight)
    monkeypatch.setattr(main_window, "save_settings", save)
    monkeypatch.setattr(main_window, "apply_theme", applied.append)

    window._open_settings()

    assert saved[0][THEME_VARIABLE] == "light"
    assert applied == ["light"]
    assert app is not None
