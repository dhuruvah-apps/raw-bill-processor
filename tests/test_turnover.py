"""The turnover band and the HSN rules that depend on it."""
from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from gst_auto.core import hsn_rules, turnover
from gst_auto.models import HsnRules

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize(
    ("typed", "stored"),
    [
        ("", ""), ("  ", ""),
        ("Up to 1.5 crore", turnover.UP_TO_1_5), ("up to 1.5 cr", turnover.UP_TO_1_5), ("UPTO 1.5CR", turnover.UP_TO_1_5),
        ("1.5 to 5 crore", turnover.FROM_1_5_TO_5), ("1.5-5 Cr", turnover.FROM_1_5_TO_5),
        ("Above 5 crore", turnover.ABOVE_5), ("above Rs 5 cr", turnover.ABOVE_5), ("over 5 crores", turnover.ABOVE_5),
    ],
)
def test_a_band_is_recognised_however_it_is_typed(typed: str, stored: str) -> None:
    assert turnover.clean_band(typed) == stored


@pytest.mark.parametrize("typed", ["5 crore", "big", "up to 5 crore", "10"])
def test_anything_else_is_refused_and_the_choices_are_listed(typed: str) -> None:
    with pytest.raises(ValueError, match=r"Up to 1\.5 crore, 1\.5 to 5 crore, Above 5 crore"):
        turnover.clean_band(typed)
    assert turnover.stored_band(typed) == ""  # a master file holding something odd counts as not set


def test_the_fewest_hsn_digits_follow_the_band() -> None:
    assert [turnover.min_hsn_digits(band) for band in (*turnover.BANDS, "", "junk")] == [4, 4, 6, None, None]


def test_the_eight_digit_list_is_read_from_the_file(tmp_path: Path) -> None:
    listed = tmp_path / "prefixes.csv"
    listed.write_text("prefix,note\n# a comment\n2710,fuel\n 7108 ,\n2710,again\nxyz,\n,empty\n", encoding="utf-8")

    assert hsn_rules.load_eight_digit_prefixes(listed) == ("2710", "7108")
    assert hsn_rules.load_eight_digit_prefixes(tmp_path / "missing.csv") == ()
    listed.write_text(hsn_rules.EIGHT_DIGIT_HEADER + "\n", encoding="utf-8")  # the file as it is created: empty
    assert hsn_rules.load_eight_digit_prefixes(listed) == ()


@pytest.mark.parametrize(
    ("hsn", "rules", "ok"),
    [
        ("8471", HsnRules(min_digits=4), True), ("847130", HsnRules(min_digits=4), True),
        ("84713010", HsnRules(min_digits=6), True),  # more digits are always fine
        ("8471", HsnRules(min_digits=6), False), ("998311", HsnRules(min_digits=6), True), ("9983", HsnRules(min_digits=6), False),
        ("8471", HsnRules(), True),  # no band: no rule here (the client cannot be frozen until it is set)
        ("271012", HsnRules(min_digits=4, eight_digit_prefixes=("2710",)), False),
        ("27101211", HsnRules(min_digits=4, eight_digit_prefixes=("2710",)), True),
        ("8471", HsnRules(min_digits=4, eight_digit_prefixes=("2710",)), True),
        ("8471", HsnRules(known_codes=frozenset({"8471"})), True), ("8472", HsnRules(known_codes=frozenset({"8471"})), False),
    ],
)
def test_the_hsn_rules(hsn: str, rules: HsnRules, ok: bool) -> None:
    assert (hsn_rules.hsn_problem(hsn, rules) == "") is ok


def test_the_reason_names_the_code_and_the_rule() -> None:
    assert "needs at least 6" in hsn_rules.hsn_problem("8471", HsnRules(min_digits=6))
    assert "must have 8 digits" in hsn_rules.hsn_problem("2710", HsnRules(eight_digit_prefixes=("2710",)))
    assert "not on the GST portal's HSN/SAC list" in hsn_rules.hsn_problem("1", HsnRules(known_codes=frozenset()))


def test_the_portals_lists_are_read_once_and_again_when_a_file_changes(tmp_path: Path) -> None:
    hsn_file, sac_file = tmp_path / "hsn_master.json", tmp_path / "sac_master.json"
    hsn_file.write_text('[{"HSN_CD": "01", "HSN_Description": "LIVE"}, {"HSN_CD": "8471"}]', encoding="utf-8")
    assert hsn_rules.load_known_codes(hsn_file, sac_file) is None  # one list is missing: codes are not checked

    sac_file.write_text('[{"SAC_CD": 9954}, {"SAC_CD": 995411}]', encoding="utf-8")
    assert hsn_rules.load_known_codes(hsn_file, sac_file) == frozenset({"01", "8471", "9954", "995411"})
    hsn_file.write_text('[{"HSN_CD": "1905"}, "junk", {"nothing": 1}]', encoding="utf-8")  # changed, with odd entries
    assert hsn_rules.load_known_codes(hsn_file, sac_file) == frozenset({"1905", "9954", "995411"})
    hsn_file.write_text("not json", encoding="utf-8")
    assert hsn_rules.load_known_codes(hsn_file, sac_file) is None  # unreadable: not checked, not blocked


def test_the_rules_of_a_band_put_together_what_the_files_hold(tmp_path: Path) -> None:
    prefixes = tmp_path / "p.csv"
    prefixes.write_text("prefix,note\n2710,fuel\n", encoding="utf-8")

    small = hsn_rules.rules_for_band(turnover.UP_TO_1_5, prefixes, tmp_path / "h.json", tmp_path / "s.json")
    large = hsn_rules.rules_for_band(turnover.ABOVE_5, prefixes, tmp_path / "h.json", tmp_path / "s.json")
    unset = hsn_rules.rules_for_band("", prefixes, tmp_path / "h.json", tmp_path / "s.json")

    assert (small.min_digits, small.b2c_optional, small.eight_digit_prefixes, small.known_codes) == (4, True, ("2710",), None)
    assert (large.min_digits, large.b2c_optional) == (6, False)
    assert (unset.min_digits, unset.b2c_optional) == (None, False)


def test_late_fee_caps_follow_the_band_and_nil_returns() -> None:
    assert [turnover.late_fee_cap(band, is_nil=False) for band in (*turnover.BANDS, "")] == [2000.0, 5000.0, 10000.0, 5000.0]
    assert [turnover.late_fee_cap(band, is_nil=True) for band in (*turnover.BANDS, "")] == [500.0] * 4
    assert [turnover.b2c_hsn_optional(band) for band in (*turnover.BANDS, "")] == [True, True, False, False]
