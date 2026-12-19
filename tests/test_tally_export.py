"""Tests for period-level Tally Prime XML export."""
from __future__ import annotations

from typing import TYPE_CHECKING
from xml.etree import ElementTree as ET

from gst_auto.pipeline import tally_export

if TYPE_CHECKING:
    from tests.sample_clients import Workspace


def xml_text(root: ET.Element[str], path: str) -> str:
    element = root.find(path)
    assert element is not None
    assert element.text is not None
    return element.text


def test_export_tally_xml_writes_one_xml_per_client(workspace: Workspace) -> None:
    workspace.bind(tally_export)
    workspace.write_master()
    period = workspace.period_dir()
    processed = period / "02_Processed"
    processed.mkdir()
    (processed / "canonical_ready.csv").write_text(
        "record_hash,client_gstin,return_period,supply_direction,voucher_type,"
        "invoice_no,invoice_date,counterparty_gstin,counterparty_name,pos_state_code,"
        "hsn_sac,taxable_value,cgst,sgst,igst,cess,grand_total,items_json,source_file\n"
        "abc,33AABCT1234D1Z1,11-2026,PURCHASE,INV,INV-1,2026-11-05,"
        "27AAPFU0939F1ZV,Vendor,27,9983,1000,0,0,180,0,1180,"
        "\"[{\"\"item_description\"\":\"\"Consulting\"\",\"\"hsn_sac\"\":\"\"9983\"\",\"\"taxable_value\"\":1000}]\",purchase.png\n",
        encoding="utf-8",
    )
    (processed / "bill_approval_queue.csv").write_text(
        "record_hash,approval_status\nabc,APPROVED\n",
        encoding="utf-8",
    )

    paths = tally_export.export_tally_xml("11-2026")

    assert paths == [processed / "tally_import_11-2026.xml"]
    root = ET.parse(paths[0]).getroot()
    assert xml_text(root, ".//SVCURRENTCOMPANY") == "Demo Engineering Pvt Ltd"
    assert xml_text(root, ".//VOUCHERNUMBER") == "INV-1"


def test_export_tally_xml_excludes_pending_and_rejected(workspace: Workspace) -> None:
    workspace.bind(tally_export)
    workspace.write_master()
    processed = workspace.period_dir() / "02_Processed"
    processed.mkdir()
    (processed / "canonical_ready.csv").write_text(
        "record_hash,client_gstin,return_period,supply_direction,voucher_type,"
        "invoice_no,invoice_date,counterparty_gstin,counterparty_name,pos_state_code,"
        "hsn_sac,taxable_value,cgst,sgst,igst,cess,grand_total,items_json,source_file\n"
        "approved,33AABCT1234D1Z1,11-2026,PURCHASE,INV,A,2026-11-05,"
        "27AAPFU0939F1ZV,Vendor,27,9983,1000,0,0,180,0,1180,[],a.png\n"
        "pending,33AABCT1234D1Z1,11-2026,PURCHASE,INV,B,2026-11-05,"
        "27AAPFU0939F1ZV,Vendor,27,9983,1000,0,0,180,0,1180,[],b.png\n"
        "rejected,33AABCT1234D1Z1,11-2026,PURCHASE,INV,C,2026-11-05,"
        "27AAPFU0939F1ZV,Vendor,27,9983,1000,0,0,180,0,1180,[],c.png\n",
        encoding="utf-8",
    )
    (processed / "bill_approval_queue.csv").write_text(
        "record_hash,approval_status\n"
        "approved,APPROVED\n"
        "pending,PENDING\n"
        "rejected,REJECTED\n",
        encoding="utf-8",
    )

    paths = tally_export.export_tally_xml("11-2026")

    root = ET.parse(paths[0]).getroot()
    assert xml_text(root, ".//VOUCHERNUMBER") == "A"
    assert root.findall(".//VOUCHERNUMBER") == [root.find(".//VOUCHERNUMBER")]


def test_export_tally_xml_removes_stale_xml_when_no_bill_is_approved(
    workspace: Workspace,
) -> None:
    workspace.bind(tally_export)
    workspace.write_master()
    processed = workspace.period_dir() / "02_Processed"
    processed.mkdir()
    (processed / "canonical_ready.csv").write_text(
        "record_hash,client_gstin,return_period,supply_direction,voucher_type,"
        "invoice_no,invoice_date,counterparty_gstin,counterparty_name,pos_state_code,"
        "hsn_sac,taxable_value,cgst,sgst,igst,cess,grand_total,items_json,source_file\n"
        "pending,33AABCT1234D1Z1,11-2026,PURCHASE,INV,A,2026-11-05,"
        "27AAPFU0939F1ZV,Vendor,27,9983,1000,0,0,180,0,1180,[],a.png\n",
        encoding="utf-8",
    )
    output = processed / "tally_import_11-2026.xml"
    output.write_text("<old/>", encoding="utf-8")
    (processed / "bill_approval_queue.csv").write_text(
        "record_hash,approval_status\npending,PENDING\n",
        encoding="utf-8",
    )

    assert tally_export.export_tally_xml("11-2026") == []
    assert not output.exists()


def test_financial_year_for_period() -> None:
    assert tally_export.financial_year("11-2026") == "2026-27"
    assert tally_export.financial_year("03-2027") == "2026-27"
