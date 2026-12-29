"""Tests for the GSTR-1 JSON: its structure (checked against a reference file), the rules, and what is refused."""
from __future__ import annotations

import json

import pandas as pd
import pytest

from gst_auto.models import Gstr1Doc, Gstr1Line, HsnRules
from gst_auto.pipeline import gstr1_payload as gp

CLIENT = "33AABCU9603R1ZM"  # state 33
BUYER = "29AABCT1332L1Z2"  # registered buyer in state 29
PERIOD = "12-2026"
COLUMNS = [
    "voucher_type", "invoice_no", "invoice_date", "counterparty_gstin", "pos_state_code", "hsn_sac", "taxable_value",
    "cgst", "sgst", "igst", "cess", "grand_total", "items_json", "original_invoice_no", "against_b2cl",
]


def item(hsn: str = "847130", quantity: float = 1, unit: str = "NOS", rate: float = 18, taxable: float = 1000.0) -> dict[str, object]:
    return {"item_description": "Goods", "hsn_sac": hsn, "quantity": quantity, "unit": unit, "tax_rate": rate, "taxable_value": taxable}


def row(number: str = "INV/26-27/001", **overrides: object) -> dict[str, object]:
    """An inter-state sale of 1,000 plus 180 IGST to the registered buyer."""
    values: dict[str, object] = {
        "voucher_type": "INV", "invoice_no": number, "invoice_date": "2026-12-15", "counterparty_gstin": BUYER,
        "pos_state_code": "29", "hsn_sac": "847130", "taxable_value": 1000.0, "cgst": 0.0, "sgst": 0.0, "igst": 180.0,
        "cess": 0.0, "grand_total": 1180.0, "items_json": "",
    }
    values.update(overrides)
    return values


def intra(number: str = "INV/26-27/002", **overrides: object) -> dict[str, object]:
    """A small intra-state sale to an unregistered buyer: 1,000 plus 90 + 90."""
    defaults: dict[str, object] = {"counterparty_gstin": "", "pos_state_code": "33", "cgst": 90.0, "sgst": 90.0, "igst": 0.0}
    return row(number, **(defaults | overrides))


def build(*rows: dict[str, object], gaps_cancelled: bool = False) -> tuple[gp.Gstr1Payload, gp.Gstr1Totals]:
    return gp.build_gstr1_payload(CLIENT, PERIOD, pd.DataFrame(list(rows), columns=COLUMNS), gaps_cancelled=gaps_cancelled)


def items_json(*items: dict[str, object]) -> str:
    return json.dumps(list(items))


