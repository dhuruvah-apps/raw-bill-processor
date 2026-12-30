"""The GSTR-1 part of the REST API."""
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from gst_auto.api.app import create_app
from gst_auto.api.ratelimit import login_limiter
from gst_auto.pipeline import bill_review, exception_review, gstr1_builder, hygiene
from tests.api_helpers import sign_in, url
from tests.sample_clients import DEMO_CLIENT, SECOND_CLIENT, Workspace, held_row, write_held
from tests.test_gstr1_prepare import PERIOD, Books, bill, note

CONFIRM = {"confirm_no_unsupported_supplies": True}
QUERY = f"?period={PERIOD}"


@pytest.fixture(autouse=True)
def fresh_limiter() -> Iterator[None]:
    login_limiter.reset()
    yield
    login_limiter.reset()


@pytest.fixture
def books(workspace: Workspace) -> Iterator[Books]:
    for module in (gstr1_builder, hygiene, bill_review, exception_review):
        workspace.bind(module)
    workspace.write_master(DEMO_CLIENT, SECOND_CLIENT)
    yield Books(workspace)


@pytest.fixture
def api(books: Books) -> Iterator[TestClient]:
    with TestClient(create_app()) as client:
        yield client


def by_code(overview: dict[str, Any], code: str = "C999") -> dict[str, Any]:
    clients: list[dict[str, Any]] = overview["clients"]
    return next(row for row in clients if row["client_code"] == code)


# ---------- reading ----------
def test_the_overview_shows_each_client_with_totals_and_what_can_be_done(api: TestClient, books: Books) -> None:
    books.read(bill("S-1"), bill("S-2"))
    books.approve("S-1", "S-2")
    viewer = sign_in(api, "viewer")
    operator = sign_in(api, "operator")
    refreshed = api.post(url(f"/gstr1/refresh{QUERY}"), headers=operator)
    read = api.get(url(f"/gstr1{QUERY}"), headers=viewer).json()

    assert refreshed.status_code == 200
    row = by_code(read)
    assert (row["status"], row["can_freeze"], row["bills"], row["taxable"], row["igst"], row["blockers"]) == (
        "READY", True, 2, 2000.0, 360.0, [],
    )
    assert read["period"] == PERIOD and read["fy"] == "2026-27" and read["counts"]["READY"] == 1
    assert by_code(read, "C200")["status"] == "NO_SALES"
    assert api.get(url("/gstr1?period=2026-11"), headers=viewer).status_code == 422


def test_a_viewer_can_look_but_nothing_else(api: TestClient, books: Books) -> None:
    viewer = sign_in(api, "viewer")
    body = {"client_codes": ["C999"], **CONFIRM}

    assert api.get(url(f"/gstr1{QUERY}"), headers=viewer).status_code == 200
    assert api.post(url(f"/gstr1/refresh{QUERY}"), headers=viewer).status_code == 403
    assert api.post(url(f"/gstr1/freeze{QUERY}"), json=body, headers=viewer).status_code == 403
    assert api.post(url(f"/gstr1/nil{QUERY}"), json={**body, "confirm_no_sales": True}, headers=viewer).status_code == 403
    assert api.post(url(f"/gstr1/C999/notes{QUERY}"), json={"answers": []}, headers=viewer).status_code == 403
    assert api.post(url(f"/gstr1/C999/iff{QUERY}"), files={"file": ("a.json", b"{}")}, headers=viewer).status_code == 403


# ---------- freezing ----------
def test_nothing_is_frozen_without_the_explicit_confirmation(api: TestClient, books: Books) -> None:
    books.read(bill("S-1"))
    books.approve("S-1")
    operator = sign_in(api, "operator")

    missing = api.post(url(f"/gstr1/freeze{QUERY}"), json={"client_codes": ["C999"]}, headers=operator)
    declined = api.post(url(f"/gstr1/freeze{QUERY}"), json={"client_codes": ["C999"], "confirm_no_unsupported_supplies": False}, headers=operator)
    empty = api.post(url(f"/gstr1/freeze{QUERY}"), json={"client_codes": [], **CONFIRM}, headers=operator)

    assert missing.status_code == declined.status_code == empty.status_code == 422
    assert not books.snapshots.exists()


