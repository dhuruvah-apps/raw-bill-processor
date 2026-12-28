import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from gst_auto.pipeline import gstr1_builder as g1
from tests.sample_clients import Workspace

PERIOD = "11-2026"
FP = "112026"
GSTIN = "33AABCT1234D1Z1"
BUYER = "29AAACB1234C1Z9"


def sale(**overrides: str | float) -> dict[str, Any]:
    row = dict(
        voucher_type="INV", invoice_no="INV-001", invoice_date="2026-11-05", counterparty_gstin="",
        pos_state_code="33", hsn_sac="998313", taxable_value=1000.0, cgst=90.0, sgst=90.0,
        igst=0.0, cess=0.0, grand_total=1180.0,
    )
    row.update(overrides)
    return row


def inter_sale(**overrides: str | float) -> dict[str, Any]:
    row: dict[str, str | float] = dict(pos_state_code="27", cgst=0.0, sgst=0.0, igst=180.0)
    row.update(overrides)
    return sale(**row)


def build(*rows: dict[str, Any]) -> tuple[g1.Gstr1Payload, g1.Gstr1Totals]:
    return g1.build_gstr1_payload(GSTIN, PERIOD, pd.DataFrame(list(rows)))


# ---------- build_gstr1_payload ----------
def test_registered_invoice_goes_to_b2b() -> None:
    payload, totals = build(sale(counterparty_gstin=BUYER, pos_state_code="29", cgst=0.0, sgst=0.0, igst=180.0))

    assert payload["gstin"] == GSTIN and payload["fp"] == FP
    [supplier] = payload["b2b"]
    assert supplier["ctin"] == BUYER
    [inv] = supplier["inv"]
    assert (inv["inum"], inv["idt"], inv["val"], inv["pos"]) == ("INV-001", "05-11-2026", 1180.0, "29")
    assert inv["itms"][0]["itm_det"]["rt"] == 18.0
    assert inv["itms"][0]["itm_det"]["iamt"] == 180.0
    assert payload["b2cs"] == [] and payload["b2cl"] == []
    assert totals["b2b_invoices"] == 1


def test_unregistered_interstate_above_threshold_is_b2cl() -> None:
    payload, totals = build(inter_sale(taxable_value=200000.0, igst=36000.0, grand_total=236000.0))

    [entry] = payload["b2cl"]
    assert entry["pos"] == "27"
    assert entry["inv"][0]["inum"] == "INV-001" and entry["inv"][0]["val"] == 236000.0
    assert payload["b2cs"] == []
    assert totals["b2cl_invoices"] == 1


def test_interstate_invoice_exactly_at_threshold_is_b2cs_not_b2cl() -> None:
    payload, totals = build(inter_sale(taxable_value=84745.76, igst=15254.24, grand_total=100000.0))

    assert payload["b2cl"] == []
    assert [(b["sply_ty"], b["pos"]) for b in payload["b2cs"]] == [("INTER", "27")]
    assert totals["b2cl_invoices"] == 0


def test_large_intrastate_unregistered_invoice_stays_b2cs() -> None:
    payload, _ = build(sale(taxable_value=500000.0, cgst=45000.0, sgst=45000.0, grand_total=590000.0))

    assert payload["b2cl"] == []
    assert payload["b2cs"][0]["sply_ty"] == "INTRA"


def test_small_unregistered_sales_aggregate_by_supply_type_pos_and_rate() -> None:
    payload, totals = build(
        sale(invoice_no="A1"),
        sale(invoice_no="A2", taxable_value=500.0, cgst=45.0, sgst=45.0, grand_total=590.0),
        inter_sale(invoice_no="A3"),
    )

    inter, intra = payload["b2cs"]
    assert (intra["sply_ty"], intra["pos"], intra["rt"], intra["typ"]) == ("INTRA", "33", 18.0, "OE")
    assert (intra["txval"], intra["camt"], intra["samt"]) == (1500.0, 135.0, 135.0)
    assert (inter["sply_ty"], inter["pos"], inter["iamt"]) == ("INTER", "27", 180.0)
    assert totals["b2cs_buckets"] == 2


