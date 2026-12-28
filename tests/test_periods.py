"""Tests for return periods and their financial year."""
import pytest

from gst_auto.core import periods


@pytest.mark.parametrize(("period", "year"), [
    ("04-2026", "2026-27"), ("11-2026", "2026-27"), ("03-2027", "2026-27"), ("04-2027", "2027-28"),
    ("01-2030", "2029-30"),
])
def test_financial_year_runs_april_to_march(period: str, year: str) -> None:
    assert periods.financial_year(period) == year


@pytest.mark.parametrize("value", ["11-2026", "01-2030", "12-2099"])
def test_valid_periods(value: str) -> None:
    assert periods.is_period(value)


def test_a_financial_year_has_its_twelve_periods_in_order() -> None:
    assert periods.fy_periods("2026-27") == [
        "04-2026", "05-2026", "06-2026", "07-2026", "08-2026", "09-2026",
        "10-2026", "11-2026", "12-2026", "01-2027", "02-2027", "03-2027"]
    assert all(periods.financial_year(p) == "2027-28" for p in periods.fy_periods("2027-28"))


@pytest.mark.parametrize("value", ["", "13-2026", "00-2026", "1-2026", "2026-11", "11-26", "11/2026", " 11-2026"])
def test_invalid_periods(value: str) -> None:
    assert not periods.is_period(value)
