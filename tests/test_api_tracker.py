"""The filing tracker part of the REST API: return acknowledgement numbers, portal notices, replies and deadline alerts."""
from collections.abc import Iterator
from datetime import date, timedelta
from email.message import EmailMessage
from typing import Any, Self

import pytest
from fastapi.testclient import TestClient

from gst_auto.api.app import create_app
from gst_auto.api.ratelimit import login_limiter
from gst_auto.api.routers import tracker as tracker_router
from gst_auto.pipeline import filing_tracker_and_audit as ft
from tests.api_helpers import sign_in, url
from tests.sample_clients import DEMO_CLIENT, SECOND_CLIENT, Workspace

TODAY = date(2026, 12, 17)
GSTIN = DEMO_CLIENT["gstin"]
PERIOD = "11-2026"
QUERY = f"?period={PERIOD}"


class Frozen(date):
    @classmethod
    def today(cls) -> Self:
        return cls(TODAY.year, TODAY.month, TODAY.day)


class FakeSmtp:
    def __init__(self) -> None:
        self.sent: list[EmailMessage] = []

    def send_message(self, message: EmailMessage) -> None:
        self.sent.append(message)

    def quit(self) -> None:
        pass


def iso(offset_days: int) -> str:
    return (TODAY + timedelta(days=offset_days)).isoformat()


@pytest.fixture(autouse=True)
def fresh_limiter() -> Iterator[None]:
    login_limiter.reset()
    yield
    login_limiter.reset()


@pytest.fixture
def api(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    workspace.bind(ft)
    monkeypatch.setattr(ft, "date", Frozen)
    monkeypatch.setattr(tracker_router, "date", Frozen)
    workspace.write_master(DEMO_CLIENT, SECOND_CLIENT)
    with TestClient(create_app()) as client:
        yield client


def notice(**changes: object) -> dict[str, object]:
    return {"gstin": GSTIN, "form_type": "asmt-10", "ref_id": "ZD-1/26", "issue_date": iso(-30), "due_date": iso(1), "demand": 1500, **changes}


def arn(**changes: object) -> dict[str, object]:
    return {"gstin": GSTIN.lower(), "period": PERIOD, "return_type": "GSTR1", "arn": "aa1126000001", "filed_date": "2026-12-10", **changes}


# ---------- returns ----------
def test_the_tracker_lists_each_clients_returns_with_deadlines(api: TestClient) -> None:
    viewer = sign_in(api, "viewer")

    reply = api.get(url(f"/tracker{QUERY}"), headers=viewer).json()

    returns = {(row["client_code"], row["return_type"]): row for row in reply["filings"]}
    assert (reply["period"], reply["fy"]) == (PERIOD, "2026-27")
    assert sorted(returns) == [("C200", "GSTR1"), ("C200", "GSTR3B"), ("C999", "GSTR1"), ("C999", "GSTR3B")]
    assert (returns["C999", "GSTR1"]["due_date"], returns["C999", "GSTR1"]["status"]) == ("2026-12-11", "OVERDUE")
    assert [client["client_code"] for client in reply["clients"]] == ["C999", "C200"] and reply["notices"] == []


@pytest.mark.parametrize(("filed", "expected"), [("2026-12-10", "FILED_ON_TIME"), ("2026-12-15", "FILED_LATE")])
def test_an_arn_marks_the_return_filed_on_time_or_late(api: TestClient, filed: str, expected: str) -> None:
    operator = sign_in(api, "operator")

    saved = api.post(url("/tracker/returns/arn"), headers=operator, json=arn(filed_date=filed))

    assert saved.status_code == 200
    body = saved.json()
    assert (body["arn"], body["filed_date"], body["status"]) == ("AA1126000001", filed, expected)
    again = api.get(url(f"/tracker{QUERY}"), headers=operator).json()["filings"]
    assert next(row for row in again if row["client_code"] == "C999" and row["return_type"] == "GSTR1")["status"] == expected


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"arn": "AB 12-3"}, 422),  # not letters and digits only
        ({"arn": "  "}, 422),
        ({"filed_date": "2026-12-18"}, 422),  # tomorrow
        ({"gstin": "short"}, 422),
        ({"return_type": "GSTR9"}, 422),
        ({"period": "13-2026"}, 422),
        ({"gstin": "29AAACB1234C1Z5"}, 404),  # not a client
        ({"return_type": "IFF"}, 404),  # a monthly filer has no IFF
    ],
)
def test_a_bad_arn_entry_is_refused(api: TestClient, changes: dict[str, object], code: int) -> None:
    operator = sign_in(api, "operator")

    assert api.post(url("/tracker/returns/arn"), headers=operator, json=arn(**changes)).status_code == code