# ---------- the structure of the reference file ----------
def test_the_payload_has_the_structure_of_the_reference_file() -> None:
    payload, totals = build(
        row("INV/26-27/001", taxable_value=10000.0, igst=1800.0, grand_total=11800.0,
            items_json=items_json(item(quantity=5, taxable=10000.0))),
        row("CN/26-27/001", voucher_type="CRN", invoice_date="2026-12-22", taxable_value=2000.0, igst=360.0,
            grand_total=2360.0, items_json=items_json(item(quantity=1, taxable=2000.0))),
        intra("INV/26-27/002", invoice_date="2026-12-18", hsn_sac="851713", taxable_value=5000.0, cgst=450.0, sgst=450.0,
              grand_total=5900.0, items_json=items_json(item("851713", 1, taxable=5000.0))),
    )

    assert payload == {
        "gstin": CLIENT, "fp": "122026", "version": "GST3.2.5", "hash": "hash",
        "b2b": [{"ctin": BUYER, "inv": [{
            "inum": "INV/26-27/001", "idt": "15-12-2026", "val": 11800.0, "pos": "29", "rchrg": "N", "inv_typ": "R",
            "itms": [{"num": 1801, "itm_det": {"txval": 10000.0, "rt": 18, "iamt": 1800.0, "camt": 0.0, "samt": 0.0, "csamt": 0.0}}],
        }]}],
        "b2cl": [],
        "b2cs": [{"sply_ty": "INTRA", "rt": 18, "typ": "OE", "pos": "33", "txval": 5000.0, "camt": 450.0, "samt": 450.0, "csamt": 0.0}],
        "cdnr": [{"ctin": BUYER, "nt": [{
            "ntty": "C", "nt_num": "CN/26-27/001", "nt_dt": "22-12-2026", "val": 2360.0, "pos": "29", "rchrg": "N",
            "inv_typ": "R",
            "itms": [{"num": 1801, "itm_det": {"txval": 2000.0, "rt": 18, "iamt": 360.0, "camt": 0.0, "samt": 0.0, "csamt": 0.0}}],
        }]}],
        "cdnur": [],
        "hsn": {  # the credit note is netted: 5 - 1 = 4 units, 10,000 - 2,000 = 8,000
            "hsn_b2b": [{"num": 1, "hsn_sc": "847130", "uqc": "NOS", "qty": 4, "rt": 18, "txval": 8000.0, "iamt": 1440.0,
                         "camt": 0.0, "samt": 0.0, "csamt": 0.0}],
            "hsn_b2c": [{"num": 1, "hsn_sc": "851713", "uqc": "NOS", "qty": 1, "rt": 18, "txval": 5000.0, "iamt": 0.0,
                         "camt": 450.0, "samt": 450.0, "csamt": 0.0}],
        },
        "doc_issue": {"doc_det": [
            {"doc_num": 1, "docs": [{"num": 1, "from": "INV/26-27/001", "to": "INV/26-27/002", "totnum": 2, "cancel": 0, "net_issue": 2}]},
            {"doc_num": 5, "docs": [{"num": 1, "from": "CN/26-27/001", "to": "CN/26-27/001", "totnum": 1, "cancel": 0, "net_issue": 1}]},
        ]},
    }
    assert (totals["net_taxable"], totals["net_igst"], totals["net_cgst"], totals["net_sgst"]) == (13000.0, 1440.0, 450.0, 450.0)
    assert (totals["b2b_invoices"], totals["cdnr_notes"], totals["b2cs_buckets"], totals["hsn_rows"]) == (1, 1, 1, 2)
    assert totals["assumed_unit_lines"] == 0


def test_a_large_inter_state_sale_to_an_unregistered_buyer_has_no_cgst_or_sgst_fields() -> None:
    payload, _ = build(row("INV/26-27/003", counterparty_gstin="", pos_state_code="27", taxable_value=117000.0, igst=14040.0,
                           grand_total=131040.0, invoice_date="2026-12-18"))

    assert payload["b2cl"] == [{"pos": "27", "inv": [{
        "inum": "INV/26-27/003", "idt": "18-12-2026", "val": 131040.0, "inv_typ": "R",
        "itms": [{"num": 1201, "itm_det": {"txval": 117000.0, "rt": 12, "iamt": 14040.0, "csamt": 0.0}}],
    }]}]
    assert payload["b2cs"] == []


def test_a_sale_of_exactly_one_lakh_is_b2c_small_with_igst_only() -> None:
    payload, _ = build(row(counterparty_gstin="", pos_state_code="27", taxable_value=89285.71, igst=10714.29, grand_total=100000.0))

    assert payload["b2cl"] == []
    assert payload["b2cs"] == [{"sply_ty": "INTER", "rt": 12, "typ": "OE", "pos": "27", "txval": 89285.71, "iamt": 10714.29, "csamt": 0.0}]


def test_a_credit_note_to_an_unregistered_buyer_reduces_b2cs_when_small() -> None:
    payload, _ = build(intra("A-1"), intra("CN-1", voucher_type="CRN", taxable_value=400.0, cgst=36.0, sgst=36.0, grand_total=472.0))

    assert payload["b2cs"] == [
        {"sply_ty": "INTRA", "rt": 18, "typ": "OE", "pos": "33", "txval": 600.0, "camt": 54.0, "samt": 54.0, "csamt": 0.0}]
    assert payload["cdnur"] == []


def test_a_large_inter_state_note_to_an_unregistered_buyer_goes_to_cdnur() -> None:
    payload, _ = build(row("CN-9", voucher_type="CRN", counterparty_gstin="", pos_state_code="27", taxable_value=200000.0,
                           igst=36000.0, grand_total=236000.0))

    assert payload["cdnur"] == [{
        "typ": "B2CL", "ntty": "C", "nt_num": "CN-9", "nt_dt": "15-12-2026", "val": 236000.0, "pos": "27",
        "itms": [{"num": 1801, "itm_det": {"txval": 200000.0, "rt": 18, "iamt": 36000.0, "csamt": 0.0}}],
    }]


