"""The exceptions part of the REST API: held bills and failed files."""
from collections.abc import Iterator

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from gst_auto.api.app import create_app
from gst_auto.api.ratelimit import login_limiter
from gst_auto.core import exceptions_util
from gst_auto.pipeline import bill_review, exception_review, intake
from tests.api_helpers import sign_in, url
from tests.sample_clients import DEMO_CLIENT, HELD_PERIOD, HELD_VENDOR_GSTIN, SECOND_CLIENT, Workspace, held_row, write_held

A, B = DEMO_CLIENT["gstin"], SECOND_CLIENT["gstin"]
PERIOD = f"?period={HELD_PERIOD}"


@pytest.fixture(autouse=True)
def fresh_limiter() -> Iterator[None]:
    login_limiter.reset()
    yield
    login_limiter.reset()


@pytest.fixture
def api(workspace: Workspace) -> Iterator[TestClient]:
    workspace.bind(bill_review)
    workspace.bind(intake)
    workspace.write_master(DEMO_CLIENT, SECOND_CLIENT)
    for master in (DEMO_CLIENT, SECOND_CLIENT):
        workspace.period_dir(master)
    with TestClient(create_app()) as client:
        yield client


def archive(workspace: Workspace, client: dict[str, str], name: str = "bill.png") -> None:
    folder = workspace.period_dir(client) / "02_Processed" / "raw_archive"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(b"original bill")


def failure(workspace: Workspace, name: str = "scan.pdf", content: bytes = b"unreadable") -> None:
    folder = workspace.period_dir(DEMO_CLIENT) / "03_Exceptions"
    folder.mkdir(exist_ok=True)
    (folder / f"FAILED_{name}").write_bytes(content)
    exceptions_util.record_intake_failure(folder, name, "No invoice was found in this file.")


# ---------- reading ----------
def test_held_bills_failed_files_counts_and_targets_are_listed(api: TestClient, workspace: Workspace) -> None:
    write_held(
        workspace, DEMO_CLIENT, held_row("INV-1"),
        held_row("INV-2", seller_gstin=B, buyer_gstin=HELD_VENDOR_GSTIN, exception_reason="WRONG_CLIENT; MATH_MISMATCH(calc=1180.00,doc=2000.00)"),
    )
    failure(workspace)
    viewer = sign_in(api, "viewer")

    held = api.get(url(f"/exceptions/bills{PERIOD}"), headers=viewer).json()
    files = api.get(url(f"/exceptions/files{PERIOD}"), headers=viewer).json()
    counts = api.get(url(f"/exceptions/summary{PERIOD}"), headers=viewer).json()
    targets = api.get(url(f"/exceptions/targets{PERIOD}"), headers=viewer).json()
    none_for_b = api.get(url(f"/exceptions/bills{PERIOD}&client_code=C200"), headers=viewer).json()

    assert [bill["invoice_no"] for bill in held] == ["INV-1", "INV-2"]
    assert held[0]["reason_codes"] == ["MISSING_INVOICE_NO"] and held[0]["reason_text"] == "The invoice number is missing"
    assert held[1]["reason_codes"] == ["WRONG_CLIENT", "MATH_MISMATCH(calc=1180.00,doc=2000.00)"]
    assert held[1]["suggested_target"] == "C200" and held[0]["suggested_target"] is None
    assert files == [{"client_code": "C999", "source_file": "scan.pdf", "error": "No invoice was found in this file.", "has_file": True}]
    assert counts == {"held_bills": 2, "failed_files": 1, "total": 3}
    assert [target["client_code"] for target in targets] == ["C999", "C200"]
    assert none_for_b == []
    assert api.get(url("/exceptions/summary?period=2026-11"), headers=viewer).status_code == 422