def test_only_an_operator_can_record(api: TestClient) -> None:
    viewer = sign_in(api, "viewer")

    assert api.post(url("/tracker/returns/arn"), headers=viewer, json=arn()).status_code == 403
    assert api.post(url("/tracker/notices"), headers=viewer, json=notice()).status_code == 403
    assert api.post(url("/tracker/notices/reply"), headers=viewer, json={"ref_id": "X", "arn": "A", "replied_date": iso(0)}).status_code == 403
    assert api.get(url("/tracker/notices/alerts"), headers=viewer).status_code == 403
    assert api.post(url("/tracker/notices/alerts/send"), headers=viewer, json={"confirm": True}).status_code == 403


# ---------- notices ----------
def test_a_notice_is_logged_with_its_deadline_and_listed(api: TestClient) -> None:
    operator = sign_in(api, "operator")

    added = api.post(url("/tracker/notices"), headers=operator, json=notice(due_date=None, form_type="DRC-01A"))
    listed = api.get(url("/tracker/notices?fy=2026-27"), headers=operator).json()

    assert added.status_code == 201
    saved = added.json()
    assert (saved["ref_id"], saved["client_code"], saved["form_type"], saved["demand"], saved["is_open"]) == ("ZD-1/26", "C999", "DRC-01A", 1500, True)
    assert saved["reply_due"] > iso(-30)  # the standard reply time for the form, counted from the issue date
    assert [row["ref_id"] for row in listed] == ["ZD-1/26"]


def test_a_notice_with_the_same_reference_needs_replace_existing(api: TestClient) -> None:
    operator = sign_in(api, "operator")
    api.post(url("/tracker/notices"), headers=operator, json=notice())

    clash = api.post(url("/tracker/notices"), headers=operator, json=notice(ref_id="zd-1/26", demand=99))
    replaced = api.post(url("/tracker/notices"), headers=operator, json=notice(ref_id="zd-1/26", demand=99, replace_existing=True))

    assert clash.status_code == 409 and clash.json()["detail"]["code"] == "notice_exists"
    assert replaced.status_code == 201 and replaced.json()["demand"] == 99
    assert len(api.get(url("/tracker/notices?fy=2026-27"), headers=operator).json()) == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"gstin": "29AAACB1234C1Z5"},  # not a client
        {"issue_date": iso(1)},  # not yet issued
        {"due_date": iso(-31)},  # before it was issued
        {"demand": -5},
        {"ref_id": " "},
    ],
)
def test_a_bad_notice_is_refused(api: TestClient, changes: dict[str, object]) -> None:
    operator = sign_in(api, "operator")

    assert api.post(url("/tracker/notices"), headers=operator, json=notice(**changes)).status_code == 422


def test_a_financial_year_must_make_sense(api: TestClient) -> None:
    viewer = sign_in(api, "viewer")

    assert api.get(url("/tracker/notices?fy=2026-28"), headers=viewer).status_code == 422
    assert api.get(url("/tracker/notices?fy=26-27"), headers=viewer).status_code == 422
    assert api.get(url("/tracker/notices?fy=2025-26"), headers=viewer).json() == []