def test_registered_credit_and_debit_notes_go_to_cdnr() -> None:
    payload, totals = build(
        sale(voucher_type="CRN", invoice_no="CN-1", counterparty_gstin=BUYER, pos_state_code="29", cgst=0.0, sgst=0.0, igst=180.0),
        sale(voucher_type="DBN", invoice_no="DN-1", counterparty_gstin=BUYER, pos_state_code="29", cgst=0.0, sgst=0.0, igst=180.0),
    )

    [supplier] = payload["cdnr"]
    assert supplier["ctin"] == BUYER
    assert {(n["nt_num"], n["ntty"]) for n in supplier["nt"]} == {("CN-1", "C"), ("DN-1", "D")}
    assert payload["b2b"] == []
    assert totals["cdnr_notes"] == 2


def test_small_unregistered_credit_note_reduces_b2cs() -> None:
    payload, _ = build(sale(invoice_no="A1"), sale(voucher_type="CRN", invoice_no="CN-1", taxable_value=400.0, cgst=36.0, sgst=36.0, grand_total=472.0))

    [bucket] = payload["b2cs"]
    assert (bucket["txval"], bucket["camt"], bucket["samt"]) == (600.0, 54.0, 54.0)
    assert payload["cdnur"] == []


def test_large_interstate_unregistered_credit_note_goes_to_cdnur() -> None:
    payload, _ = build(inter_sale(voucher_type="CRN", invoice_no="CN-9", taxable_value=200000.0, igst=36000.0, grand_total=236000.0))

    [note] = payload["cdnur"]
    assert (note["typ"], note["nt_num"], note["ntty"], note["pos"], note["val"]) == ("B2CL", "CN-9", "C", "27", 236000.0)
    assert payload["b2cs"] == []


def test_totals_net_off_credit_notes_and_count_documents() -> None:
    payload, totals = build(
        sale(invoice_no="INV-001"),
        sale(invoice_no="INV-002", counterparty_gstin=BUYER, pos_state_code="29", taxable_value=2000.0, cgst=0.0, sgst=0.0, igst=360.0, grand_total=2360.0),
        sale(voucher_type="CRN", invoice_no="CN-1", taxable_value=500.0, cgst=45.0, sgst=45.0, grand_total=590.0),
    )

    assert totals["nil_return"] is False
    assert totals["net_taxable"] == 2500.0
    assert (totals["net_cgst"], totals["net_sgst"], totals["net_igst"], totals["net_cess"]) == (45.0, 45.0, 360.0, 0.0)
    assert totals["hsn_rows"] == 1
    docs = {d["doc_num"]: d["docs"][0] for d in payload["doc_issue"]["doc_det"]}
    assert docs[1]["from"] == "INV-001" and docs[1]["to"] == "INV-002" and docs[1]["totnum"] == 2
    assert docs[5]["totnum"] == 1


def test_missing_grand_total_falls_back_to_component_sum_and_pos_is_padded() -> None:
    payload, _ = build(sale(counterparty_gstin=BUYER, pos_state_code="7", grand_total=0.0, hsn_sac="HSN 9983-13"))

    inv = payload["b2b"][0]["inv"][0]
    assert inv["val"] == 1180.0 and inv["pos"] == "07"
    assert payload["hsn"]["data"][0]["hsn_sc"] == "998313"


def test_empty_frame_is_a_nil_return_with_source() -> None:
    payload, totals = g1.build_gstr1_payload(GSTIN, PERIOD, pd.DataFrame(columns=g1.EMPTY_SALES_COLUMNS), nil_source="ZERO_SALES_VOUCHERS")

    assert totals["nil_return"] is True and totals["nil_source"] == "ZERO_SALES_VOUCHERS"
    assert payload["b2b"] == []
    assert payload["b2cs"] == []
    assert payload["cdnr"] == []
    assert totals["net_taxable"] == 0.0


