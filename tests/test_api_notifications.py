"""The notifications part of the REST API: client reminder emails and fetching bills from Gmail."""
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from gst_auto.api.app import create_app
from gst_auto.api.ratelimit import login_limiter
from gst_auto.core import app_settings
from gst_auto.notify import fetch_gmail_attachments as gmail
from gst_auto.notify import send_reminders as reminders
from tests.api_helpers import jobs_of, sign_in, url
from tests.sample_clients import Workspace
from tests.test_notify import PERIOD, FakeMailbox, FakeSmtp, bill_email, pending_csv, pending_row, write_csv

QUERY = f"?period={PERIOD}"


@pytest.fixture(autouse=True)
def fresh_limiter() -> Iterator[None]:
    login_limiter.reset()
    yield
    login_limiter.reset()


@pytest.fixture
def api(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    workspace.bind(gmail)
    workspace.write_master(workspace.client)
    for name in ("GMAIL_SENDER", "GMAIL_APP_PASSWORD"):
        monkeypatch.setenv(name, "")
    app_settings.save({"email_delay_seconds": 0})
    with TestClient(create_app()) as client:
        yield client


def gmail_is_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GMAIL_SENDER", "firm@example.com")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "pw")


# ---------- reminders ----------
def test_the_plan_says_who_would_be_emailed_and_who_skipped(api: TestClient, workspace: Workspace) -> None:
    pending_csv(workspace, [pending_row("C001", "c1@example.com"), pending_row("C002", "not-an-email"), pending_row("C003", "c3@example.com")])
    write_csv(
        workspace.reports / PERIOD / "notifications" / f"sent_reminders_log_{PERIOD}.csv",
        [{"timestamp": "t", "client_code": "C003", "gstin": "GSTINC003", "client_email": "c3@example.com", "status": "SENT"}],
    )
    operator = sign_in(api, "operator")

    plan = api.get(url(f"/notifications/reminders{QUERY}"), headers=operator).json()

    assert (plan["period"], plan["to_send"], plan["no_email"], plan["already_sent"]) == (PERIOD, 1, 1, 1)
    assert [(row["client_code"], row["action"]) for row in plan["targets"]] == [
        ("C001", "SEND"), ("C002", "NO_EMAIL"), ("C003", "ALREADY_SENT"),
    ]


def test_the_plan_and_the_send_need_the_upload_scan_first(api: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    gmail_is_set(monkeypatch)
    operator = sign_in(api, "operator")

    plan = api.get(url(f"/notifications/reminders{QUERY}"), headers=operator)
    send = api.post(url(f"/notifications/reminders/send{QUERY}"), headers=operator, json={"confirm": True})

    assert plan.status_code == send.status_code == 409
    assert plan.json()["detail"]["code"] == "scan_needed" and "uploads/scan" in plan.json()["detail"]["message"]


def test_reminders_are_emailed_as_a_job_and_failures_are_reported(
    api: TestClient, workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    gmail_is_set(monkeypatch)
    pending_csv(workspace, [pending_row(code, f"{code.lower()}@example.com") for code in ("C001", "C002", "C003")])
    server = FakeSmtp(refuse={"c002@example.com"})
    monkeypatch.setattr(reminders, "open_smtp", lambda _sender, _password: server)
    operator = sign_in(api, "operator")

    started = api.post(url(f"/notifications/reminders/send{QUERY}"), headers=operator, json={"confirm": True})
    job = jobs_of(api).wait(started.json()["id"])

    assert started.status_code == 202 and started.json()["kind"] == "send-reminders"
    assert job.status == "succeeded"
    assert job.result == {"period": PERIOD, "sent": 2, "skipped": 0, "failed": [{"client": "C002 - Client C002", "reason": "mailbox full"}]}
    assert [message["To"] for message in server.sent] == ["c001@example.com", "c003@example.com"]
    again = api.get(url(f"/notifications/reminders{QUERY}"), headers=operator).json()
    assert (again["to_send"], again["already_sent"]) == (1, 2)  # the one that failed is tried again next time


def test_a_send_needs_a_confirmation_gmail_and_someone_to_email(api: TestClient, workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    pending_csv(workspace, [pending_row("C001", "c1@example.com"), pending_row("C002", "")])
    operator = sign_in(api, "operator")
    send = f"/notifications/reminders/send{QUERY}"

    unconfirmed = api.post(url(send), headers=operator, json={"confirm": False})
    no_gmail = api.post(url(send), headers=operator, json={"confirm": True})
    gmail_is_set(monkeypatch)
    pending_csv(workspace, [pending_row("C002", "")])
    nobody = api.post(url(send), headers=operator, json={"confirm": True})

    assert unconfirmed.status_code == 422
    assert (no_gmail.status_code, no_gmail.json()["detail"]["code"]) == (409, "email_not_configured")
    assert (nobody.status_code, nobody.json()["detail"]["code"]) == (409, "nothing_to_send")
    assert api.get(url("/jobs"), headers=operator).json() == []  # none of them started a job


def test_only_an_operator_can_remind_or_fetch(api: TestClient, workspace: Workspace) -> None:
    pending_csv(workspace, [pending_row("C001", "c1@example.com")])
    viewer = sign_in(api, "viewer")

    assert api.get(url(f"/notifications/reminders{QUERY}"), headers=viewer).status_code == 403
    assert api.post(url(f"/notifications/reminders/send{QUERY}"), headers=viewer, json={"confirm": True}).status_code == 403
    assert api.post(url(f"/notifications/gmail/fetch{QUERY}"), headers=viewer, json={}).status_code == 403


# ---------- fetching from Gmail ----------
def test_a_fetch_saves_each_clients_bills_and_lists_the_unmatched_senders(
    api: TestClient, workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    gmail_is_set(monkeypatch)
    mailbox = FakeMailbox([
        bill_email("demo@example.com", f"Bills for {PERIOD}", "<m1@x>"),
        bill_email("stranger@example.com", "Invoices", "<m2@x>"),
    ])
    monkeypatch.setattr(gmail, "open_imap", lambda _sender, _password: mailbox)
    operator = sign_in(api, "operator")

    started = api.post(url(f"/notifications/gmail/fetch{QUERY}"), headers=operator, json={})
    job = jobs_of(api).wait(started.json()["id"])

    assert started.status_code == 202 and started.json()["kind"] == "fetch-gmail"
    assert job.result == {
        "period": PERIOD, "saved_files": 1, "clients": ["C999"], "approvals": 0,
        "unmatched": [{"sender": "stranger@example.com", "subject": "Invoices", "attachments": 1}],
    }
    assert (workspace.period_dir(workspace.client, PERIOD) / "01_Raw_Uploads" / "sales.pdf").exists()


def test_a_fetch_needs_gmail_before_a_job_is_started(api: TestClient) -> None:
    operator = sign_in(api, "operator")

    refused = api.post(url(f"/notifications/gmail/fetch{QUERY}"), headers=operator, json={})

    assert (refused.status_code, refused.json()["detail"]["code"]) == (409, "email_not_configured")
    assert api.get(url("/jobs"), headers=operator).json() == []
