"""Tests for the amount arithmetic and consistency rules."""
from __future__ import annotations

import pytest

from gst_auto.models import Amounts, LineItem
from gst_auto.pipeline import bill_amounts as amounts

CLIENT = "33AABCT1234D1Z1"  # Tamil Nadu
SUPPLIER = "27AAPFU0939F1ZV"  # Maharashtra


def bill(**overrides: float) -> Amounts:
    figures = {"taxable_value": 1000.0, "cgst": 0.0, "sgst": 0.0, "igst": 180.0, "cess": 0.0, "grand_total": 1180.0}
    figures.update(overrides)
    return Amounts(**figures)


# ---------- parse_amount ----------
@pytest.mark.parametrize(("raw", "expected"), [("1,234.567", 1234.57), (" 12 ", 12.0), ("", 0.0), (None, 0.0)])
def test_parse_amount_accepts_commas_blanks_and_rounds(raw: object, expected: float) -> None:
    assert amounts.parse_amount(raw, "Amount") == expected


@pytest.mark.parametrize(("raw", "message"), [
    ("abc", "Amount must be a number"), ("nan", "must be a number"), ("inf", "must be a number"),
    ("-5", "cannot be negative"),
])
def test_parse_amount_rejects_bad_input_naming_the_field(raw: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        amounts.parse_amount(raw, "Amount")


# ---------- totals ----------
def test_amounts_are_read_from_form_text() -> None:
    assert amounts.amounts_from_text({"taxable_value": "1,000", "igst": "180", "grand_total": "1180"}) == bill(
        taxable_value=1000.0, igst=180.0, grand_total=1180.0
    )
    with pytest.raises(ValueError, match="cgst must be a number"):
        amounts.amounts_from_text({"cgst": "abc"})


def test_total_matches_within_the_rounding_allowance() -> None:
    assert amounts.total_matches(bill())
    assert amounts.total_matches(bill(grand_total=1181.4))
    assert not amounts.total_matches(bill(grand_total=1182))
    assert amounts.parts_total(bill(cess=20)) == 1200.0
    assert amounts.total_gap(bill(grand_total=1200)) == 20.0


# ---------- tax split ----------
def test_origin_is_the_clients_state_for_sales_and_the_suppliers_for_purchases() -> None:
    assert amounts.origin_state("SALES", CLIENT, SUPPLIER) == "33"
    assert amounts.origin_state("PURCHASE", CLIENT, SUPPLIER) == "27"
    assert amounts.origin_state("PURCHASE", CLIENT, "") == "33"  # supplier unknown: assume the client's state
    assert amounts.is_inter_state("27", "33")
    assert not amounts.is_inter_state("33", "33")
    assert not amounts.is_inter_state("3", "03")  # codes are zero-padded


def test_interstate_supply_needs_igst_only() -> None:
    assert amounts.tax_split_errors(bill(), "33", origin="27") == []

    wrong = amounts.tax_split_errors(bill(cgst=90, sgst=90, igst=0), "33", origin="27")
    assert len(wrong) == 2
    assert "must be IGST" in wrong[0]
    assert "IGST is needed" in wrong[1]


def test_intrastate_supply_needs_equal_cgst_and_sgst() -> None:
    intra = bill(cgst=90, sgst=90, igst=0)
    assert amounts.tax_split_errors(intra, "33", origin="33") == []

    assert "not IGST" in amounts.tax_split_errors(bill(), "33", origin="33")[0]
    assert "both CGST and SGST" in amounts.tax_split_errors(bill(cgst=180, sgst=0, igst=0), "33", origin="33")[0]
    assert "must be equal" in amounts.tax_split_errors(bill(cgst=100, sgst=80, igst=0), "33", origin="33")[0]


def test_no_tax_means_no_split_rules_and_a_bad_state_code_is_reported() -> None:
    assert amounts.tax_split_errors(bill(igst=0, cgst=0, sgst=0), "33", origin="27") == []
    assert "not a valid state code" in amounts.tax_split_errors(bill(), "55", origin="27")[0]


# ---------- line items ----------
def test_item_tax_is_split_for_the_kind_of_supply() -> None:
    assert amounts.item_tax(1000, 18, inter_state=True) == amounts.TaxSplit(igst=180.0)
    assert amounts.item_tax(1000, 18, inter_state=False) == amounts.TaxSplit(cgst=90.0, sgst=90.0)


def test_amounts_are_worked_out_from_the_items() -> None:
    items = [LineItem("A", taxable_value=600, tax_rate=18), LineItem("B", taxable_value=400, tax_rate=5)]

    inter = amounts.amounts_from_items(items, inter_state=True, cess=10)
    intra = amounts.amounts_from_items(items, inter_state=False)

    assert inter == Amounts(taxable_value=1000.0, igst=128.0, cess=10.0, grand_total=1138.0)
    assert intra == Amounts(taxable_value=1000.0, cgst=64.0, sgst=64.0, grand_total=1128.0)


def test_parse_item_validates_and_defaults_the_taxable_value() -> None:
    item = amounts.parse_item({"item_description": " Widget ", "quantity": "4", "rate": "250", "tax_rate": "18",
                               "hsn_sac": "9983"})

    assert item == LineItem("Widget", hsn_sac="9983", quantity=4.0, rate=250.0, taxable_value=1000.0, tax_rate=18.0)


@pytest.mark.parametrize(("raw", "message"), [
    ({"item_description": " "}, "needs a description"),
    ({"item_description": "A", "taxable_value": ""}, "needs a taxable value"),
    ({"item_description": "A", "taxable_value": "10", "tax_rate": "180"}, "more than 100%"),
    ({"item_description": "A", "taxable_value": "10", "hsn_sac": "12"}, "4, 6 or 8 digits"),
    ({"item_description": "A", "taxable_value": "x"}, "must be a number"),
])
def test_parse_item_rejects_bad_rows(raw: dict[str, str], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        amounts.parse_item(raw)


def test_hsn_is_blank_or_four_six_or_eight_digits() -> None:
    assert amounts.clean_hsn("") == ""
    assert amounts.clean_hsn(" 998311 ") == "998311"
    for bad in ("123", "12345", "99831A"):
        with pytest.raises(ValueError, match="digits"):
            amounts.clean_hsn(bad)