def test_a_viewer_can_look_but_not_act(api: TestClient, workspace: Workspace) -> None:
    bill = held_row("INV-1")
    write_held(workspace, DEMO_CLIENT, bill)
    viewer = sign_in(api, "viewer")
    base = f"/exceptions/bills/C999/{bill['record_hash']}"

    assert api.post(url(f"{base}/release{PERIOD}"), json={}, headers=viewer).status_code == 403
    assert api.post(url(f"{base}/move{PERIOD}"), json={"target_code": "C200"}, headers=viewer).status_code == 403
    assert api.post(url(f"{base}/discard{PERIOD}"), json={"reason": "dup"}, headers=viewer).status_code == 403
    assert api.post(url(f"/exceptions/files/C999/discard{PERIOD}"), json={"source_file": "x", "reason": "x"}, headers=viewer).status_code == 403


# ---------- release ----------
def test_a_held_bill_is_corrected_released_and_shows_up_for_review(api: TestClient, workspace: Workspace) -> None:
    bill = held_row("", exception_reason="MISSING_INVOICE_NO")
    write_held(workspace, DEMO_CLIENT, bill)
    operator = sign_in(api, "operator")
    path = url(f"/exceptions/bills/C999/{bill['record_hash']}/release{PERIOD}")

    still_wrong = api.post(path, json={}, headers=operator)
    released = api.post(path, json={"changes": {"invoice_no": "INV-77"}}, headers=operator)

    assert still_wrong.status_code == 422
    assert still_wrong.json()["detail"]["reasons"] == ["The invoice number is missing"]
    assert released.status_code == 200
    queued = api.get(url(f"/bills{PERIOD}"), headers=operator).json()
    assert [item["invoice_no"] for item in queued["items"]] == ["INV-77"]  # queued at once, as the desktop app does
    assert api.get(url(f"/exceptions/bills{PERIOD}"), headers=operator).json() == []
    log = pd.read_csv(workspace.period_dir() / "03_Exceptions" / exception_review.ACTION_LOG, dtype=str, keep_default_na=False)
    assert log["action"].tolist() == ["RELEASED"] and log["operator"].tolist() == ["operator-user"]


def test_releasing_a_bill_that_is_not_held_is_404_and_an_unknown_field_is_refused(api: TestClient, workspace: Workspace) -> None:
    bill = held_row("", exception_reason="MISSING_INVOICE_NO")
    write_held(workspace, DEMO_CLIENT, bill)
    operator = sign_in(api, "operator")

    gone = api.post(url(f"/exceptions/bills/C999/nope/release{PERIOD}"), json={}, headers=operator)
    odd = api.post(url(f"/exceptions/bills/C999/{bill['record_hash']}/release{PERIOD}"), json={"changes": {"record_hash": "x"}}, headers=operator)
    direction = api.post(
        url(f"/exceptions/bills/C999/{bill['record_hash']}/release{PERIOD}"), json={"changes": {"supply_direction": "MAYBE"}}, headers=operator,
    )

    assert gone.status_code == 404 and odd.status_code == 422 and direction.status_code == 422


# ---------- move ----------
def test_a_bill_in_the_wrong_clients_folder_is_moved_to_the_right_one(api: TestClient, workspace: Workspace) -> None:
    bill = held_row("INV-7", seller_gstin=B, buyer_gstin=HELD_VENDOR_GSTIN, exception_reason="WRONG_CLIENT")
    write_held(workspace, DEMO_CLIENT, bill)
    archive(workspace, DEMO_CLIENT)
    operator = sign_in(api, "operator")
    path = url(f"/exceptions/bills/C999/{bill['record_hash']}/move{PERIOD}")

    same = api.post(path, json={"target_code": "C999"}, headers=operator)
    unknown = api.post(path, json={"target_code": "C404"}, headers=operator)
    moved = api.post(path, json={"target_code": "C200"}, headers=operator)

    assert same.status_code == 422 and unknown.status_code == 404
    assert moved.status_code == 200 and moved.json()["target_code"] == "C200" and moved.json()["released"] is True
    for_b = api.get(url(f"/bills{PERIOD}&client_code=C200"), headers=operator).json()
    assert [(item["invoice_no"], item["supply_direction"]) for item in for_b["items"]] == [("INV-7", "SALES")]
    assert api.get(url(f"/exceptions/bills{PERIOD}"), headers=operator).json() == []