def small_note(number: str = "CN-1", /, **overrides: object) -> dict[str, object]:
    """A credit note of 1,180 to an unregistered buyer in another state: its own value says nothing about the invoice."""
    defaults: dict[str, object] = {"voucher_type": "CRN", "counterparty_gstin": "", "pos_state_code": "27"}
    return row(number, **(defaults | overrides))


def test_a_note_to_an_unregistered_buyer_in_another_state_must_be_placed_before_it_is_reported() -> None:
    with pytest.raises(gp.UnplacedNoteError, match=r"CN-1: it is not known whether the invoice this credit note") as caught:
        build(small_note())

    assert caught.value.notes == [("CRN", "CN-1")]
    assert "the note names no invoice" in str(caught.value)
    with pytest.raises(gp.UnplacedNoteError, match="DN-1"):  # a debit note can exceed its invoice, so its value proves nothing
        build(small_note("DN-1", voucher_type="DBN", taxable_value=200000.0, igst=36000.0, grand_total=236000.0))


def test_the_operators_answer_places_a_note_in_cdnur_or_in_b2cs() -> None:
    yes, _ = build(small_note(against_b2cl="Y"))
    no, _ = build(small_note(against_b2cl="N"))

    assert [note["nt_num"] for note in yes["cdnur"]] == ["CN-1"] and yes["b2cs"] == []
    assert no["cdnur"] == [] and no["b2cs"][0]["sply_ty"] == "INTER" and no["b2cs"][0]["txval"] == -1000.0


def test_the_invoice_a_note_names_is_looked_up_in_the_clients_earlier_bills() -> None:
    calls: list[int] = []

    def earlier() -> dict[str, bool]:
        calls.append(1)
        return {gp.invoice_key("INV/26-27/009"): True, gp.invoice_key("INV/26-27/010"): False}

    large, _ = gp.build_gstr1_payload(CLIENT, PERIOD, pd.DataFrame([small_note(original_invoice_no="inv 26-27 009")], columns=COLUMNS), originals=earlier)
    small, _ = gp.build_gstr1_payload(CLIENT, PERIOD, pd.DataFrame([small_note(original_invoice_no="INV/26-27/010")], columns=COLUMNS), originals=earlier)

    assert [note["nt_num"] for note in large["cdnur"]] == ["CN-1"] and small["cdnur"] == []
    assert len(calls) == 2
    build(small_note(against_b2cl="Y", original_invoice_no="INV/26-27/009"))  # an answer needs no lookup
    gp.build_gstr1_payload(CLIENT, PERIOD, pd.DataFrame([small_note(against_b2cl="N")], columns=COLUMNS), originals=earlier)
    assert len(calls) == 2


def test_an_invoice_that_is_not_in_the_earlier_bills_is_named_in_the_message() -> None:
    with pytest.raises(gp.UnplacedNoteError, match=r"INV/OLD-1\) is not in this client's bills"):
        gp.build_gstr1_payload(
            CLIENT, PERIOD, pd.DataFrame([small_note(original_invoice_no="INV/OLD-1")], columns=COLUMNS), originals=dict,
        )


def test_an_invoice_in_the_same_return_places_its_note() -> None:
    big = row("INV/26-27/050", counterparty_gstin="", pos_state_code="27", taxable_value=200000.0, igst=36000.0, grand_total=236000.0)

    payload, _ = build(big, small_note(original_invoice_no="INV/26-27/050"))

    assert [note["nt_num"] for note in payload["cdnur"]] == ["CN-1"] and len(payload["b2cl"][0]["inv"]) == 1


def test_which_invoices_were_b2cl() -> None:
    big = row("A-1", counterparty_gstin="", pos_state_code="27", taxable_value=200000.0, igst=36000.0, grand_total=236000.0)
    docs = gp.read_documents(
        pd.DataFrame([big, small_note("A-2"), row("A-3"), intra("A-4")], columns=COLUMNS), CLIENT,
    )

    assert gp.b2cl_invoices([doc for doc in docs if doc.vtype == "INV"]) == {"A1": True, "A3": False, "A4": False}
    assert gp.invoice_key("inv/26-27/009") == "INV2627009"


