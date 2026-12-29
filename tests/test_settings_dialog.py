"""The tuning tabs of the Settings dialog."""
from __future__ import annotations

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox, QSpinBox

from gst_auto.core import app_settings
from gst_auto.ui import translations
from gst_auto.ui.settings_dialog import SettingsDialog


@pytest.fixture
def dialog(monkeypatch: pytest.MonkeyPatch) -> SettingsDialog:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    if QApplication.instance() is None:
        QApplication([])
    return SettingsDialog("en")


def test_every_setting_has_a_field_with_its_current_value_and_both_languages_have_a_label(dialog: SettingsDialog) -> None:
    app_settings.save({"notice_urgent_days": 9})

    fresh = SettingsDialog("en")

    assert set(fresh.app_values()) == {setting.key for setting in app_settings.SETTINGS}
    assert fresh.app_values()["notice_urgent_days"] == 9
    for setting in app_settings.SETTINGS:
        for language in ("en", "ta"):
            assert f"set_{setting.key}" in translations.LANGUAGE_TEXTS[language], setting.key


def test_saved_tuning_values_round_trip_through_the_dialog(dialog: SettingsDialog) -> None:
    urgent = dialog.editors["notice_urgent_days"].widget
    assert isinstance(urgent, QSpinBox)
    urgent.setValue(10)
    dialog.editors["gst_rates"].write([0.0, 5.0, 18.0])
    dialog.editors["notice_sla_days"].write({"ASMT-10": 21})
    dialog._fill_hints([("cake", "1905", 5.0), ("tea", "0902", 5.0)])

    app_settings.save(dialog.app_values())

    assert app_settings.integer("notice_urgent_days") == 10
    assert app_settings.numbers("gst_rates") == [0.0, 5.0, 18.0]
    assert app_settings.pairs("notice_sla_days") == {"ASMT-10": 21}
    assert app_settings.hints("item_gst_hints") == [("cake", "1905", 5.0), ("tea", "0902", 5.0)]


def test_reset_puts_a_tab_back_to_the_defaults_without_saving(dialog: SettingsDialog) -> None:
    app_settings.save({"late_fee_daily": 75.0, "due_day_gstr3b": 18})
    changed = SettingsDialog("en")
    assert changed.app_values()["late_fee_daily"] == 75.0

    changed.reset_group("statutory")

    assert changed.app_values()["late_fee_daily"] == 50.0
    assert changed.app_values()["due_day_gstr3b"] == 20
    assert app_settings.number("late_fee_daily") == 75.0  # only Save writes


def test_reset_restores_the_default_item_hints(dialog: SettingsDialog) -> None:
    dialog._fill_hints([])
    assert dialog.app_values()["item_gst_hints"] == []

    dialog.reset_group("hints")

    assert app_settings.clean(app_settings.definition("item_gst_hints"), dialog.app_values()["item_gst_hints"]) == (
        app_settings.definition("item_gst_hints").default
    )


def test_a_bad_value_stops_saving_and_names_the_setting(dialog: SettingsDialog, monkeypatch: pytest.MonkeyPatch) -> None:
    shown: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: shown.append(str(args[2])))
    dialog.editors["gst_rates"].write("5, many")

    dialog.accept()

    assert dialog.result() == 0  # not accepted
    assert shown and "GST rates in force" in shown[0]
    assert dialog.tabs.currentIndex() == dialog.group_tabs["statutory"]


def test_a_bad_item_hint_is_refused(dialog: SettingsDialog, monkeypatch: pytest.MonkeyPatch) -> None:
    shown: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: shown.append(str(args[2])))
    dialog._fill_hints([("cake", "19", 5.0)])

    dialog.accept()

    assert dialog.result() == 0
    assert shown and "Item hints" in shown[0]
    assert dialog.tabs.currentIndex() == dialog.group_tabs["hints"]


def test_a_valid_dialog_is_accepted(dialog: SettingsDialog) -> None:
    dialog.accept()

    assert dialog.result() == 1
