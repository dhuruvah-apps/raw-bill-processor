"""Build Tally Prime XML voucher imports from canonical bill rows."""
from __future__ import annotations

import json
from typing import Any, cast
from xml.etree import ElementTree as ET

STATE_CODE_TO_NAME = {
    "01": "Jammu and Kashmir",
    "02": "Himachal Pradesh",
    "03": "Punjab",
    "04": "Chandigarh",
    "05": "Uttarakhand",
    "06": "Haryana",
    "07": "Delhi",
    "08": "Rajasthan",
    "09": "Uttar Pradesh",
    "10": "Bihar",
    "11": "Sikkim",
    "12": "Arunachal Pradesh",
    "13": "Nagaland",
    "14": "Manipur",
    "15": "Mizoram",
    "16": "Tripura",
    "17": "Meghalaya",
    "18": "Assam",
    "19": "West Bengal",
    "20": "Jharkhand",
    "21": "Odisha",
    "22": "Chhattisgarh",
    "23": "Madhya Pradesh",
    "24": "Gujarat",
    "25": "Daman and Diu",
    "26": "Dadra and Nagar Haveli",
    "27": "Maharashtra",
    "28": "Andhra Pradesh",
    "29": "Karnataka",
    "30": "Goa",
    "31": "Lakshadweep",
    "32": "Kerala",
    "33": "Tamil Nadu",
    "34": "Puducherry",
    "35": "Andaman and Nicobar Islands",
    "36": "Telangana",
    "37": "Andhra Pradesh",
    "38": "Ladakh",
}


def _text(row: dict[str, Any], name: str, default: str = "") -> str:
    value = row.get(name, default)
    return default if value is None else str(value).strip()


def _number(row: dict[str, Any], name: str) -> float:
    try:
        return float(row.get(name, 0) or 0)
    except (TypeError, ValueError):
        return 0.0


def _add(parent: ET.Element, tag: str, value: object) -> ET.Element:
    element = ET.SubElement(parent, tag)
    element.text = str(value)
    return element


def _gst_details(voucher: ET.Element, row: dict[str, Any]) -> None:
    details = ET.SubElement(voucher, "GSTDETAILS.LIST")
    _add(details, "APPLICABLEFROM", "20200101")
    hsn_list = ET.SubElement(details, "HSNSACDETAILS.LIST")
    _add(hsn_list, "HSNCODE", _text(row, "hsn_sac"))
    _add(hsn_list, "TAXABILITY", "Taxable")
    _add(details, "GSTIN", _text(row, "counterparty_gstin"))
    state_code = _text(row, "pos_state_code").zfill(2)
    _add(details, "STATE", STATE_CODE_TO_NAME.get(state_code, state_code))


def _inventory_entry(voucher: ET.Element, item: dict[str, Any], *, is_purchase: bool, voucher_type: str) -> None:
    entry = ET.SubElement(voucher, "ALLINVENTORYENTRIES.LIST")
    taxable = _number(item, "taxable_value")
    quantity = _number(item, "quantity") or 1.0
    unit = _text(item, "unit") or "NOS"
    rate = _number(item, "rate") or taxable / quantity
    amount = taxable if is_purchase else -taxable

    _add(entry, "STOCKITEMNAME", _text(item, "item_description") or "Bill item")
    _add(entry, "ISDEEMEDPOSITIVE", "Yes" if is_purchase else "No")
    _add(entry, "RATE", f"{rate:.2f}/{unit}")
    _add(entry, "AMOUNT", f"{amount:.2f}")
    _add(entry, "ACTUALQTY", f"{quantity:g} {unit}")
    _add(entry, "BILLEDQTY", f"{quantity:g} {unit}")

    allocation = ET.SubElement(entry, "ACCOUNTINGALLOCATIONS.LIST")
    _add(allocation, "LEDGERNAME", voucher_type)
    _add(allocation, "AMOUNT", f"{amount:.2f}")

    details = ET.SubElement(entry, "GSTDETAILS.LIST")
    hsn_list = ET.SubElement(details, "HSNSACDETAILS.LIST")
    _add(hsn_list, "HSNCODE", _text(item, "hsn_sac"))
    _add(hsn_list, "TAXABILITY", "Taxable")


