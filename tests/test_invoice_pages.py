"""Tests for joining per-page extraction results into one record per invoice."""
from __future__ import annotations

from typing import Any

from gst_auto.pipeline.invoice_pages import as_invoice_list, merge_pages

SELLER = "27AAPFU0939F1ZV"
OTHER_SELLER = "29AAACB1234C1Z5"


def item(name: str, taxable: float) -> dict[str, Any]:
    return {"item_description": name, "taxable_value": taxable, "tax_rate": 18}


def test_as_invoice_list_accepts_every_response_shape() -> None:
    bill = {"invoice_no": "1"}

    assert as_invoice_list({"invoices": [bill, bill]}) == [bill, bill]
    assert as_invoice_list([bill]) == [bill]
    assert as_invoice_list(bill) == [bill]  # the older single-invoice shape
    assert as_invoice_list({"invoices": []}) == []
    assert as_invoice_list({}) == []
    assert as_invoice_list(None) == []
    assert as_invoice_list({"invoices": ["junk", bill]}) == [bill]


def test_flagged_continuation_joins_items_and_takes_totals_from_the_last_page() -> None:
    page_one = [{
        "invoice_no": "A-1", "invoice_date": "2026-11-07", "seller_gstin": SELLER, "is_continuation": False,
        "items": [item("Widget", 600)], "grand_total": None, "place_of_supply_printed": False,
    }]
    page_two = [{
        "invoice_no": "", "invoice_date": "", "seller_gstin": "", "is_continuation": True,
        "items": [item("Gadget", 400)], "taxable_value": 1000, "igst": 180, "grand_total": 1180,
        "place_of_supply_printed": True,
    }]

    (invoice,) = merge_pages([page_one, page_two])

    assert invoice["invoice_no"] == "A-1"
    assert invoice["seller_gstin"] == SELLER
    assert [i["item_description"] for i in invoice["items"]] == ["Widget", "Gadget"]
    assert (invoice["taxable_value"], invoice["igst"], invoice["grand_total"]) == (1000, 180, 1180)
    assert invoice["place_of_supply_printed"] is True
    assert "is_continuation" not in invoice


def test_unflagged_page_repeating_the_same_invoice_number_is_joined() -> None:
    page_one = [{"invoice_no": "A-1", "invoice_date": "2026-11-07", "items": [item("Widget", 600)]}]
    page_two = [{"invoice_no": "a-1", "invoice_date": "", "items": [item("Gadget", 400)], "grand_total": 1180}]

    invoices = merge_pages([page_one, page_two])

    assert len(invoices) == 1
    assert len(invoices[0]["items"]) == 2


def test_same_number_from_a_different_supplier_or_date_is_kept_separate() -> None:
    first: dict[str, Any] = {"invoice_no": "1", "invoice_date": "2026-11-07", "seller_gstin": SELLER, "items": []}

    other_seller = {**first, "seller_gstin": OTHER_SELLER}
    other_date = {**first, "invoice_date": "2026-11-09"}

    assert len(merge_pages([[first], [other_seller]])) == 2
    assert len(merge_pages([[first], [other_date]])) == 2


def test_a_page_with_several_bills_stays_separate_and_only_its_first_can_continue() -> None:
    page_one: list[dict[str, Any]] = [{"invoice_no": "A-1", "items": [item("Widget", 600)]}]
    page_two: list[dict[str, Any]] = [
        {"invoice_no": "", "is_continuation": True, "items": [item("Gadget", 400)]},
        {"invoice_no": "B-1", "items": [item("Other", 50)]},
    ]

    invoices = merge_pages([page_one, page_two])

    assert [i["invoice_no"] for i in invoices] == ["A-1", "B-1"]
    assert len(invoices[0]["items"]) == 2


def test_non_bill_pages_and_a_leading_continuation_are_handled() -> None:
    orphan = {"invoice_no": "", "is_continuation": True, "items": [item("Widget", 10)]}

    invoices = merge_pages([[], [orphan], []])

    assert len(invoices) == 1
    assert "is_continuation" not in invoices[0]
    assert merge_pages([[], []]) == []


def test_a_printed_zero_total_is_kept_over_an_earlier_blank() -> None:
    first: dict[str, Any] = {"invoice_no": "A-1", "cess": None, "items": []}
    second: dict[str, Any] = {"invoice_no": "", "is_continuation": True, "cess": 0, "items": []}

    (invoice,) = merge_pages([[first], [second]])

    assert invoice["cess"] == 0
