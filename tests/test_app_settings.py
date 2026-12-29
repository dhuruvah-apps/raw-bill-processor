"""The settings store: defaults, saving only what differs, validation and reset."""
from __future__ import annotations

import json
from datetime import date
from typing import TYPE_CHECKING

import pytest

from gst_auto.core import app_settings as s

if TYPE_CHECKING:
    from pathlib import Path


def test_every_setting_has_a_default_that_is_acceptable_to_its_own_rules() -> None:
    keys = [setting.key for setting in s.SETTINGS]

    assert len(keys) == len(set(keys))  # no key twice
    assert {setting.group for setting in s.SETTINGS} == set(s.GROUPS)
    for setting in s.SETTINGS:
        assert s.clean(setting, setting.default) == setting.default, setting.key


def test_the_defaults_are_what_the_program_did_before_there_were_settings(isolated_settings: Path) -> None:
    isolated_settings.unlink()

    assert (s.number("bill_total_tolerance"), s.number("quantity_check_from"), s.number("gstr1_money_tolerance")) == (1.5, 50000.0, 1.0)
    assert (s.integer("notice_urgent_days"), s.integer("log_retention_days"), s.number("ai_delay_seconds")) == (7, 30, 6.0)
    assert s.numbers("gst_rates")[-1] == 40.0 and 0.1 in s.numbers("gst_rates")
    assert s.pairs("notice_sla_days")["DRC-01A"] == 15
    assert ("cake", "1905", 5.0) in s.hints("item_gst_hints") and len(s.hints("item_gst_hints")) == 14
    assert "33" in s.codes("qrmp_first_group_states") and s.text("ai_model") == "gemini-3.5-flash-lite"


def test_only_a_value_that_differs_from_the_default_is_written_and_a_default_removes_it(isolated_settings: Path) -> None:
    isolated_settings.unlink()

    s.save({"bill_total_tolerance": "2", "ai_delay_seconds": 6})  # the second is the default

    assert json.loads(isolated_settings.read_text(encoding="utf-8")) == {"bill_total_tolerance": 2.0}
    assert s.number("bill_total_tolerance") == 2.0 and s.number("ai_delay_seconds") == 6.0
    s.save({"bill_total_tolerance": 1.5})  # back to the default
    assert not isolated_settings.exists()


def test_a_change_applies_at_once_and_reset_puts_back_the_defaults(isolated_settings: Path) -> None:
    s.save({"quantity_check_from": "75,000", "notice_urgent_days": 10})
    assert (s.number("quantity_check_from"), s.integer("notice_urgent_days")) == (75000.0, 10)
    assert not s.is_default("quantity_check_from")

    s.reset(["quantity_check_from"])

    assert s.number("quantity_check_from") == 50000.0 and s.integer("notice_urgent_days") == 10
    s.reset(s_key for s_key in ["notice_urgent_days", "default_period"])
    assert s.integer("notice_urgent_days") == 7 and s.text("default_period") == ""


@pytest.mark.parametrize(
    ("key", "raw", "reason"),
    [
        ("bill_total_tolerance", "lots", "must be a number"),
        ("bill_total_tolerance", -1, "must be between"),
        ("notice_urgent_days", 7.5, "must be a whole number"),
        ("notice_urgent_days", 0, "must be between"),
        ("due_day_gstr1", 31, "must be between"),
        ("ai_model", "  ", "cannot be empty"),
        ("default_period", "2026-11", "must be MM-YYYY"),
        ("gst_rates", "", "needs at least one number"),
        ("gst_rates", "5, many", "must be a number"),
        ("qrmp_first_group_states", "33, X1", "two digits"),
        ("notice_sla_days", "ASMT-10", "NAME=days"),
        ("notice_sla_days", "", "at least one entry"),
        ("notice_sla_days", "ASMT-10=0", "must be between"),
        ("item_gst_hints", [["cake", "19", 5]], "4, 6 or 8 digits"),
        ("item_gst_hints", [["cake", "1905"]], "a name, an HSN/SAC code and a GST rate"),
        ("item_gst_hints", "cake", "must be a list of rows"),
    ],
)
def test_what_is_not_acceptable_is_refused_naming_the_setting(key: str, raw: object, reason: str) -> None:
    with pytest.raises(s.SettingError, match=reason) as caught:
        s.clean(s.definition(key), raw)

    assert caught.value.key == key


def test_nothing_is_saved_when_one_value_is_wrong(isolated_settings: Path) -> None:
    before = isolated_settings.read_text(encoding="utf-8")

    with pytest.raises(s.SettingError) as caught:
        s.save({"bill_total_tolerance": 3, "due_day_gstr1": 99})

    assert caught.value.key == "due_day_gstr1"
    assert isolated_settings.read_text(encoding="utf-8") == before
    assert s.number("bill_total_tolerance") == 1.5


def test_lists_are_typed_in_the_ways_people_write_them() -> None:
    assert s.clean(s.definition("gst_rates"), "18, 5; 12\n0, 5") == [0.0, 5.0, 12.0, 18.0]
    assert s.clean(s.definition("qrmp_first_group_states"), "33, 27\n33") == ["33", "27"]
    assert s.clean(s.definition("notice_sla_days"), "asmt-10 = 30\nsummons=5") == {"ASMT-10": 30, "SUMMONS": 5}
    assert s.clean(s.definition("item_gst_hints"), [["Cake ", "1905", "5"], ["", "", ""]]) == [["cake", "1905", 5.0]]


def test_a_damaged_or_out_of_range_file_falls_back_to_the_defaults(isolated_settings: Path) -> None:
    isolated_settings.write_text("not json", encoding="utf-8")
    assert s.number("bill_total_tolerance") == 1.5

    isolated_settings.write_text(
        json.dumps({"bill_total_tolerance": 99999, "quantity_check_from": 60000, "no_such_setting": 1}), encoding="utf-8",
    )
    assert (s.number("bill_total_tolerance"), s.number("quantity_check_from")) == (1.5, 60000.0)  # the bad one is ignored


def test_the_default_period_is_the_one_saved_or_last_month(isolated_settings: Path) -> None:
    assert s.default_period() == "11-2026"  # what the tests are given
    isolated_settings.unlink()

    assert s.default_period(date(2026, 12, 29)) == "11-2026"
    assert s.default_period(date(2027, 1, 5)) == "12-2026"
    s.save({"default_period": "04-2027"})
    assert s.default_period(date(2026, 12, 29)) == "04-2027"
