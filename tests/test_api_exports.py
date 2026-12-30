"""The exports part of the REST API: Tally voucher files."""
from collections.abc import Iterator
from xml.etree import ElementTree as ET

import pytest
from fastapi.testclient import TestClient

from gst_auto.api.app import create_app
from gst_auto.api.ratelimit import login_limiter
from gst_auto.pipeline import bill_review, exception_review, tally_export
from tests.api_helpers import sign_in, url
from tests.sample_clients import DEMO_CLIENT, SECOND_CLIENT, Workspace, held_row, write_held

PERIOD = "11-2026"
QUERY = f"?period={PERIOD}"
HEADER = (
    "record_hash,client_gstin,return_period,supply_direction,voucher_type,invoice_no,invoice_date,counterparty_gstin,"
    "counterparty_name,pos_state_code,hsn_sac,taxable_value,cgst,sgst,igst,cess,grand_total,items_json,source_file\n"
)


def bill_line(record_hash: str, invoice_no: str) -> str:
    return f"{record_hash},{DEMO_CLIENT['gstin']},{PERIOD},PURCHASE,INV,{invoice_no},2026-11-05,27AAPFU0939F1ZV,Vendor,27,9983,1000,0,0,180,0,1180,[],a.png\n"


@pytest.fixture(autouse=True)
def fresh_limiter() -> Iterator[None]:
    login_limiter.reset()
    yield
    login_limiter.reset()


@pytest.fixture
def api(workspace: Workspace) -> Iterator[TestClient]:
    for module in (tally_export, bill_review, exception_review):
        workspace.bind(module)
    workspace.write_master(DEMO_CLIENT, SECOND_CLIENT)
    with TestClient(create_app()) as client:
        yield client


def approve_bills(workspace: Workspace) -> None:
    """Two approved bills and one still pending for the demo client."""
    processed = workspace.period_dir(DEMO_CLIENT) / "02_Processed"
    processed.mkdir(parents=True, exist_ok=True)
    (processed / "canonical_ready.csv").write_text(HEADER + bill_line("a", "A-1") + bill_line("b", "A-2") + bill_line("c", "A-3"), encoding="utf-8")
    (processed / "bill_approval_queue.csv").write_text("record_hash,approval_status\na,APPROVED\nb,APPROVED\nc,PENDING\n", encoding="utf-8")


def test_the_export_writes_a_file_for_each_client_with_approved_bills(api: TestClient, workspace: Workspace) -> None:
    approve_bills(workspace)
    operator = sign_in(api, "operator")

    done = api.post(url(f"/exports/tally{QUERY}"), headers=operator).json()
    listed = api.get(url(f"/exports/tally{QUERY}"), headers=operator).json()

    expected = [{"client_code": "C999", "name": DEMO_CLIENT["legal_name"], "file_name": f"tally_import_{PERIOD}.xml", "vouchers": 2}]
    assert done == {"period": PERIOD, "files": expected, "held_left_out": 0}  # the pending bill is not exported, and C200 has none
    assert listed == expected


def test_a_clients_file_can_be_downloaded_and_is_the_vouchers(api: TestClient, workspace: Workspace) -> None:
    approve_bills(workspace)
    operator = sign_in(api, "operator")
    api.post(url(f"/exports/tally{QUERY}"), headers=operator)
    viewer = sign_in(api, "viewer")

    reply = api.get(url(f"/exports/tally/c999{QUERY}"), headers=viewer)

    assert reply.status_code == 200 and "attachment" in reply.headers["content-disposition"]
    numbers = [element.text for element in ET.fromstring(reply.content).findall(".//VOUCHERNUMBER")]
    assert numbers == ["A-1", "A-2"]
    assert api.get(url(f"/exports/tally/C200{QUERY}"), headers=viewer).status_code == 404  # no approved bills, so no file
    assert api.get(url(f"/exports/tally/NOPE{QUERY}"), headers=viewer).status_code == 404


def test_nothing_is_listed_before_an_export(api: TestClient, workspace: Workspace) -> None:
    approve_bills(workspace)
    viewer = sign_in(api, "viewer")

    assert api.get(url(f"/exports/tally{QUERY}"), headers=viewer).json() == []
    assert api.get(url(f"/exports/tally/C999{QUERY}"), headers=viewer).status_code == 404


def test_held_bills_stop_the_export_unless_the_operator_accepts_leaving_them_out(api: TestClient, workspace: Workspace) -> None:
    approve_bills(workspace)
    write_held(workspace, DEMO_CLIENT, held_row("H-1"))
    operator = sign_in(api, "operator")

    refused = api.post(url(f"/exports/tally{QUERY}"), headers=operator)
    listed = api.get(url(f"/exports/tally{QUERY}"), headers=operator).json()
    allowed = api.post(url(f"/exports/tally{QUERY}&leave_out_held=true"), headers=operator)

    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "exceptions_open" and refused.json()["detail"]["held"] == 1
    assert listed == []  # a refused export wrote nothing
    assert allowed.status_code == 200 and allowed.json()["held_left_out"] == 1 and len(allowed.json()["files"]) == 1


def test_a_new_export_removes_the_file_when_no_bill_is_approved_any_more(api: TestClient, workspace: Workspace) -> None:
    approve_bills(workspace)
    operator = sign_in(api, "operator")
    api.post(url(f"/exports/tally{QUERY}"), headers=operator)
    queue = workspace.period_dir(DEMO_CLIENT) / "02_Processed" / "bill_approval_queue.csv"
    queue.write_text("record_hash,approval_status\na,REJECTED\nb,PENDING\nc,PENDING\n", encoding="utf-8")

    again = api.post(url(f"/exports/tally{QUERY}"), headers=operator).json()

    assert again["files"] == [] and api.get(url(f"/exports/tally{QUERY}"), headers=operator).json() == []


def test_only_an_operator_can_export_and_a_bad_period_is_refused(api: TestClient) -> None:
    viewer = sign_in(api, "viewer")

    assert api.post(url(f"/exports/tally{QUERY}"), headers=viewer).status_code == 403
    assert api.get(url("/exports/tally?period=2026-11"), headers=viewer).status_code == 422