def test_a_bill_that_does_not_belong_to_the_target_is_refused(api: TestClient, workspace: Workspace) -> None:
    bill = held_row("INV-8", exception_reason="WRONG_CLIENT")  # printed GSTINs: the vendor and C999 only
    write_held(workspace, DEMO_CLIENT, bill)
    operator = sign_in(api, "operator")

    reply = api.post(url(f"/exceptions/bills/C999/{bill['record_hash']}/move{PERIOD}"), json={"target_code": "C200"}, headers=operator)

    assert reply.status_code == 422 and "does not belong" in reply.json()["detail"]


# ---------- discard ----------
def test_discarding_needs_a_reason_and_logs_it_and_keeps_the_original(api: TestClient, workspace: Workspace) -> None:
    bill = held_row("INV-1")
    write_held(workspace, DEMO_CLIENT, bill)
    archive(workspace, DEMO_CLIENT)
    operator = sign_in(api, "operator")
    path = url(f"/exceptions/bills/C999/{bill['record_hash']}/discard{PERIOD}")

    no_reason = api.post(path, json={"reason": ""}, headers=operator)
    discarded = api.post(path, json={"reason": "a duplicate"}, headers=operator)
    again = api.post(path, json={"reason": "a duplicate"}, headers=operator)

    assert no_reason.status_code == 422 and discarded.status_code == 204 and again.status_code == 404
    assert (workspace.period_dir() / "02_Processed" / "raw_archive" / "bill.png").exists()
    log = pd.read_csv(workspace.period_dir() / "03_Exceptions" / exception_review.ACTION_LOG, dtype=str, keep_default_na=False)
    assert log["note"].tolist() == ["a duplicate"]


# ---------- files ----------
def test_a_failed_file_can_be_looked_at_and_discarded_and_a_name_cannot_point_elsewhere(api: TestClient, workspace: Workspace) -> None:
    failure(workspace)
    (workspace.period_dir() / "secret.pdf").write_bytes(b"not for you")
    operator = sign_in(api, "operator")

    seen = api.get(url(f"/exceptions/files/C999/source{PERIOD}&source_file=scan.pdf"), headers=operator)
    escaped = api.get(url(f"/exceptions/files/C999/source{PERIOD}&source_file=../../secret.pdf"), headers=operator)
    discarded = api.post(url(f"/exceptions/files/C999/discard{PERIOD}"), json={"source_file": "scan.pdf", "reason": "not a bill"}, headers=operator)

    assert seen.status_code == 200 and seen.content == b"unreadable" and seen.headers["content-type"] == "application/pdf"
    assert escaped.status_code == 404
    assert discarded.status_code == 204
    assert (workspace.period_dir() / "03_Exceptions" / "discarded" / "scan.pdf").read_bytes() == b"unreadable"
    assert api.get(url(f"/exceptions/files{PERIOD}"), headers=operator).json() == []
    again = api.post(url(f"/exceptions/files/C999/discard{PERIOD}"), json={"source_file": "scan.pdf", "reason": "x"}, headers=operator)
    assert again.status_code == 404


def test_the_original_of_a_held_bill_is_served_from_the_archive(api: TestClient, workspace: Workspace) -> None:
    bill = held_row("INV-1", source_file="photo.png")
    write_held(workspace, DEMO_CLIENT, bill)
    archive(workspace, DEMO_CLIENT, "photo.png")
    viewer = sign_in(api, "viewer")

    reply = api.get(url(f"/exceptions/bills/C999/{bill['record_hash']}/source{PERIOD}"), headers=viewer)

    assert reply.status_code == 200 and reply.content == b"original bill" and reply.headers["content-type"] == "image/png"
    assert api.get(url(f"/exceptions/bills/C999/nope/source{PERIOD}"), headers=viewer).status_code == 404
