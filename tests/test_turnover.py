"""The turnover band and the HSN rules that depend on it."""
from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from gst_auto.core import hsn_rules, turnover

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
    ("hsn", "minimum", "prefixes", "ok"),
    [
        ("8471", 4, (), True), ("847130", 4, (), True), ("84713010", 6, (), True),  # more digits are always fine
        ("8471", 6, (), False), ("998311", 6, (), True), ("9983", 6, (), False),
        ("8471", None, (), True),  # no band: no rule here (the client cannot be frozen until it is set)
        ("271012", 4, ("2710",), False), ("27101211", 4, ("2710",), True), ("8471", 4, ("2710",), True),
    ],
)
def test_the_hsn_rules(hsn: str, minimum: int | None, prefixes: tuple[str, ...], ok: bool) -> None:
    assert (hsn_rules.hsn_problem(hsn, minimum, prefixes) == "") is ok


def test_the_reason_names_the_code_and_the_rule() -> None:
    assert "needs at least 6" in hsn_rules.hsn_problem("8471", 6)
    assert "must have 8 digits" in hsn_rules.hsn_problem("2710", 4, ("2710",))