def _ledger_entry(
    voucher: ET.Element,
    ledger_name: str,
    amount: float,
    *,
    positive: bool,
) -> None:
    if amount == 0:
        return
    entry = ET.SubElement(voucher, "LEDGERENTRIES.LIST")
    _add(entry, "LEDGERNAME", ledger_name)
    _add(entry, "ISDEEMEDPOSITIVE", "Yes" if positive else "No")
    _add(entry, "AMOUNT", f"{amount:.2f}")


def _voucher(row: dict[str, Any]) -> ET.Element:
    direction = _text(row, "supply_direction").upper()
    is_purchase = direction == "PURCHASE"
    voucher_type = "Purchase" if is_purchase else "Sales"
    voucher = ET.Element(
        "VOUCHER",
        {
            "VCHTYPE": voucher_type,
            "ACTION": "Create",
            "OBJVIEW": "Invoice Voucher View",
        },
    )
    invoice_date = _text(row, "invoice_date").replace("-", "")
    state_code = _text(row, "pos_state_code").zfill(2)
    state_name = STATE_CODE_TO_NAME.get(state_code, state_code)
    party_name = _text(row, "counterparty_name") or _text(row, "counterparty_gstin") or "Unknown Party"
    party_gstin = _text(row, "counterparty_gstin")
    grand_total = _number(row, "grand_total")
    taxable = _number(row, "taxable_value")

    _add(voucher, "DATE", invoice_date)
    _add(voucher, "EFFECTIVEDATE", invoice_date)
    _add(voucher, "VOUCHERTYPENAME", voucher_type)
    _add(voucher, "VOUCHERNUMBER", _text(row, "invoice_no"))
    _add(voucher, "PARTYLEDGERNAME", party_name)
    _add(voucher, "PLACEOFSUPPLY", state_name)
    _add(voucher, "PARTYGSTIN", party_gstin)
    _add(voucher, "BASICBUYERNAME", party_name)
    _add(voucher, "GSTREGISTRATIONTYPE", "Regular")
    _add(voucher, "NARRATION", f"Imported from {_text(row, 'source_file')}")
    _add(voucher, "ISINVOICE", "Yes")
    _add(voucher, "PERSISTEDVIEW", "Invoice Voucher View")
    _gst_details(voucher, row)

    party_amount = -grand_total if is_purchase else grand_total
    _ledger_entry(voucher, party_name, party_amount, positive=not is_purchase)

    tax_ledgers = {
        "CGST": _number(row, "cgst"),
        "SGST": _number(row, "sgst"),
        "IGST": _number(row, "igst"),
        "CESS": _number(row, "cess"),
    }
    for ledger_name, amount in tax_ledgers.items():
        _ledger_entry(voucher, ledger_name, amount if is_purchase else -amount, positive=is_purchase)

    items = parse_items_json(row.get("items_json"))
    if not items:
        items = [{
            "item_description": "Bill item",
            "hsn_sac": _text(row, "hsn_sac"),
            "quantity": 1,
            "unit": "NOS",
            "taxable_value": taxable,
        }]
    for item in items:
        _inventory_entry(voucher, item, is_purchase=is_purchase, voucher_type=voucher_type)
    return voucher


def build_tally_xml(rows: list[dict[str, Any]], company_name: str) -> str:
    """Return a Tally Prime voucher-import XML envelope."""
    envelope = ET.Element("ENVELOPE")
    header = ET.SubElement(envelope, "HEADER")
    _add(header, "TALLYREQUEST", "Import Data")

    body = ET.SubElement(envelope, "BODY")
    import_data = ET.SubElement(body, "IMPORTDATA")
    request_desc = ET.SubElement(import_data, "REQUESTDESC")
    _add(request_desc, "REPORTNAME", "Vouchers")
    static = ET.SubElement(request_desc, "STATICVARIABLES")
    _add(static, "SVCURRENTCOMPANY", company_name)

    request_data = ET.SubElement(import_data, "REQUESTDATA")
    for row in rows:
        message = ET.SubElement(request_data, "TALLYMESSAGE", {"UDF": "Yes"})
        message.append(_voucher(row))

    ET.indent(envelope, space="  ")
    return ET.tostring(envelope, encoding="unicode", xml_declaration=True)


def parse_items_json(value: object) -> list[dict[str, Any]]:
    if not isinstance(value, str) or not value.strip():
        return []
    try:
        parsed: object = json.loads(value)
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, list):
        return []
    return [cast("dict[str, Any]", item) for item in cast("list[object]", parsed) if isinstance(item, dict)]