# the note's own place comes first, then a large credit note, then the answer, then the invoice it names
@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"pos_state_code": "33", "taxable_value": 200000.0, "cgst": 18000.0, "sgst": 18000.0, "igst": 0.0, "grand_total": 236000.0}, False),
        ({"taxable_value": 200000.0, "igst": 36000.0, "grand_total": 236000.0}, True),
        ({"against_b2cl": "N", "taxable_value": 200000.0, "igst": 36000.0, "grand_total": 236000.0}, True),  # a credit note over a lakh
        ({"against_b2cl": "N"}, False),
        ({"original_invoice_no": "X-1"}, True),
        ({}, None),
    ],
)
def test_the_order_in_which_a_note_is_placed(overrides: dict[str, object], expected: bool | None) -> None:
    doc = gp.read_documents(pd.DataFrame([small_note(**overrides)], columns=COLUMNS), CLIENT)[0]

    assert gp.note_against_b2cl(doc, {"X1": True}) is expected


def test_a_nil_return_has_empty_tables_and_no_hsn_or_documents() -> None:
    payload, totals = gp.build_gstr1_payload(CLIENT, PERIOD, pd.DataFrame(columns=COLUMNS), nil_source="NIL_CONFIRMED_BY_OPERATOR")

    assert (payload["b2b"], payload["b2cl"], payload["b2cs"], payload["cdnr"], payload["cdnur"]) == ([], [], [], [], [])
    assert payload["hsn"] == {} and payload["doc_issue"] == {"doc_det": []}
    assert (totals["nil_return"], totals["nil_source"], totals["net_taxable"]) == (True, "NIL_CONFIRMED_BY_OPERATOR", 0.0)


def test_a_large_intra_state_sale_to_an_unregistered_buyer_stays_in_b2cs() -> None:
    payload, _ = build(intra("A-1", taxable_value=200000.0, cgst=18000.0, sgst=18000.0, grand_total=236000.0))

    assert payload["b2cl"] == []  # B2C large is only for inter-state sales
    assert payload["b2cs"] == [{"sply_ty": "INTRA", "rt": 18, "typ": "OE", "pos": "33", "txval": 200000.0, "camt": 18000.0,
                                "samt": 18000.0, "csamt": 0.0}]


def test_small_unregistered_sales_are_added_up_by_supply_type_place_and_rate() -> None:
    payload, totals = build(
        intra("A-1"), intra("A-2"), row("A-3", counterparty_gstin="", pos_state_code="27"),
    )

    assert payload["b2cs"] == [
        {"sply_ty": "INTER", "rt": 18, "typ": "OE", "pos": "27", "txval": 1000.0, "iamt": 180.0, "csamt": 0.0},
        {"sply_ty": "INTRA", "rt": 18, "typ": "OE", "pos": "33", "txval": 2000.0, "camt": 180.0, "samt": 180.0, "csamt": 0.0},
    ]
    assert totals["b2cs_buckets"] == 2


def test_credit_and_debit_notes_to_a_registered_buyer_go_to_cdnr() -> None:
    payload, totals = build(row("CN-1", voucher_type="CRN"), row("DN-1", voucher_type="DBN"))

    [supplier] = payload["cdnr"]
    assert supplier["ctin"] == BUYER
    assert [(note["nt_num"], note["ntty"]) for note in supplier["nt"]] == [("CN-1", "C"), ("DN-1", "D")]
    assert payload["b2b"] == [] and totals["cdnr_notes"] == 2
    assert [doc["doc_num"] for doc in payload["doc_issue"]["doc_det"]] == [4, 5]  # debit notes 4, credit notes 5


def test_a_missing_bill_total_is_worked_out_and_the_place_of_supply_is_padded() -> None:
    payload, _ = build(row(grand_total=0.0, pos_state_code="7", hsn_sac="HSN 9983-13"))

    [invoice] = payload["b2b"][0]["inv"]
    assert (invoice["val"], invoice["pos"]) == (1180.0, "07")
    assert payload["hsn"].get("hsn_b2b", [])[0]["hsn_sc"] == "998313"  # the code is cleaned to its digits


