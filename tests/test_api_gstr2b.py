"""The GSTR-2B part of the REST API: upload the portal's file, reconcile, read the differences, and remind vendors."""
import io
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from openpyxl import load_workbook

from gst_auto.api.app import create_app
from gst_auto.api.ratelimit import login_limiter
from gst_auto.api.routers import gstr2b as gstr2b_router
from gst_auto.core import app_settings
from gst_auto.notify import send_vendor_reminders as vendors
from gst_auto.pipeline import gstr2b_reconciler as rec
from tests.api_helpers import jobs_of, sign_in, url
from tests.sample_clients import Workspace
from tests.test_gstr2b_reconciler import FP, GSTIN, PERIOD, V1, V2, V3, book, books_frame, inv_2b, portal_json, supplier
from tests.test_notify import SUPPLIER_1, SUPPLIER_2, FakeSmtp, followup_csv, followup_row, write_vendor_master

QUERY = f"?period={PERIOD}"
STORED = f"GSTR2B_{GSTIN}_{FP}.json"


@pytest.fixture(autouse=True)
def fresh_limiter() -> Iterator[None]:
    login_limiter.reset()
    yield
    login_limiter.reset()


@pytest.fixture
def api(workspace: Workspace) -> Iterator[TestClient]:
    workspace.bind(rec)
    workspace.bind(vendors)
    workspace.write_master()
    with TestClient(create_app()) as client:
        yield client


def write_purchases(workspace: Workspace, *rows: dict[str, str | float]) -> None:
    path = workspace.period_dir() / "02_Processed" / "purchase_hygiene_passed.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    books_frame(*rows).to_csv(path, index=False)


def upload(api: TestClient, headers: dict[str, str], content: bytes, name: str = "GSTR2B_112026.json", query: str = QUERY) -> Response:
    return api.post(url(f"/gstr2b/C999/files{query}"), headers=headers, files={"file": (name, content, "application/octet-stream")})


# ---------- uploading ----------
def test_a_portal_file_is_uploaded_listed_replaced_and_deleted(api: TestClient) -> None:
    operator = sign_in(api, "operator")
    second = portal_json(supplier(V1, inv_2b("INV-2")))

    stored = upload(api, operator, portal_json(supplier(V1, inv_2b("INV-1"))))
    clash = upload(api, operator, second, name="again.json")
    replaced = upload(api, operator, second, name="again.json", query=f"{QUERY}&replace=true")
    listed = api.get(url(f"/gstr2b/C999/files{QUERY}"), headers=operator)
    deleted = api.delete(url(f"/gstr2b/c999/files/{STORED}{QUERY}"), headers=operator)
    missing = api.delete(url(f"/gstr2b/C999/files/{STORED}{QUERY}"), headers=operator)

    assert stored.status_code == 200 and [file["name"] for file in stored.json()] == [STORED]
    assert clash.status_code == 409
    assert clash.json()["detail"]["code"] == "gstr2b_exists" and clash.json()["detail"]["files"] == [STORED]
    assert [file["name"] for file in replaced.json()] == [STORED] and replaced.json()[0]["size_bytes"] > 0
    assert listed.json() == replaced.json()
    assert deleted.status_code == 200 and deleted.json() == [] and missing.status_code == 404


@pytest.mark.parametrize(
    ("name", "content", "code", "message"),
    [
        ("a.json", portal_json(gstin="29AABCB2222B1Z2"), 422, "is for 29AABCB2222B1Z2"),
        ("a.json", portal_json(period="102026"), 422, "period 10-2026"),
        ("a.json", b"not json", 422, "not valid JSON"),
        ("a.pdf", b"%PDF", 422, "A GSTR-2B file is"),
        ("a.xlsx", b"not a workbook", 422, "Excel"),
    ],
)
def test_a_file_that_is_not_this_clients_gstr2b_is_refused_with_the_reason(api: TestClient, name: str, content: bytes, code: int, message: str) -> None:
    operator = sign_in(api, "operator")

    refused = upload(api, operator, content, name=name)

    assert refused.status_code == code and message in refused.json()["detail"]
    assert api.get(url(f"/gstr2b/C999/files{QUERY}"), headers=operator).json() == []