def test_a_reply_closes_the_notice_once(api: TestClient) -> None:
    operator = sign_in(api, "operator")
    api.post(url("/tracker/notices"), headers=operator, json=notice())
    reply = {"ref_id": "zd-1/26", "arn": "ab99", "replied_date": iso(-1)}

    closed = api.post(url("/tracker/notices/reply"), headers=operator, json=reply)
    again = api.post(url("/tracker/notices/reply"), headers=operator, json=reply)

    assert closed.status_code == 200
    assert (closed.json()["reply_arn"], closed.json()["status"], closed.json()["is_open"]) == ("AB99", "REPLIED_CLOSED", False)
    assert again.status_code == 409 and again.json()["detail"]["code"] == "notice_closed"


@pytest.mark.parametrize(
    ("changes", "code"),
    [({"ref_id": "NOPE"}, 404), ({"arn": "a-b"}, 422), ({"replied_date": iso(1)}, 422)],
)
def test_a_bad_reply_is_refused(api: TestClient, changes: dict[str, object], code: int) -> None:
    operator = sign_in(api, "operator")
    api.post(url("/tracker/notices"), headers=operator, json=notice())
    reply: dict[str, Any] = {"ref_id": "ZD-1/26", "arn": "AB99", "replied_date": iso(-1), **changes}

    assert api.post(url("/tracker/notices/reply"), headers=operator, json=reply).status_code == code


# ---------- deadline alerts ----------
def test_the_alert_preview_lists_urgent_notices_and_who_would_be_told(api: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PARTNER_ALERT_EMAILS", "p1@example.com")
    operator = sign_in(api, "operator")
    api.post(url("/tracker/notices"), headers=operator, json=notice(ref_id="LATE1", due_date=iso(-2)))
    api.post(url("/tracker/notices"), headers=operator, json=notice(ref_id="FAR1", due_date=iso(40)))

    preview = api.get(url("/tracker/notices/alerts"), headers=operator).json()

    assert preview["recipients"] == ["p1@example.com"]
    assert [(alert["ref_id"], alert["tier"], alert["days_left"]) for alert in preview["alerts"]] == [("LATE1", "OVERDUE", -2)]


def test_alerts_are_emailed_once_and_need_a_confirmation(api: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GMAIL_SENDER", "firm@example.com")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "pw")
    monkeypatch.setenv("PARTNER_ALERT_EMAILS", "p1@example.com")
    server = FakeSmtp()
    monkeypatch.setattr(ft, "open_smtp", lambda _sender, _password: server)
    operator = sign_in(api, "operator")
    api.post(url("/tracker/notices"), headers=operator, json=notice(ref_id="LATE1", due_date=iso(-2)))

    unconfirmed = api.post(url("/tracker/notices/alerts/send"), headers=operator, json={"confirm": False})
    first = api.post(url("/tracker/notices/alerts/send"), headers=operator, json={"confirm": True})
    second = api.post(url("/tracker/notices/alerts/send"), headers=operator, json={"confirm": True})

    assert unconfirmed.status_code == 422
    assert first.json() == {"sent": 1, "recipients": ["p1@example.com"]}
    assert second.json()["sent"] == 0 and len(server.sent) == 1


def test_alerts_say_what_is_missing_instead_of_failing(api: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("GMAIL_SENDER", "GMAIL_APP_PASSWORD", "PARTNER_ALERT_EMAILS"):
        monkeypatch.setenv(name, "")
    operator = sign_in(api, "operator")

    reply = api.post(url("/tracker/notices/alerts/send"), headers=operator, json={"confirm": True})

    assert reply.status_code == 409 and reply.json()["detail"]["code"] == "no_recipients"


def test_a_mail_server_that_is_down_is_a_502_without_its_details(api: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GMAIL_SENDER", "firm@example.com")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "pw")
    monkeypatch.setenv("PARTNER_ALERT_EMAILS", "p1@example.com")

    def refuse(_sender: str, _password: str) -> FakeSmtp:
        raise OSError("smtp.example.com refused the connection for firm@example.com")

    monkeypatch.setattr(ft, "open_smtp", refuse)
    operator = sign_in(api, "operator")
    api.post(url("/tracker/notices"), headers=operator, json=notice(ref_id="LATE1", due_date=iso(-2)))

    reply = api.post(url("/tracker/notices/alerts/send"), headers=operator, json={"confirm": True})

    assert reply.status_code == 502 and "firm@example.com" not in reply.text