# ---------- bills with several rates ----------
def test_each_rate_of_a_bill_is_its_own_item_and_the_header_value_is_the_total() -> None:
    payload, _ = build(row(
        "INV/26-27/010", taxable_value=12000.0, igst=1900.0, grand_total=13900.0,
        items_json=items_json(item("847130", 1, taxable=10000.0), item("610910", 10, "PCS", rate=5, taxable=2000.0)),
    ))

    [invoice] = payload["b2b"][0]["inv"]
    assert invoice["val"] == 13900.0
    assert [(i["num"], i["itm_det"]["rt"], i["itm_det"]["txval"], i["itm_det"]["iamt"]) for i in invoice["itms"]] == [
        (501, 5, 2000.0, 100.0), (1801, 18, 10000.0, 1800.0)]
    assert [(r["hsn_sc"], r["uqc"], r["qty"], r["rt"]) for r in payload["hsn"].get("hsn_b2b", [])] == [
        ("610910", "PCS", 10, 5), ("847130", "NOS", 1, 18)]


def test_line_items_that_differ_from_the_bill_by_rounding_are_fitted_to_the_bill() -> None:
    payload, _ = build(row(taxable_value=300.5, igst=54.09, grand_total=354.59,
                           items_json=items_json(item(taxable=100.17), item(taxable=100.17), item(taxable=100.16))))

    [entry] = payload["b2b"][0]["inv"][0]["itms"]
    assert (entry["itm_det"]["txval"], entry["itm_det"]["iamt"]) == (300.5, 54.09)  # exactly what the bill says


def test_line_items_that_do_not_add_up_to_the_bill_are_refused() -> None:
    with pytest.raises(gp.SalesDataError, match=r"INV/26-27/001: the line items add up to 1000\.00 taxable value"):
        build(row(taxable_value=1500.0, igst=270.0, grand_total=1770.0, items_json=items_json(item(taxable=1000.0))))


def test_a_nil_rated_line_on_a_taxed_bill_is_refused() -> None:
    with pytest.raises(gp.SalesDataError, match="a line has no GST rate"):
        build(row(items_json=items_json(item(taxable=1000.0), item(rate=0, taxable=50.0))))


# ---------- the rate of a bill without line items ----------
@pytest.mark.parametrize(
    ("taxable", "tax", "value", "expected"),
    [
        (50000.0, 9000.0, 59000.0, 18.0),
        (50000.0, 8870.0, 58870.0, None),  # 17.74%: a mix of rates, not one rate
        (400.0, 72.0, 472.0, 18.0),
        (400.0, 71.5, 471.5, 18.0),  # a small bill: within Rs 1 is rounding
        (1000.0, 180.6, 1180.6, 18.0),  # 0.06 points off on a bill above Rs 500
        (1000.0, 181.5, 1181.5, None),  # 0.15 points off
        (0.0, 0.0, 0.0, None),
    ],
)
def test_the_rate_of_a_bill_without_line_items_must_be_one_gst_rate(
    taxable: float, tax: float, value: float, expected: float | None
) -> None:
    assert gp.single_rate(taxable, tax, value) == expected


def test_a_mixed_rate_bill_without_line_items_is_refused_with_the_reason() -> None:
    with pytest.raises(gp.SalesDataError, match="the tax is not a single GST rate"):
        build(row(taxable_value=50000.0, igst=8870.0, grand_total=58870.0))


def test_a_bill_with_no_tax_is_refused_because_it_belongs_in_table_8() -> None:
    with pytest.raises(gp.SalesDataError, match="has no tax"):
        build(row(igst=0.0, grand_total=1000.0))


def test_cgst_and_sgst_must_match_on_an_intra_state_bill() -> None:
    with pytest.raises(gp.SalesDataError, match=r"CGST \(90\.00\) and SGST \(95\.00\) are not equal"):
        build(intra(sgst=95.0))


def test_a_large_b2b_invoice_without_a_quantity_or_unit_is_listed_for_a_check_and_nothing_is_blocked() -> None:
    bare = items_json({"item_description": "Goods", "hsn_sac": "847130", "tax_rate": 18, "taxable_value": 1000.0})
    full = items_json(item(hsn="847130"))
    rows = [
        row("L-1", grand_total=50000.01, items_json=bare),  # above Rs 50,000, to a registered buyer, nothing assumed away
        row("L-2", grand_total=50000.0, items_json=bare),  # not above it
        row("L-3", grand_total=90000.0, items_json=full),  # quantity and unit are there
        row("L-4", grand_total=90000.0, items_json=bare, counterparty_gstin="", pos_state_code="29"),  # an unregistered buyer
        row("L-5", grand_total=90000.0, hsn_sac="998313", items_json=items_json(item(hsn="998313", unit="", quantity=0))),  # a service
        row("L-6", grand_total=90000.0, voucher_type="CRN", items_json=bare),  # a note, not an invoice
    ]
    docs = gp.read_documents(pd.DataFrame(rows, columns=COLUMNS), CLIENT)

    assert gp.quantity_check(docs) == ["L-1"]
    payload, totals = gp.build_gstr1_payload(CLIENT, PERIOD, pd.DataFrame(rows, columns=COLUMNS))  # still reported, as before
    assert totals["assumed_unit_lines"] >= 1 and payload["b2b"]


