"""Tests for the practice overview: the next-step rules, the per-client counts and the whole build."""
from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING, Self

import pytest
from openpyxl import load_workbook

from gst_auto.models import FilingRow, NoticeRow, ReviewCounts
from gst_auto.pipeline import bill_review, exception_review, intake_status
from gst_auto.pipeline import filing_tracker_and_audit as ft
from gst_auto.pipeline import practice_overview as po
from tests.sample_clients import DEMO_CLIENT, SECOND_CLIENT, held_row, write_held

if TYPE_CHECKING:
    from pathlib import Path

    from tests.sample_clients import Workspace

PERIOD = "11-2026"  # returns fall due on 11 and 20 December 2026
NOTHING_WAITING = ReviewCounts(0, 0, 0)


def freeze(monkeypatch: pytest.MonkeyPatch, day: date) -> None:
    class Frozen(date):
        @classmethod
        def today(cls) -> Self:
            return cls(day.year, day.month, day.day)

    monkeypatch.setattr(ft, "date", Frozen)


@pytest.fixture
def practice(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> Workspace:
    for module in (po, intake_status, bill_review, exception_review, ft):
        workspace.bind(module)
    freeze(monkeypatch, date(2026, 12, 1))  # before either return is due
    workspace.write_master(DEMO_CLIENT, SECOND_CLIENT)
    return workspace


def filing(status: str, return_type: str = "GSTR1") -> FilingRow:
    return FilingRow("C1", "Demo", "G1", PERIOD, return_type, "2026-12-11", status, "", "", 0.0)


def notice(status: str) -> NoticeRow:
    return NoticeRow("ZD1", "C1", "Demo", "G1", "ASMT-10", "2026-12-20", 3, status, 0.0, "", "")


# ---------- the next-step rules ----------
@pytest.mark.parametrize(
    ("upload", "review", "held", "filings", "notices", "expected"),
    [
        pytest.param(
            intake_status.READY, ReviewCounts(4, 0, 0), 5, [filing("PENDING")], [notice("OVERDUE(3d)")],
            (po.URGENT, po.REPLY_NOTICE, 1), id="an overdue notice comes before everything",
        ),
        pytest.param(
            intake_status.READY, NOTHING_WAITING, 0, [filing("PENDING")], [notice("URGENT_(2d_left)"), notice("OVERDUE(1d)")],
            (po.URGENT, po.REPLY_NOTICE, 2), id="every urgent notice is counted",
        ),
        pytest.param(
            intake_status.PENDING_UPLOAD, NOTHING_WAITING, 0, [filing("OVERDUE"), filing("PENDING", "GSTR3B")], [],
            (po.URGENT, po.FILE_OVERDUE, 1), id="an overdue return comes before chasing the client",
        ),
        pytest.param(
            intake_status.PENDING_UPLOAD, NOTHING_WAITING, 0, [filing("PENDING")], [],
            (po.ATTENTION, po.CHASE_CLIENT, 0), id="nothing uploaded",
        ),
        pytest.param(
            intake_status.FOLDER_MISSING, NOTHING_WAITING, 0, [filing("PENDING")], [],
            (po.ATTENTION, po.CHASE_CLIENT, 0), id="no folder yet counts as nothing uploaded",
        ),
        pytest.param(
            intake_status.PENDING_UPLOAD, NOTHING_WAITING, 0, [filing("FILED_ON_TIME")], [],
            (po.DONE, po.NOTHING, 0), id="a client who has filed is not chased",
        ),
        pytest.param(
            intake_status.NEEDS_REVIEW, ReviewCounts(3, 0, 0), 2, [filing("PENDING")], [],
            (po.ATTENTION, po.FIX_EXCEPTIONS, 2), id="held bills come before bills to review",
        ),
        pytest.param(
            intake_status.READY, ReviewCounts(3, 1, 0), 0, [filing("PENDING")], [],
            (po.ATTENTION, po.REVIEW_BILLS, 3), id="bills waiting for approval",
        ),
        pytest.param(
            intake_status.READY, ReviewCounts(0, 4, 0), 0, [filing("PENDING"), filing("FILED_LATE", "GSTR3B")], [],
            (po.ON_TRACK, po.FILE_RETURNS, 1), id="data ready, return not filed",
        ),
        pytest.param(
            intake_status.READY, ReviewCounts(0, 4, 0), 0, [filing("FILED_ON_TIME")], [notice("OPEN(20d_left)")],
            (po.ON_TRACK, po.WATCH_NOTICE, 1), id="only a notice that is not urgent yet",
        ),
        pytest.param(
            intake_status.READY, ReviewCounts(0, 4, 0), 0, [filing("FILED_ON_TIME")], [notice("REPLIED_CLOSED")],
            (po.DONE, po.NOTHING, 0), id="a replied notice is closed",
        ),
        pytest.param(
            intake_status.READY, ReviewCounts(0, 4, 0), 0, [filing("OPTIONAL", "IFF"), filing("PAY_IF_DUE", "PMT06")], [],
            (po.DONE, po.NOTHING, 0), id="an optional IFF and a conditional payment are not returns to file",
        ),
    ],
)
def test_the_first_thing_that_needs_doing_is_chosen(
    upload: str, review: ReviewCounts, held: int, filings: list[FilingRow], notices: list[NoticeRow],
    expected: tuple[str, str, int],
) -> None:
    assert po.next_step(upload, review, held, filings, notices) == expected


# ---------- counts for one client ----------
def test_bills_are_counted_as_waiting_approved_or_rejected(tmp_path: Path) -> None:
    processed = tmp_path / "02_Processed"
    processed.mkdir()
    (processed / "canonical_ready.csv").write_text("record_hash\nh1\nh2\nh3\nh4\n", encoding="utf-8")
    (processed / bill_review.QUEUE_FILE).write_text(
        "record_hash,approval_status\nh1,APPROVED\nh2,REJECTED\nh3,PENDING\n", encoding="utf-8"
    )

    assert bill_review.review_counts(tmp_path) == ReviewCounts(waiting=2, approved=1, rejected=1)  # h3 and not-yet-queued h4
    assert not (processed / "bill_approval_queue.csv.tmp").exists()  # read only


def test_a_client_with_no_bills_has_nothing_to_review(tmp_path: Path) -> None:
    assert bill_review.review_counts(tmp_path) == NOTHING_WAITING
    (tmp_path / "02_Processed").mkdir()
    (tmp_path / "02_Processed" / "canonical_ready.csv").write_text("", encoding="utf-8")
    assert bill_review.review_counts(tmp_path) == NOTHING_WAITING


def test_held_bills_are_counted_the_way_the_exceptions_screen_counts_them(practice: Workspace) -> None:
    write_held(practice, DEMO_CLIENT, held_row("A-1"), held_row("A-2"))
    folder = practice.period_dir(DEMO_CLIENT)

    assert exception_review.count_open_for(folder) == 2
    assert exception_review.count_open_for(practice.period_dir(SECOND_CLIENT)) == 0
    assert exception_review.count_open(PERIOD) == 2


# ---------- the whole overview ----------
def test_each_client_gets_a_row_with_what_to_do_next(practice: Workspace) -> None:
    write_held(practice, SECOND_CLIENT, held_row("B-1", client_gstin=SECOND_CLIENT["gstin"]))
    archive = practice.period_dir(SECOND_CLIENT) / "02_Processed" / "raw_archive"
    archive.mkdir(parents=True)
    (archive / "bill.png").write_bytes(b"x")  # the file the held bill was read from

    overview = po.build_overview(PERIOD)

    assert overview.period == PERIOD
    assert overview.fy == "2026-27"
    rows = {row.code: row for row in overview.clients}
    assert (rows["C200"].upload, rows["C200"].held, rows["C200"].action, rows["C200"].action_count) == (
        intake_status.NEEDS_REVIEW, 1, po.FIX_EXCEPTIONS, 1)
    assert (rows["C999"].upload, rows["C999"].action, rows["C999"].priority) == (
        intake_status.FOLDER_MISSING, po.CHASE_CLIENT, po.ATTENTION)
    assert (rows["C999"].gstr1, rows["C999"].gstr3b, rows["C999"].open_notices) == ("PENDING", "PENDING", 0)
    assert rows["C999"].folder == practice.period_dir(DEMO_CLIENT)
    assert [row.code for row in overview.clients] == ["C200", "C999"]  # equal priority: by client code


def test_the_most_urgent_clients_come_first_and_filed_clients_are_done(
    practice: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    freeze(monkeypatch, date(2026, 12, 25))  # both returns are now overdue
    first = po.build_overview(PERIOD)
    assert [(row.code, row.priority, row.action) for row in first.clients] == [
        ("C200", po.URGENT, po.FILE_OVERDUE), ("C999", po.URGENT, po.FILE_OVERDUE)]

    ft.log_arn_entry(DEMO_CLIENT["gstin"], PERIOD, "GSTR1", "arn-1", "2026-12-10")
    ft.log_arn_entry(DEMO_CLIENT["gstin"], PERIOD, "GSTR3B", "arn-2", "2026-12-15")
    second = po.build_overview(PERIOD)

    assert [(row.code, row.priority, row.action) for row in second.clients] == [
        ("C200", po.URGENT, po.FILE_OVERDUE), ("C999", po.DONE, po.NOTHING)]
    assert (second.count(po.URGENT), second.count(po.DONE)) == (1, 1)
    assert (second.gstr1_filed, second.gstr3b_filed) == (1, 1)
    assert second.clients[1].gstr1 == "FILED_ON_TIME"


def test_a_notice_due_this_week_makes_the_client_urgent(practice: Workspace) -> None:
    ft.log_portal_notice(DEMO_CLIENT["gstin"], "ASMT-10", "ZD01", "2026-11-01", due_date_str="2026-12-03")

    overview = po.build_overview(PERIOD)

    row = next(row for row in overview.clients if row.code == "C999")
    assert (row.priority, row.action, row.action_count, row.open_notices) == (po.URGENT, po.REPLY_NOTICE, 1, 1)
    other = next(row for row in overview.clients if row.code == "C200")
    assert (other.open_notices, other.action) == (0, po.CHASE_CLIENT)  # the notice is the other client's


def test_clients_without_a_gstin_are_left_out(practice: Workspace) -> None:
    practice.write_master(DEMO_CLIENT, {**SECOND_CLIENT, "gstin": ""})

    assert [row.code for row in po.build_overview(PERIOD).clients] == ["C999"]


def test_a_bad_period_or_missing_master_data_is_refused(practice: Workspace) -> None:
    with pytest.raises(ValueError, match="MM-YYYY"):
        po.build_overview("13-2026")

    practice.patched["MASTER_CSV"].unlink()
    with pytest.raises(FileNotFoundError):
        po.build_overview(PERIOD)


def test_the_table_is_saved_as_a_workbook(practice: Workspace) -> None:
    path = po.workbook_path(PERIOD)

    saved = po.write_workbook(path, ["Client", "Priority"], [["C200 - Second Ltd", "Urgent"], ["C999 - Demo", "On track"]])

    assert saved == path
    assert path.parent.name == "10_Dashboard"
    sheet = load_workbook(path).active
    assert sheet is not None
    assert [list(row) for row in sheet.iter_rows(values_only=True)] == [
        ["Client", "Priority"], ["C200 - Second Ltd", "Urgent"], ["C999 - Demo", "On track"]]
