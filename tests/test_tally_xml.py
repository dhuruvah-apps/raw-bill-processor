"""Tests for Tally Prime XML voucher generation."""
from __future__ import annotations

from xml.etree import ElementTree as ET

from gst_auto.pipeline.tally_xml import build_tally_xml


def xml_text(root: ET.Element[str], path: str) -> str:
    element = root.find(path)
    assert element is not None
    assert element.text is not None
    return element.text


def test_build_tally_xml_contains_purchase_gst_and_item_details() -> None:
    row = {
        "supply_direction": "PURCHASE",
        "invoice_no": "INV-42",
        "invoice_date": "2026-11-05",
        "counterparty_name": "Vendor Pvt Ltd",
        "counterparty_gstin": "27AAPFU0939F1ZV",
        "pos_state_code": "27",
        "hsn_sac": "9983",
        "taxable_value": "1000",
        "cgst": "0",
        "sgst": "0",
        "igst": "180",
        "cess": "0",
        "grand_total": "1180",
        "source_file": "purchase_scan.png",
        "items_json": '[{"item_description":"Consulting","hsn_sac":"9983","quantity":1,"unit":"NOS","taxable_value":1000}]',
    }

    root = ET.fromstring(build_tally_xml([row], "Demo Client"))

    assert xml_text(root, ".//SVCURRENTCOMPANY") == "Demo Client"
    assert xml_text(root, ".//VOUCHERTYPENAME") == "Purchase"
    assert xml_text(root, ".//PARTYLEDGERNAME") == "Vendor Pvt Ltd"
    assert xml_text(root, ".//PARTYGSTIN") == "27AAPFU0939F1ZV"
    assert xml_text(root, ".//PLACEOFSUPPLY") == "Maharashtra"
    assert xml_text(root, ".//HSNCODE") == "9983"
    assert xml_text(root, ".//STOCKITEMNAME") == "Consulting"
    assert xml_text(root, ".//ACCOUNTINGALLOCATIONS.LIST/LEDGERNAME") == "Purchase"
    assert {node.text for node in root.findall(".//LEDGERENTRIES.LIST/LEDGERNAME")} == {"Vendor Pvt Ltd", "IGST"}