def test_a_client_is_frozen_and_its_files_can_be_downloaded(api: TestClient, books: Books) -> None:
    books.read(bill("S-1"), bill("S-2"))
    books.approve("S-1", "S-2")
    operator = sign_in(api, "operator")
    before = api.get(url(f"/gstr1/C999/files/json{QUERY}"), headers=operator)

    reply = api.post(url(f"/gstr1/freeze{QUERY}"), json={"client_codes": ["c999"], **CONFIRM}, headers=operator)

    body = reply.json()
    assert before.status_code == 404
    assert reply.status_code == 200 and body["frozen"] == ["C999"] and body["skipped"] == []
    row = by_code(body["overview"])
    assert (row["status"], row["version"], row["can_freeze"]) == ("FROZEN", 1, False)
    sent = api.get(url(f"/gstr1/C999/files/json{QUERY}"), headers=operator)
    assert sent.status_code == 200 and "attachment" in sent.headers["content-disposition"]
    assert json.loads(sent.content)["gstin"] == DEMO_CLIENT["gstin"]
    review = api.get(url(f"/gstr1/C999/files/review{QUERY}"), headers=operator)
    assert review.status_code == 200 and review.content[:2] == b"PK"  # an .xlsx is a zip file
    assert books.manifest()[0]["operator"] == "operator-user"  # the snapshot says who froze it
    assert books.manifest()[0]["confirmed_standard_supplies_only"] is True


def test_freezing_again_or_an_unknown_client_is_explained_not_forced(api: TestClient, books: Books) -> None:
    books.read(bill("S-1"))
    books.approve("S-1")
    operator = sign_in(api, "operator")
    api.post(url(f"/gstr1/freeze{QUERY}"), json={"client_codes": ["C999"], **CONFIRM}, headers=operator)

    again = api.post(url(f"/gstr1/freeze{QUERY}"), json={"client_codes": ["C999"], **CONFIRM}, headers=operator).json()
    unknown = api.post(url(f"/gstr1/freeze{QUERY}"), json={"client_codes": ["C404"], **CONFIRM}, headers=operator)

    assert again["frozen"] == [] and "Already frozen" in again["skipped"][0]["reason"]
    assert unknown.status_code == 422 and "C404" in unknown.json()["detail"]


def test_missing_document_numbers_must_be_confirmed_as_cancelled(api: TestClient, books: Books) -> None:
    books.read(bill("S-1"), bill("S-2"), bill("S-5"))
    books.approve("S-1", "S-2", "S-5")
    operator = sign_in(api, "operator")
    api.post(url(f"/gstr1/refresh{QUERY}"), headers=operator)

    shown = by_code(api.get(url(f"/gstr1{QUERY}"), headers=operator).json())
    refused = api.post(url(f"/gstr1/freeze{QUERY}"), json={"client_codes": ["C999"], **CONFIRM}, headers=operator).json()
    done = api.post(
        url(f"/gstr1/freeze{QUERY}"), json={"client_codes": ["C999"], "cancelled_numbers_confirmed_for": ["c999"], **CONFIRM}, headers=operator,
    ).json()

    assert shown["gaps"] == [{"doc_num": 1, "series": "S-", "first": "S-1", "last": "S-5", "found": 3, "missing": ["S-3", "S-4"]}]
    assert refused["frozen"] == [] and "confirm they were cancelled" in refused["skipped"][0]["reason"]
    assert done["frozen"] == ["C999"]