# ---------- the financial year of a bill ----------
def build_for(period: str, *rows: dict[str, object]) -> gp.Gstr1Totals:
    return gp.build_gstr1_payload(CLIENT, period, pd.DataFrame(list(rows), columns=COLUMNS))[1]


@pytest.mark.parametrize("period", ["11-2026", "12-2026", "01-2027", "03-2027"])
def test_a_bill_of_an_earlier_financial_year_is_refused_from_the_november_period_on(period: str) -> None:
    with pytest.raises(gp.SalesDataError, match="earlier financial year"):
        build_for(period, row(invoice_date="2026-03-31"))


@pytest.mark.parametrize(("period", "date"), [("10-2026", "2026-03-31"), ("11-2026", "2026-04-01"), ("01-2027", "2026-04-01")])
def test_a_bill_of_the_same_financial_year_or_before_november_is_accepted(period: str, date: str) -> None:
    assert build_for(period, row(invoice_date=date))["net_taxable"] == 1000.0


def test_bills_dated_before_the_period_are_counted() -> None:
    docs = gp.read_documents(
        pd.DataFrame([row("A1", invoice_date="2026-10-30"), row("A2", invoice_date="2026-12-01")], columns=COLUMNS), CLIENT, PERIOD,
    )
    assert gp.earlier_dated(docs, PERIOD) == 1


# ---------- HSN digits by turnover ----------
def test_the_hsn_digits_the_turnover_needs_are_enforced_in_the_return_itself() -> None:
    def build_with(rules: HsnRules, **overrides: object) -> None:
        gp.build_gstr1_payload(CLIENT, PERIOD, pd.DataFrame([row("INV/26-27/001", **overrides)], columns=COLUMNS), rules=rules)

    short = {"hsn_sac": "8471", "items_json": items_json(item(hsn="8471"))}
    build_with(HsnRules(min_digits=4), **short)
    build_with(HsnRules(min_digits=6), hsn_sac="847130")
    with pytest.raises(gp.SalesDataError, match=r"INV/26-27/001: the HSN/SAC code 8471 has 4 digits, but this client's turnover needs at least 6"):
        build_with(HsnRules(min_digits=6), **short)
    with pytest.raises(gp.SalesDataError, match="must have 8 digits"):
        build_with(HsnRules(min_digits=4, eight_digit_prefixes=("8471",)), hsn_sac="847130")
    build_with(HsnRules(), **short)  # no band: the usual 4, 6 or 8 digits
    with pytest.raises(gp.SalesDataError, match="not on the GST portal's HSN/SAC list"):
        build_with(HsnRules(known_codes=frozenset({"847130"})), **short)
    build_with(HsnRules(known_codes=frozenset({"847130", "8471"})), **short)


def test_a_sale_to_an_unregistered_buyer_may_have_no_hsn_for_a_client_up_to_five_crore() -> None:
    nohsn = items_json(item(hsn=""))
    sale = intra("B-1", hsn_sac="", items_json=nohsn)  # unregistered buyer, no HSN anywhere
    registered = row("B-2", hsn_sac="", items_json=nohsn)

    payload, totals = gp.build_gstr1_payload(CLIENT, PERIOD, pd.DataFrame([sale], columns=COLUMNS), rules=HsnRules(b2c_optional=True))

    assert payload["hsn"] == {}  # nothing to put in Table 12
    assert payload["b2cs"][0]["txval"] == 1000.0  # but the sale is reported
    assert (totals["net_taxable"], totals["net_cgst"], totals["hsn_rows"]) == (1000.0, 90.0, 0)
    with pytest.raises(gp.SalesDataError, match="must have 4, 6 or 8 digits"):  # clients above 5 crore: no relaxation
        gp.build_gstr1_payload(CLIENT, PERIOD, pd.DataFrame([sale], columns=COLUMNS), rules=HsnRules())
    with pytest.raises(gp.SalesDataError, match="B-2: the HSN/SAC code '' must have 4, 6 or 8 digits"):  # a registered buyer
        gp.build_gstr1_payload(CLIENT, PERIOD, pd.DataFrame([registered], columns=COLUMNS), rules=HsnRules(b2c_optional=True))