def test_a_file_over_the_limit_an_unknown_client_and_a_bad_period_are_refused(api: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    operator = sign_in(api, "operator")
    monkeypatch.setattr(gstr2b_router, "MAX_UPLOAD_BYTES", 10)

    too_big = upload(api, operator, portal_json())
    unknown = api.post(url(f"/gstr2b/NOPE/files{QUERY}"), headers=operator, files={"file": ("a.json", b"{}", "application/json")})
    bad_period = upload(api, operator, portal_json(), query="?period=2026-11")

    assert (too_big.status_code, unknown.status_code, bad_period.status_code) == (413, 404, 422)
    assert api.get(url(f"/gstr2b/NOPE/files{QUERY}"), headers=operator).status_code == 404


def test_only_an_operator_changes_anything_and_a_viewer_can_read(api: TestClient) -> None:
    viewer = sign_in(api, "viewer")

    assert upload(api, viewer, portal_json()).status_code == 403
    assert api.post(url(f"/gstr2b/reconcile{QUERY}"), headers=viewer).status_code == 403
    assert api.delete(url(f"/gstr2b/C999/files/x{QUERY}"), headers=viewer).status_code == 403
    assert api.get(url(f"/gstr2b{QUERY}"), headers=viewer).status_code == 200
    assert api.get(url(f"/gstr2b/C999/files{QUERY}"), headers=viewer).status_code == 200


# ---------- reconciling ----------
def test_before_a_run_nothing_is_reconciled(api: TestClient) -> None:
    viewer = sign_in(api, "viewer")

    report = api.get(url(f"/gstr2b{QUERY}"), headers=viewer).json()

    assert report == {
        "period": PERIOD, "reconciled": False, "vendor_followups": 0, "clients": [],
        "totals": {"books_itc": 0.0, "gstr2b_itc": 0.0, "eligible_itc": 0.0, "held_itc": 0.0},
    }
    assert api.get(url(f"/gstr2b/C999{QUERY}"), headers=viewer).status_code == 404
    assert api.get(url(f"/gstr2b/C999/report{QUERY}"), headers=viewer).status_code == 404


def test_an_uploaded_file_is_reconciled_and_the_result_can_be_read_back(api: TestClient, workspace: Workspace) -> None:
    write_purchases(workspace, book("INV-1"), book("INV-2", V2), book("INV-3", V3))
    operator = sign_in(api, "operator")
    upload(api, operator, portal_json(supplier(V1, inv_2b("INV-1")), supplier(V2, inv_2b("INV-2", igst=100.0, taxable=555.0))))

    done = api.post(url(f"/gstr2b/reconcile{QUERY}"), headers=operator).json()
    again = api.get(url(f"/gstr2b{QUERY}"), headers=operator).json()

    [client] = done["clients"]
    assert (client["client_code"], client["gstin"], client["status"]) == ("C999", GSTIN, "REVIEW(2_items)")
    assert (client["books_itc"], client["gstr2b_itc"], client["eligible_itc"], client["held_itc"]) == (540.0, 280.0, 280.0, 260.0)
    assert (client["matched"], client["value_tax_mismatches"], client["in_books_not_in_2b"]) == (1, 1, 1)
    assert done["reconciled"] is True and done["vendor_followups"] == 2
    assert done["totals"] == {"books_itc": 540.0, "gstr2b_itc": 280.0, "eligible_itc": 280.0, "held_itc": 260.0}
    assert again == done


def test_a_client_is_read_invoice_by_invoice_filtered_and_paged(api: TestClient, workspace: Workspace) -> None:
    write_purchases(workspace, book("INV-1"), book("INV-2", V2), book("INV-3", V3))
    operator = sign_in(api, "operator")
    upload(api, operator, portal_json(supplier(V1, inv_2b("INV-1")), supplier(V2, inv_2b("INV-2", igst=100.0, taxable=555.0))))
    api.post(url(f"/gstr2b/reconcile{QUERY}"), headers=operator)

    everything = api.get(url(f"/gstr2b/c999{QUERY}"), headers=operator).json()
    chase = api.get(url(f"/gstr2b/C999{QUERY}&status=IN_BOOKS_NOT_IN_2B"), headers=operator).json()
    second_page = api.get(url(f"/gstr2b/C999{QUERY}&limit=2&offset=2"), headers=operator).json()

    rows = {row["invoice_no"]: row for row in everything["items"]}
    assert everything["total"] == 3 and set(rows) == {"INV-1", "INV-2", "INV-3"}
    assert rows["INV-1"]["status"] == "EXACT_MATCH" and rows["INV-1"]["claimable_itc"] == 180.0
    assert (rows["INV-2"]["status"], rows["INV-2"]["tax_books"], rows["INV-2"]["tax_2b"], rows["INV-2"]["tax_difference"]) == (
        "VALUE_OR_TAX_MISMATCH", 180.0, 100.0, 80.0,
    )
    assert rows["INV-3"]["ims_action"] == "HOLD_ITC_CHASE_VENDOR"
    assert [row["invoice_no"] for row in chase["items"]] == ["INV-3"] and chase["total"] == 1
    assert second_page["total"] == 3 and len(second_page["items"]) == 1
    assert api.get(url(f"/gstr2b/C999{QUERY}&status=BOGUS"), headers=operator).status_code == 422


def test_the_workbook_of_a_client_downloads(api: TestClient, workspace: Workspace) -> None:
    write_purchases(workspace, book("INV-1"), book("INV-3", V3))
    operator = sign_in(api, "operator")
    upload(api, operator, portal_json(supplier(V1, inv_2b("INV-1"))))
    api.post(url(f"/gstr2b/reconcile{QUERY}"), headers=operator)

    reply = api.get(url(f"/gstr2b/C999/report{QUERY}"), headers=operator)

    assert reply.status_code == 200 and "attachment" in reply.headers["content-disposition"]
    workbook = load_workbook(io.BytesIO(reply.content))
    assert "Full_Reconciliation" in workbook.sheetnames and "Vendor_Followup" in workbook.sheetnames


def test_a_client_with_bills_but_no_file_is_held_and_a_missing_master_is_a_409(api: TestClient, workspace: Workspace) -> None:
    write_purchases(workspace, book("INV-1"))
    operator = sign_in(api, "operator")

    report = api.post(url(f"/gstr2b/reconcile{QUERY}"), headers=operator).json()

    assert report["clients"][0]["status"] == "MISSING_2B_FILE" and report["totals"]["held_itc"] == 180.0
    (workspace.data / "client_master.csv").unlink()
    assert api.post(url(f"/gstr2b/reconcile{QUERY}"), headers=operator).status_code == 409


# ---------- vendor reminders ----------
def reconcile_with_a_vendor_to_chase(api: TestClient, workspace: Workspace, operator: dict[str, str]) -> None:
    write_purchases(workspace, book("INV-1"), book("INV-3", V3))
    upload(api, operator, portal_json(supplier(V1, inv_2b("INV-1"))))
    api.post(url(f"/gstr2b/reconcile{QUERY}"), headers=operator)


def test_the_vendor_plan_needs_a_reconciliation_and_then_says_who_would_be_emailed(api: TestClient, workspace: Workspace) -> None:
    operator = sign_in(api, "operator")
    early = api.get(url(f"/notifications/vendor-reminders{QUERY}"), headers=operator)
    reconcile_with_a_vendor_to_chase(api, workspace, operator)
    write_vendor_master(workspace, [{"supplier_gstin": V3, "supplier_name": "Pune Switchgear", "supplier_email": "sales@pune.example"}])

    plan = api.get(url(f"/notifications/vendor-reminders{QUERY}"), headers=operator).json()

    assert early.status_code == 409 and early.json()["detail"]["code"] == "reconcile_needed"
    assert (plan["to_send"], plan["no_email"], plan["already_sent"]) == (1, 0, 0)
    assert plan["targets"] == [{
        "client_code": "C999", "client_name": "Demo Engineering Pvt Ltd", "client_gstin": GSTIN, "supplier_gstin": V3, "supplier_name": "Pune Switchgear",
        "supplier_email": "sales@pune.example", "invoices": 1, "itc_at_risk": 180.0, "action": "SEND",
    }]


def test_vendor_reminders_are_emailed_as_a_job_and_a_failure_is_reported(api: TestClient, workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    workspace.write_master()
    followup_csv(workspace, [followup_row(SUPPLIER_1, "INV-1"), followup_row(SUPPLIER_2, "INV-2")])
    write_vendor_master(workspace, [
        {"supplier_gstin": SUPPLIER_1, "supplier_name": "Chennai Steel", "supplier_email": "sales@chennai.example"},
        {"supplier_gstin": SUPPLIER_2, "supplier_name": "Pune Switchgear", "supplier_email": "full@pune.example"},
    ])
    monkeypatch.setenv("GMAIL_SENDER", "firm@example.com")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "pw")
    server = FakeSmtp(refuse={"full@pune.example"})
    monkeypatch.setattr(vendors, "open_smtp", lambda _sender, _password: server)
    app_settings.save({"email_delay_seconds": 0})
    operator = sign_in(api, "operator")

    started = api.post(url(f"/notifications/vendor-reminders/send{QUERY}"), headers=operator, json={"confirm": True})
    job = jobs_of(api).wait(started.json()["id"])

    assert started.status_code == 202 and started.json()["kind"] == "send-vendor-reminders" and job.status == "succeeded"
    assert job.result == {
        "period": PERIOD, "sent": 1, "skipped": 0, "failed": [{"vendor": f"C999 -> Pune Switchgear ({SUPPLIER_2})", "reason": "mailbox full"}],
    }
    assert [message["To"] for message in server.sent] == ["sales@chennai.example"]


def test_a_vendor_send_needs_confirmation_gmail_and_someone_to_email(api: TestClient, workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    followup_csv(workspace, [followup_row(SUPPLIER_1, "INV-1")])
    operator = sign_in(api, "operator")
    send = f"/notifications/vendor-reminders/send{QUERY}"
    for name in ("GMAIL_SENDER", "GMAIL_APP_PASSWORD"):
        monkeypatch.setenv(name, "")

    unconfirmed = api.post(url(send), headers=operator, json={"confirm": False})
    no_gmail = api.post(url(send), headers=operator, json={"confirm": True})
    monkeypatch.setenv("GMAIL_SENDER", "firm@example.com")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "pw")
    nobody = api.post(url(send), headers=operator, json={"confirm": True})  # the vendor has no address

    assert unconfirmed.status_code == 422
    assert (no_gmail.status_code, no_gmail.json()["detail"]["code"]) == (409, "email_not_configured")
    assert (nobody.status_code, nobody.json()["detail"]["code"]) == (409, "nothing_to_send")
    assert api.get(url("/jobs"), headers=operator).json() == []


def test_only_an_operator_sees_or_sends_vendor_reminders(api: TestClient) -> None:
    viewer = sign_in(api, "viewer")

    assert api.get(url(f"/notifications/vendor-reminders{QUERY}"), headers=viewer).status_code == 403
    assert api.post(url(f"/notifications/vendor-reminders/send{QUERY}"), headers=viewer, json={"confirm": True}).status_code == 403