def test_a_blocked_client_says_why_and_is_not_frozen(api: TestClient, books: Books, workspace: Workspace) -> None:
    books.read(bill("S-1"))
    books.approve("S-1")
    write_held(workspace, DEMO_CLIENT, held_row("H-1"))
    operator = sign_in(api, "operator")

    refreshed = api.post(url(f"/gstr1/refresh{QUERY}"), headers=operator).json()
    frozen = api.post(url(f"/gstr1/freeze{QUERY}"), json={"client_codes": ["C999"], **CONFIRM}, headers=operator).json()

    row = by_code(refreshed)
    assert row["status"] == "BLOCKED" and row["can_freeze"] is False
    assert [blocker["code"] for blocker in row["blockers"]] == ["held_bills"]
    assert frozen["frozen"] == [] and "BLOCKED" in frozen["skipped"][0]["reason"]
    assert not books.snapshots.exists()


# ---------- nil returns ----------
def test_a_nil_return_needs_both_confirmations_and_only_fits_a_client_with_no_sales(api: TestClient, books: Books) -> None:
    books.read(bill("S-1"))
    books.approve("S-1")
    operator = sign_in(api, "operator")
    api.post(url(f"/gstr1/refresh{QUERY}"), headers=operator)

    one_flag = api.post(url(f"/gstr1/nil{QUERY}"), json={"client_codes": ["C200"], **CONFIRM}, headers=operator)
    done = api.post(
        url(f"/gstr1/nil{QUERY}"), json={"client_codes": ["C200", "C999"], "confirm_no_sales": True, **CONFIRM}, headers=operator,
    ).json()

    assert one_flag.status_code == 422
    assert done["frozen"] == ["C200"]
    assert done["skipped"] == [{"client_code": "C999", "reason": "Only a client with no approved sales can have a nil return."}]
    nil_row = by_code(done["overview"], "C200")
    assert nil_row["status"] == "FROZEN" and nil_row["nil_return"] is True


# ---------- questions ----------
def test_a_note_question_is_listed_answered_and_unblocks_the_client(api: TestClient, books: Books) -> None:
    books.read(bill("S-1"), note())
    books.approve("S-1", "CN-1")
    operator = sign_in(api, "operator")

    blocked = by_code(api.post(url(f"/gstr1/refresh{QUERY}"), headers=operator).json())
    bad = api.post(url(f"/gstr1/C999/notes{QUERY}"), json={"answers": [{"type": "XYZ", "number": "CN-1", "against_b2cl": True}]}, headers=operator)
    ok = api.post(url(f"/gstr1/C999/notes{QUERY}"), json={"answers": [{"type": "CRN", "number": "CN-1", "against_b2cl": True}]}, headers=operator)
    nobody = api.post(url(f"/gstr1/C404/notes{QUERY}"), json={"answers": [{"type": "CRN", "number": "CN-1", "against_b2cl": True}]}, headers=operator)

    assert blocked["status"] == "BLOCKED" and blocked["unplaced_notes"] == [{"type": "CRN", "number": "CN-1"}]
    assert [blocker["code"] for blocker in blocked["blockers"]] == ["notes_need_answer"]
    assert bad.status_code == 422
    row = by_code(ok.json())
    assert ok.status_code == 200 and (row["status"], row["unplaced_notes"]) == ("READY", [])
    assert nobody.status_code == 404


def test_an_iff_file_is_only_for_a_quarterly_client_and_must_be_json(api: TestClient, books: Books, tmp_path: Path) -> None:
    operator = sign_in(api, "operator")

    monthly = api.post(url(f"/gstr1/C999/iff{QUERY}"), files={"file": ("iff.json", b"{}", "application/json")}, headers=operator)
    not_json = api.post(url(f"/gstr1/C999/iff{QUERY}"), files={"file": ("iff.exe", b"x")}, headers=operator)
    nobody = api.post(url(f"/gstr1/C404/iff{QUERY}"), files={"file": ("iff.json", b"{}")}, headers=operator)

    assert monthly.status_code == 422 and "not a quarterly filer" in monthly.json()["detail"]
    assert not_json.status_code == 422
    assert nobody.status_code == 404