def test_a_sale_with_an_hsn_is_still_in_table_12_when_the_hsn_is_optional() -> None:
    sale = intra("B-1", hsn_sac="1905", items_json=items_json(item(hsn="1905", rate=5, taxable=1000.0)), cgst=25.0, sgst=25.0, grand_total=1050.0)

    payload, _ = gp.build_gstr1_payload(CLIENT, PERIOD, pd.DataFrame([sale], columns=COLUMNS), rules=HsnRules(b2c_optional=True))

    assert [r["hsn_sc"] for r in payload["hsn"].get("hsn_b2c", [])] == ["1905"]


# ---------- document numbers and what is refused ----------
@pytest.mark.parametrize("number", ["INV 001", "INV#001", "INV/2026-27/0000001", "", "INV_1"])
def test_a_document_number_the_portal_rejects_blocks_every_kind_of_document(number: str) -> None:
    for sale in (row(number), intra(number), row(number, voucher_type="CRN"), row(number, counterparty_gstin="", pos_state_code="27")):
        with pytest.raises(gp.SalesDataError, match="not a valid document number"):
            build(sale)


def test_the_message_names_the_first_bills_and_counts_the_rest() -> None:
    with pytest.raises(gp.SalesDataError) as problem:
        build(*[row(f"BAD {n}") for n in range(8)])

    assert str(problem.value).count("not a valid document number") == gp.MAX_SHOWN
    assert str(problem.value).endswith("and 3 more")


def test_a_bad_date_hsn_or_document_type_is_refused() -> None:
    with pytest.raises(gp.SalesDataError, match="has no valid date"):
        build(row(invoice_date="05/12/2026"))
    with pytest.raises(gp.SalesDataError, match="must have 4, 6 or 8 digits"):
        build(row(hsn_sac="12"))
    with pytest.raises(gp.SalesDataError, match="not an invoice, credit note or debit note"):
        build(row(voucher_type="BOS"))


# ---------- Table 12: quantity, unit, rate ----------
@pytest.mark.parametrize(
    ("unit", "hsn", "expected"),
    [("pcs", "610910", ("PCS", False)), ("Kg.", "7208", ("KGS", False)), ("NOS", "8471", ("NOS", False)),
     ("boxes", "3004", ("BOX", False)), ("", "8471", ("OTH", True)), ("bundle of 3", "8471", ("OTH", True)),
     ("hours", "998313", ("NA", False)), ("", "9983", ("NA", False)),
     ("Mtrs", "5208", ("MTR", False)), ("sq ft", "6907", ("SQF", False)), ("pkt", "1905", ("PAC", False)),
     ("ml", "3004", ("MLT", False)), ("carton", "3004", ("CTN", False)), ("Qtl.", "1001", ("QTL", False))],
)
def test_units_become_the_gst_unit_code(unit: str, hsn: str, expected: tuple[str, bool]) -> None:
    assert gp.normalise_uqc(unit, hsn) == expected


def test_services_have_no_unit_and_no_quantity_and_goods_without_either_are_assumed() -> None:
    payload, totals = build(
        row("S-1", hsn_sac="998313"),
        row("G-1", hsn_sac="8471"),
        row("G-2", hsn_sac="8471"),
    )

    rows = {(r["hsn_sc"], r["uqc"]): r for r in payload["hsn"].get("hsn_b2b", [])}
    assert rows[("998313", "NA")]["qty"] == 0
    assert rows[("8471", "OTH")]["qty"] == 2  # one for each line that shows no quantity
    assert totals["assumed_unit_lines"] == 2


