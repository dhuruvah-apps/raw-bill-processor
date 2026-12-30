"""The compliance part of the REST API: GST error check, upload status and the practice overview."""
import io
from collections.abc import Iterator
from datetime import date
from typing import Any, Self

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from gst_auto.api.app import create_app
from gst_auto.api.ratelimit import login_limiter
from gst_auto.pipeline import bill_review, exception_review, hygiene, intake_status
from gst_auto.pipeline import filing_tracker_and_audit as ft
from gst_auto.pipeline import practice_overview as po
from tests.api_helpers import sign_in, url
from tests.sample_clients import DEMO_CLIENT, SECOND_CLIENT, Workspace, held_row, write_held
from tests.test_gstr1_prepare import PERIOD, Books, bill

QUERY = f"?period={PERIOD}"


@pytest.fixture(autouse=True)
def fresh_limiter() -> Iterator[None]:
    login_limiter.reset()
    yield
    login_limiter.reset()


@pytest.fixture
def practice(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> Iterator[Workspace]:
    for module in (hygiene, bill_review, exception_review, intake_status, po, ft):
        workspace.bind(module)

    class Frozen(date):
        @classmethod
        def today(cls) -> Self:
            return cls(2026, 12, 1)  # before either return falls due

    monkeypatch.setattr(ft, "date", Frozen)
    workspace.write_master(DEMO_CLIENT, SECOND_CLIENT)
    yield workspace


@pytest.fixture
def api(practice: Workspace) -> Iterator[TestClient]:
    with TestClient(create_app()) as client:
        yield client


# ---------- the GST error check ----------
def test_the_check_reports_each_client_and_lists_the_flagged_bills(api: TestClient, practice: Workspace) -> None:
    books = Books(practice)
    books.read(bill("S-1"), bill("S-2", invoice_date="2026-12-15"))  # the second is dated after the period
    books.approve("S-1", "S-2")
    operator = sign_in(api, "operator")
    viewer = sign_in(api, "viewer")

    report = api.post(url(f"/compliance/gst-errors/check{QUERY}"), headers=operator).json()
    flagged = api.get(url(f"/compliance/gst-errors{QUERY}"), headers=viewer).json()
    sent = api.get(url(f"/compliance/gst-errors/file{QUERY}"), headers=viewer)

    row = next(client for client in report["clients"] if client["client_code"] == "C999")
    assert (report["flagged"], report["checked"], report["has_errors_list"]) == (1, 2, True)
    assert (row["sales_ok"], row["flagged"], row["status"]) == (1, 1, "HYGIENE_REVIEW")
    assert [(item["client_code"], item["invoice_no"]) for item in flagged] == [("C999", "S-2")]
    assert flagged[0]["errors"] == ["FUTURE_INVOICE_DATE(2026-12-15)"]
    assert sent.status_code == 200 and b"S-2" in sent.content


def test_with_nothing_flagged_the_list_is_empty_and_the_file_is_404(api: TestClient, practice: Workspace) -> None:
    books = Books(practice)
    books.read(bill("S-1"))
    books.approve("S-1")
    operator = sign_in(api, "operator")

    report = api.post(url(f"/compliance/gst-errors/check{QUERY}"), headers=operator).json()

    assert report["flagged"] == 0 and report["has_errors_list"] is False
    assert api.get(url(f"/compliance/gst-errors{QUERY}"), headers=operator).json() == []
    assert api.get(url(f"/compliance/gst-errors/file{QUERY}"), headers=operator).status_code == 404


def test_a_viewer_can_read_the_flagged_list_but_not_run_the_checks(api: TestClient) -> None:
    viewer = sign_in(api, "viewer")

    assert api.get(url(f"/compliance/gst-errors{QUERY}"), headers=viewer).status_code == 200
    assert api.post(url(f"/compliance/gst-errors/check{QUERY}"), headers=viewer).status_code == 403
    assert api.post(url(f"/compliance/uploads/scan{QUERY}"), headers=viewer).status_code == 403


# ---------- who has uploaded ----------
def test_the_upload_scan_says_who_uploaded_and_who_needs_a_reminder(api: TestClient, practice: Workspace) -> None:
    folder = practice.period_dir(DEMO_CLIENT)
    archive = folder / "02_Processed" / "raw_archive"
    archive.mkdir(parents=True)
    (archive / "sales.csv").write_text("x", encoding="utf-8")
    practice.period_dir(SECOND_CLIENT)  # a folder with nothing in it
    operator = sign_in(api, "operator")

    report = api.post(url(f"/compliance/uploads/scan{QUERY}"), headers=operator).json()

    rows: dict[str, dict[str, Any]] = {row["client_code"]: row for row in report["clients"]}
    assert rows["C999"]["files"] == 1 and rows["C999"]["needs_reminder"] is False
    assert rows["C200"]["status"] == "PENDING_UPLOAD" and rows["C200"]["needs_reminder"] is True
    assert report["counts"]["PENDING_UPLOAD"] == 1 and sum(report["counts"].values()) == 2
    assert api.post(url("/compliance/uploads/scan?period=2026-11"), headers=operator).status_code == 422


# ---------- the practice overview ----------
def test_the_overview_says_where_each_client_stands_and_what_to_do_next(api: TestClient, practice: Workspace) -> None:
    folder = write_held(practice, DEMO_CLIENT, held_row("H-1"))
    archive = folder.parent / "02_Processed" / "raw_archive"
    archive.mkdir(parents=True)
    (archive / "bill.png").write_bytes(b"x")
    viewer = sign_in(api, "viewer")

    overview = api.get(url(f"/compliance/overview{QUERY}"), headers=viewer).json()

    rows: dict[str, dict[str, Any]] = {row["client_code"]: row for row in overview["clients"]}
    assert overview["period"] == PERIOD and overview["fy"] == "2026-27"
    assert (rows["C999"]["held"], rows["C999"]["action"], rows["C999"]["action_count"], rows["C999"]["priority"]) == (
        1, "FIX_EXCEPTIONS", 1, "ATTENTION",
    )
    assert (rows["C200"]["action"], rows["C200"]["priority"]) == ("CHASE_CLIENT", "ATTENTION")
    assert overview["counts"] == {"URGENT": 0, "ATTENTION": 2, "ON_TRACK": 0, "DONE": 0}
    assert (overview["gstr1_filed"], overview["gstr3b_filed"]) == (0, 0)
    assert api.get(url("/compliance/overview?period=2026-11"), headers=viewer).status_code == 422


def test_the_overview_can_be_downloaded_as_an_excel_sheet(api: TestClient) -> None:
    viewer = sign_in(api, "viewer")

    reply = api.get(url(f"/compliance/overview/export{QUERY}"), headers=viewer)

    assert reply.status_code == 200 and f'practice_overview_{PERIOD}.xlsx' in reply.headers["content-disposition"]
    sheet = load_workbook(io.BytesIO(reply.content)).active
    assert sheet is not None
    cells = [[str(cell.value) for cell in row] for row in sheet.iter_rows()]
    assert cells[0][:3] == ["Client code", "Client", "GSTIN"] and sorted(row[0] for row in cells[1:]) == ["C200", "C999"]
