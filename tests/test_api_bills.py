"""The bills, jobs and cookie-refresh parts of the REST API."""
import json
import logging
import threading
import time
from collections.abc import Iterator

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from gst_auto.api import locking
from gst_auto.api.app import create_app
from gst_auto.api.ratelimit import login_limiter
from gst_auto.api.routers import jobs as job_routes
from gst_auto.api.users import SqliteUserStore
from gst_auto.pipeline import bill_edit, bill_review, intake
from tests.api_helpers import PASSWORD, jobs_of, sign_in, url
from tests.sample_clients import Workspace

CLIENT_GSTIN = "33AABCT1234D1Z1"
VENDOR = "27AAPFU0939F1ZV"
COLUMNS = [
    "record_hash", "client_gstin", "return_period", "supply_direction", "voucher_type", "invoice_no", "invoice_date",
    "counterparty_gstin", "counterparty_name", "pos_state_code", "hsn_sac", "taxable_value", "cgst", "sgst", "igst", "cess",
    "grand_total", "items_json", "source_file", "review_notes",
]


@pytest.fixture(autouse=True)
def fresh_limiter() -> Iterator[None]:
    login_limiter.reset()
    yield
    login_limiter.reset()


@pytest.fixture
def api(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    workspace.bind(bill_review)
    workspace.bind(intake)
    workspace.write_master()
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key-value")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "test-gmail-app-password")
    with TestClient(create_app()) as client:
        yield client


def seed(workspace: Workspace, *bills: tuple[str, str, str]) -> None:
    """Queue bills for 11-2026. Each is (invoice number, record hash, review notes)."""
    processed = workspace.period_dir() / "02_Processed"
    processed.mkdir(parents=True, exist_ok=True)
    rows = [
        {
            "record_hash": record_hash, "client_gstin": CLIENT_GSTIN, "return_period": "11-2026", "supply_direction": "PURCHASE",
            "voucher_type": "INV", "invoice_no": number, "invoice_date": "2026-11-05", "counterparty_gstin": VENDOR,
            "counterparty_name": "Vendor", "pos_state_code": "27", "hsn_sac": "9983", "taxable_value": "1000", "cgst": "0",
            "sgst": "0", "igst": "180", "cess": "0", "grand_total": "1180",
            "items_json": '[{"item_description": "Consulting", "hsn_sac": "9983", "tax_rate": 18, "taxable_value": 1000}]',
            "source_file": f"{number}.pdf", "review_notes": notes,
        }
        for number, record_hash, notes in bills
    ]
    pd.DataFrame(rows, columns=COLUMNS).to_csv(processed / "canonical_ready.csv", index=False)
    bill_review.queue_processed_bills("11-2026")


# ---------- reading ----------
def test_bills_are_listed_with_their_details_filtered_and_paged(api: TestClient, workspace: Workspace) -> None:
    seed(workspace, ("INV-1", "h1", ""), ("INV-2", "h2", "Amounts differ | Check the GSTIN"), ("INV-3", "h3", ""))
    viewer = sign_in(api, "viewer")
    operator = sign_in(api, "operator")
    api.post(url("/bills/h3/decision?period=11-2026"), json={"status": "APPROVED"}, headers=operator)

    waiting = api.get(url("/bills?period=11-2026"), headers=viewer).json()
    approved = api.get(url("/bills?period=11-2026&approval_status=APPROVED"), headers=viewer).json()
    everything = api.get(url("/bills?period=11-2026&approval_status=ALL"), headers=viewer)
    paged = api.get(url("/bills?period=11-2026&limit=1&offset=1"), headers=viewer).json()
    other_client = api.get(url("/bills?period=11-2026&client_code=NOPE"), headers=viewer).json()

    assert waiting["total"] == 2 and [bill["invoice_no"] for bill in waiting["items"]] == ["INV-1", "INV-2"]
    second = waiting["items"][1]
    assert second["review_notes"] == ["Amounts differ", "Check the GSTIN"] and second["igst"] == 180.0
    assert second["items"][0]["item_description"] == "Consulting" and second["client_code"] == "C999"
    assert [bill["invoice_no"] for bill in approved["items"]] == ["INV-3"] and approved["items"][0]["operator"] == "operator-user"
    assert everything.status_code == 200 and everything.json()["total"] == 3  # ALL means every status
    assert paged["total"] == 2 and [bill["invoice_no"] for bill in paged["items"]] == ["INV-2"]
    assert other_client["total"] == 0


def test_the_summary_counts_by_client_and_one_bill_can_be_read(api: TestClient, workspace: Workspace) -> None:
    seed(workspace, ("INV-1", "h1", ""), ("INV-2", "h2", ""))
    operator = sign_in(api, "operator")
    api.post(url("/bills/h1/decision?period=11-2026"), json={"status": "REJECTED", "reason": "duplicate"}, headers=operator)

    counts = api.get(url("/bills/summary?period=11-2026"), headers=operator).json()
    rejected = api.get(url("/bills/h1?period=11-2026"), headers=operator).json()

    assert counts == [{"client_code": "C999", "client_gstin": CLIENT_GSTIN, "waiting": 1, "approved": 0, "rejected": 1}]
    assert rejected["approval_status"] == "REJECTED" and rejected["rejection_reason"] == "duplicate"
    assert api.get(url("/bills/nope?period=11-2026"), headers=operator).status_code == 404
    assert api.get(url("/bills?period=2026-11"), headers=operator).status_code == 422  # not a period


# ---------- correcting ----------
def test_a_bill_can_be_corrected_and_a_new_invoice_number_gives_a_new_hash(api: TestClient, workspace: Workspace) -> None:
    seed(workspace, ("INV-1", "h1", ""))
    operator = sign_in(api, "operator")

    renamed = api.patch(url("/bills/h1?period=11-2026"), json={"changes": {"counterparty_name": "Steel Co"}}, headers=operator)
    first_hash = renamed.json()["record_hash"]  # an edit always gives the hash the bill's GSTIN and number work out to
    new_number = api.patch(url(f"/bills/{first_hash}?period=11-2026"), json={"changes": {"invoice_no": "INV-9"}}, headers=operator)

    assert renamed.status_code == 200 and renamed.json()["counterparty_name"] == "Steel Co"
    assert new_number.status_code == 200 and new_number.json()["invoice_no"] == "INV-9"
    assert new_number.json()["record_hash"] != first_hash
    assert api.get(url(f"/bills/{first_hash}?period=11-2026"), headers=operator).status_code == 404
    edits = (workspace.period_dir() / "02_Processed" / bill_edit.EDIT_LOG).read_text(encoding="utf-8")
    assert "operator-user" in edits  # the log names who corrected it


def test_a_bad_correction_is_refused_with_the_reason_and_unknown_fields_are_not_accepted(api: TestClient, workspace: Workspace) -> None:
    seed(workspace, ("INV-1", "h1", ""))
    operator = sign_in(api, "operator")

    bad_gstin = api.patch(url("/bills/h1?period=11-2026"), json={"changes": {"counterparty_gstin": "NOPE"}}, headers=operator)
    unknown = api.patch(url("/bills/h1?period=11-2026"), json={"changes": {"record_hash": "x"}}, headers=operator)
    missing = api.patch(url("/bills/nope?period=11-2026"), json={"changes": {"invoice_no": "X"}}, headers=operator)

    assert bad_gstin.status_code == 422 and "GSTIN" in bad_gstin.json()["detail"]
    assert unknown.status_code == 422
    assert missing.status_code == 404


def test_only_a_pending_bill_can_be_edited(api: TestClient, workspace: Workspace) -> None:
    seed(workspace, ("INV-1", "h1", ""))
    operator = sign_in(api, "operator")
    api.post(url("/bills/h1/decision?period=11-2026"), json={"status": "APPROVED"}, headers=operator)

    reply = api.patch(url("/bills/h1?period=11-2026"), json={"changes": {"counterparty_name": "X"}}, headers=operator)

    assert reply.status_code == 409


# ---------- deciding ----------
def test_a_viewer_cannot_decide_or_edit(api: TestClient, workspace: Workspace) -> None:
    seed(workspace, ("INV-1", "h1", ""))
    viewer = sign_in(api, "viewer")

    assert api.post(url("/bills/h1/decision?period=11-2026"), json={"status": "APPROVED"}, headers=viewer).status_code == 403
    assert api.patch(url("/bills/h1?period=11-2026"), json={"changes": {}}, headers=viewer).status_code == 403
    assert api.post(url("/bills/process"), headers=viewer).status_code == 403


def test_a_bill_with_a_guessed_rate_needs_the_operators_check_before_approval(api: TestClient, workspace: Workspace) -> None:
    seed(workspace, ("INV-1", "h1", "[INFERRED] GST rate guessed from the item name"))
    operator = sign_in(api, "operator")

    shown = api.get(url("/bills/h1?period=11-2026"), headers=operator).json()
    refused = api.post(url("/bills/h1/decision?period=11-2026"), json={"status": "APPROVED"}, headers=operator)
    checked = api.patch(url("/bills/h1?period=11-2026"), json={"confirm_guess": True}, headers=operator)
    approved = api.post(url("/bills/h1/decision?period=11-2026"), json={"status": "APPROVED"}, headers=operator)

    assert shown["needs_confirmation"] is True
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "guess_unconfirmed"
    assert checked.status_code == 200 and checked.json()["needs_confirmation"] is False
    assert approved.status_code == 200 and approved.json()["approval_status"] == "APPROVED"


def test_deciding_on_a_bill_that_is_not_there_is_404(api: TestClient, workspace: Workspace) -> None:
    seed(workspace, ("INV-1", "h1", ""))
    operator = sign_in(api, "operator")

    assert api.post(url("/bills/nope/decision?period=11-2026"), json={"status": "APPROVED"}, headers=operator).status_code == 404
    assert api.post(url("/bills/h1/decision?period=11-2026"), json={"status": "MAYBE"}, headers=operator).status_code == 422


# ---------- the original file ----------
def test_the_original_file_is_served_and_a_stored_name_cannot_reach_outside_the_archive(api: TestClient, workspace: Workspace) -> None:
    seed(workspace, ("INV-1", "h1", ""), ("INV-2", "h2", ""))
    archive = workspace.period_dir() / "02_Processed" / "raw_archive"
    archive.mkdir()
    (archive / "INV-1.pdf").write_bytes(b"%PDF-1.4 the bill")
    (workspace.period_dir() / "secret.pdf").write_bytes(b"not for you")
    queue = workspace.period_dir() / "02_Processed" / "bill_approval_queue.csv"
    frame = pd.read_csv(queue, dtype=str, keep_default_na=False)
    frame.loc[frame["record_hash"] == "h2", "source_file"] = "../../secret.pdf"
    frame.to_csv(queue, index=False)
    viewer = sign_in(api, "viewer")

    served = api.get(url("/bills/h1/source?period=11-2026"), headers=viewer)
    escaped = api.get(url("/bills/h2/source?period=11-2026"), headers=viewer)

    assert served.status_code == 200 and served.content == b"%PDF-1.4 the bill"
    assert served.headers["content-type"] == "application/pdf" and served.headers["content-disposition"].startswith("inline")
    assert escaped.status_code == 404


# ---------- background jobs ----------
def test_processing_bills_runs_as_a_job_with_progress_and_a_result(
    api: TestClient, workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(workspace, ("INV-1", "h1", ""))

    def sweep() -> None:
        logging.getLogger("gst_auto.pipeline.intake").info("[Processing] %s | 11-2026 | sales.csv", CLIENT_GSTIN)

    monkeypatch.setattr(intake, "sweep_existing_backlog", sweep)
    operator = sign_in(api, "operator")

    started = api.post(url("/bills/process?period=11-2026"), headers=operator)
    job = jobs_of(api).wait(started.json()["id"])
    polled = api.get(url(f"/jobs/{job.id}"), headers=operator).json()

    assert started.status_code == 202 and started.headers["location"] == f"/api/v1/jobs/{job.id}"
    assert polled["status"] == "succeeded" and polled["result"] == {"period": "11-2026", "pending": 1}
    assert any("[Processing]" in line for line in polled["messages"])
    assert polled["submitted_by"] == "operator-user" and polled["finished_at"]
    assert [item["id"] for item in api.get(url("/jobs"), headers=operator).json()] == [job.id]
    assert api.get(url("/jobs/nope"), headers=operator).status_code == 404


def test_a_job_can_be_followed_as_a_stream_of_snapshots_that_ends_with_its_last_state(
    api: TestClient, workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(workspace, ("INV-1", "h1", ""))
    release = threading.Event()
    log = logging.getLogger("gst_auto.pipeline.intake")

    def sweep() -> None:
        release.wait(10)
        log.info("first line")
        time.sleep(0.1)
        log.info("second line")

    monkeypatch.setattr(intake, "sweep_existing_backlog", sweep)
    monkeypatch.setattr(job_routes, "WAKE_SECONDS", 0.05)
    monkeypatch.setattr(job_routes, "HEARTBEAT_SECONDS", 0.1)
    operator = sign_in(api, "operator")
    job_id = api.post(url("/bills/process?period=11-2026"), headers=operator).json()["id"]
    threading.Timer(0.5, release.set).start()

    stream = api.get(url(f"/jobs/{job_id}/events"), headers=operator)
    chunks = [chunk for chunk in stream.text.split("\n\n") if chunk]
    snapshots = [json.loads(chunk.split("data: ", 1)[1]) for chunk in chunks if chunk.startswith("event: job\n")]

    assert stream.status_code == 200 and stream.headers["content-type"].startswith("text/event-stream")
    assert stream.headers["x-accel-buffering"] == "no" and stream.headers["cache-control"] == "no-store"
    assert snapshots[0]["status"] in {"queued", "running"} and snapshots[0]["messages"] == []  # the snapshot on connect
    final = snapshots[-1]
    assert final["status"] == "succeeded"
    assert [line for line in final["messages"] if line.endswith(" line")] == ["first line", "second line"]
    assert all(snap["status"] != "succeeded" for snap in snapshots[:-1])  # the stream closes after the last state, not before
    counts = [len(snap["messages"]) for snap in snapshots]
    assert counts == sorted(counts)
    assert ": keep-alive" in chunks  # it was quiet while the job waited
    assert snapshots[-1] == api.get(url(f"/jobs/{job_id}"), headers=operator).json()  # each event is what GET /jobs/{id} returns
    assert api.get(url("/jobs/nope/events"), headers=operator).status_code == 404


def test_a_failing_job_reports_the_error_and_the_next_one_can_run(
    api: TestClient, workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(workspace, ("INV-1", "h1", ""))

    def sweep() -> None:
        raise RuntimeError("the AI service is down")

    monkeypatch.setattr(intake, "sweep_existing_backlog", sweep)
    operator = sign_in(api, "operator")

    first = api.post(url("/bills/process?period=11-2026"), headers=operator).json()
    failed = jobs_of(api).wait(first["id"])
    again = api.post(url("/bills/process?period=11-2026"), headers=operator)

    assert failed.status == "failed" and "the AI service is down" in failed.error
    assert again.status_code == 202  # a finished job does not block a new one


def test_a_running_job_blocks_a_duplicate_and_makes_writes_answer_409(
    api: TestClient, workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(workspace, ("INV-1", "h1", ""))
    release, running = threading.Event(), threading.Event()

    def sweep() -> None:
        running.set()
        release.wait(10)

    monkeypatch.setattr(intake, "sweep_existing_backlog", sweep)
    monkeypatch.setattr(locking, "WAIT_SECONDS", 0.2)
    operator = sign_in(api, "operator")
    first = api.post(url("/bills/process?period=11-2026"), headers=operator).json()
    assert running.wait(5)

    duplicate = api.post(url("/bills/process?period=11-2026"), headers=operator)
    write = api.post(url("/bills/h1/decision?period=11-2026"), json={"status": "APPROVED"}, headers=operator)
    reading = api.get(url("/bills?period=11-2026"), headers=operator)
    release.set()
    jobs_of(api).wait(first["id"])

    assert duplicate.status_code == 409 and duplicate.json()["detail"]["job_id"] == first["id"]
    assert write.status_code == 409 and "background job" in write.json()["detail"] and "retry-after" in write.headers
    assert reading.status_code == 200  # reading never waits for a job


def test_processing_needs_the_ai_key_before_a_job_is_started(api: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "")
    operator = sign_in(api, "operator")

    reply = api.post(url("/bills/process?period=11-2026"), headers=operator)

    assert reply.status_code == 409 and "GEMINI_API_KEY" in reply.json()["detail"]


# ---------- the refresh cookie ----------
def test_a_browser_keeps_the_refresh_token_in_an_httponly_cookie(api: TestClient) -> None:
    SqliteUserStore().create_user("asha", PASSWORD, "operator")

    login = api.post(url("/auth/login"), json={"username": "asha", "password": PASSWORD, "use_cookie": True})
    cookie = login.headers["set-cookie"].lower()
    no_header = api.post(url("/auth/refresh"))
    refreshed = api.post(url("/auth/refresh"), headers={"X-GST-Client": "web"})
    api.post(url("/auth/logout"), headers={"X-GST-Client": "web"})
    after_logout = api.post(url("/auth/refresh"), headers={"X-GST-Client": "web"})

    assert login.json()["refresh_token"] is None and "gst_refresh=" in cookie
    assert "httponly" in cookie and "samesite=strict" in cookie and "path=/api/v1/auth" in cookie
    assert no_header.status_code == 403  # a cookie alone is not enough: the custom header proves a script of ours sent it
    assert refreshed.status_code == 200 and refreshed.json()["refresh_token"] is None and refreshed.json()["access_token"]
    assert after_logout.status_code == 401


def test_cors_cannot_be_opened_to_every_origin(monkeypatch: pytest.MonkeyPatch, workspace: Workspace) -> None:
    monkeypatch.setenv("GST_AUTO_API_CORS_ORIGINS", "*")

    with pytest.raises(RuntimeError, match="explicit origins"):
        create_app()


def test_a_listed_origin_gets_cors_headers_with_credentials(monkeypatch: pytest.MonkeyPatch, workspace: Workspace) -> None:
    monkeypatch.setenv("GST_AUTO_API_CORS_ORIGINS", "https://app.example.com")

    reply = TestClient(create_app()).options(
        url("/auth/refresh"),
        headers={"Origin": "https://app.example.com", "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "X-GST-Client"},
    )
    stranger = TestClient(create_app()).options(
        url("/auth/refresh"), headers={"Origin": "https://evil.example.com", "Access-Control-Request-Method": "POST"},
    )

    assert reply.headers["access-control-allow-origin"] == "https://app.example.com"
    assert reply.headers["access-control-allow-credentials"] == "true"
    assert "access-control-allow-origin" not in stranger.headers