def test_rows_are_grouped_by_hsn_unit_and_rate_and_credit_notes_may_make_a_row_negative() -> None:
    payload, _ = build(
        row("INV-1", items_json=items_json(item(quantity=2, taxable=1000.0))),
        row("INV-2", items_json=items_json(item(unit="BOX", quantity=3, taxable=1000.0))),
        row("INV-3", items_json=items_json(item(rate=5, quantity=1, taxable=1000.0)), igst=50.0, grand_total=1050.0),
        row("CN-1", voucher_type="CRN", items_json=items_json(item(unit="BOX", quantity=5, taxable=1500.0)),
            taxable_value=1500.0, igst=270.0, grand_total=1770.0),
    )

    rows = [(r["uqc"], r["rt"], r["qty"], r["txval"]) for r in payload["hsn"].get("hsn_b2b", [])]
    assert rows == [("BOX", 18, -2, -500.0), ("NOS", 5, 1, 1000.0), ("NOS", 18, 2, 1000.0)]


def test_registered_and_unregistered_sales_are_in_separate_hsn_tabs() -> None:
    payload, _ = build(row("A-1"), intra("A-2"))

    assert list(payload["hsn"]) == ["hsn_b2b", "hsn_b2c"]
    assert payload["hsn"].get("hsn_b2b", [])[0]["num"] == payload["hsn"].get("hsn_b2c", [])[0]["num"] == 1  # numbered in each tab


# ---------- Table 13 ----------
def docs(*numbers: str, vtype: str = "INV") -> list[Gstr1Doc]:
    line = Gstr1Line(18.0, 1000.0, 180.0, 0.0, 0.0, 0.0, "8471", "NOS", 1.0, False)
    return [Gstr1Doc(vtype, number, "15-12-2026", "", "29", 1180.0, True, (line,)) for number in numbers]


@pytest.mark.parametrize(
    ("numbers", "first", "last", "missing"),
    [
        (["INV/26-27/001", "INV/26-27/002", "INV/26-27/004"], "INV/26-27/001", "INV/26-27/004", ("INV/26-27/003",)),
        (["INV-9", "INV-10", "INV-12"], "INV-9", "INV-12", ("INV-11",)),  # 9 comes before 10
        (["A001", "A003", "A006"], "A001", "A006", ("A002", "A004", "A005")),
        (["INV-1", "INV-2"], "INV-1", "INV-2", ()),
        (["ONLYTEXT"], "ONLYTEXT", "ONLYTEXT", ()),
    ],
)
def test_a_series_is_reported_from_its_first_to_its_last_number_with_the_numbers_that_are_missing(
    numbers: list[str], first: str, last: str, missing: tuple[str, ...]
) -> None:
    [series] = gp.series_ranges(docs(*numbers))

    assert (series.first, series.last, series.found, series.missing) == (first, last, len(numbers), missing)


def test_each_series_prefix_has_its_own_line_and_credit_notes_use_their_own_document_type() -> None:
    ranges = gp.series_ranges([*docs("INV-A-001", "INV-A-002", "INV-B-001"), *docs("CN-1", vtype="CRN"), *docs("DN-1", vtype="DBN")])

    assert [(r.doc_num, r.series, r.found) for r in ranges] == [
        (1, "INV-A-", 2), (1, "INV-B-", 1), (4, "DN-", 1), (5, "CN-", 1)]


def test_missing_numbers_are_reported_as_cancelled_only_when_the_operator_has_confirmed() -> None:
    sales = [row("INV-001"), row("INV-002"), row("INV-005")]

    unconfirmed, _ = build(*sales)
    confirmed, _ = build(*sales, gaps_cancelled=True)

    assert unconfirmed["doc_issue"]["doc_det"][0]["docs"] == [
        {"num": 1, "from": "INV-001", "to": "INV-005", "totnum": 3, "cancel": 0, "net_issue": 3}]
    assert confirmed["doc_issue"]["doc_det"][0]["docs"] == [
        {"num": 1, "from": "INV-001", "to": "INV-005", "totnum": 5, "cancel": 2, "net_issue": 3}]  # total = cancelled + net


def test_a_series_too_wide_to_search_is_not_searched() -> None:
    [series] = gp.series_ranges(docs("INV-1", "INV-9999999"))

    assert series.missing == ()


def test_amounts_never_come_out_as_negative_zero() -> None:
    payload, _ = build(intra("A-1"), intra("CN-1", voucher_type="CRN"))

    [bucket] = payload["b2cs"]
    assert json.dumps(bucket) == (
        '{"sply_ty": "INTRA", "rt": 18, "typ": "OE", "pos": "33", "txval": 0.0, "camt": 0.0, "samt": 0.0, "csamt": 0.0}')
