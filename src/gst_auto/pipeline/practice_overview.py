"""Practice overview: where every client stands for a period, and what to do next.

One row per client: whether the bills have come in, how many wait for review, how many are held in Exceptions,
the state of the GSTR-1 and GSTR-3B filings, the open GST notices, and the next step with its priority. The most
urgent clients come first.

Everything is read from what the app already keeps. The one thing written is the filing register, which is
brought up to date the same way the filing tracker does it, so the filing statuses are current.
"""
from __future__ import annotations

import csv
from typing import TYPE_CHECKING

import pandas as pd

from gst_auto.core import data_paths, periods, report_paths
from gst_auto.core.periods import financial_year
from gst_auto.core.workspace import CLIENTS_DIR
from gst_auto.models import ClientOverview, FilingRow, NoticeRow, PracticeOverview, ReviewCounts
from gst_auto.pipeline import bill_review, exception_review, filing_tracker_and_audit, intake_status

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

BASE_DIR = CLIENTS_DIR
MASTER_CSV = data_paths.data_file("client_master.csv")

# How soon a client needs the operator, most urgent first
URGENT = "URGENT"
ATTENTION = "ATTENTION"
ON_TRACK = "ON_TRACK"
DONE = "DONE"
PRIORITIES = (URGENT, ATTENTION, ON_TRACK, DONE)

# The next step for a client
REPLY_NOTICE = "REPLY_NOTICE"  # a notice is overdue or due within a week
FILE_OVERDUE = "FILE_OVERDUE"  # a return is past its due date
CHASE_CLIENT = "CHASE_CLIENT"  # nothing uploaded yet
FIX_EXCEPTIONS = "FIX_EXCEPTIONS"  # bills held in Exceptions
REVIEW_BILLS = "REVIEW_BILLS"  # bills waiting for approval
FILE_RETURNS = "FILE_RETURNS"  # the data is ready; the returns are not filed yet
WATCH_NOTICE = "WATCH_NOTICE"  # a notice is open but not yet urgent
NOTHING = "NOTHING"  # all done

URGENT_NOTICE = ("OVERDUE", "URGENT")  # the start of a notice status that needs a reply now
NOT_UPLOADED = (intake_status.PENDING_UPLOAD, intake_status.FOLDER_MISSING)


def next_step(
    upload: str, review: ReviewCounts, held: int, filings: Sequence[FilingRow], notices: Sequence[NoticeRow]
) -> tuple[str, str, int]:
    """``(priority, action, count)``: the first thing that needs doing for a client, and how many items it covers."""
    open_notices = [notice for notice in notices if notice.is_open]
    urgent_notices = [notice for notice in open_notices if notice.status.startswith(URGENT_NOTICE)]
    overdue = [filing for filing in filings if filing.status == "OVERDUE"]
    unfiled = [filing for filing in filings if filing_tracker_and_audit.is_unfiled(filing.status)]

    if urgent_notices:
        return URGENT, REPLY_NOTICE, len(urgent_notices)
    if overdue:
        return URGENT, FILE_OVERDUE, len(overdue)
    if unfiled and upload in NOT_UPLOADED:
        return ATTENTION, CHASE_CLIENT, 0
    if held:
        return ATTENTION, FIX_EXCEPTIONS, held
    if review.waiting:
        return ATTENTION, REVIEW_BILLS, review.waiting
    if unfiled:
        return ON_TRACK, FILE_RETURNS, len(unfiled)
    if open_notices:
        return ON_TRACK, WATCH_NOTICE, len(open_notices)
    return DONE, NOTHING, 0


def _read_master() -> list[dict[str, str]]:
    if not MASTER_CSV.exists():
        raise FileNotFoundError(f"Missing {MASTER_CSV}. Add your clients under Master Data first.")
    with open(MASTER_CSV, encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def build_overview(period: str) -> PracticeOverview:
    """The overview for a period (MM-YYYY). Raises ValueError for a bad period, OSError when there is no master data."""
    if not periods.is_period(period):
        raise ValueError(f"'{period}' is not a period: use MM-YYYY, for example 11-2026.")
    fy = financial_year(period)
    clients = [
        (row.get("client_code", "").strip().upper(), row.get("legal_name", "").strip(),
         row.get("gstin", "").strip().upper(), row.get("filing_frequency", "").strip() or "Monthly")
        for row in _read_master()
    ]
    clients = [client for client in clients if client[0] and client[2]]

    # Read the folders before the filing register is refreshed: that creates each client's period folder
    folders = {gstin: BASE_DIR / f"{code}_{gstin}" / fy / period for code, _, gstin, _ in clients}
    uploads = {gstin: intake_status.upload_state(folder).status for gstin, folder in folders.items()}
    reviews = {gstin: bill_review.review_counts(folder) for gstin, folder in folders.items()}
    held = {gstin: exception_review.count_open_for(folder) for gstin, folder in folders.items()}
    tracker = filing_tracker_and_audit.load_tracker(period)

    rows: list[ClientOverview] = []
    for code, name, gstin, frequency in clients:
        filings = [filing for filing in tracker.filings if filing.gstin.upper() == gstin]
        notices = [notice for notice in tracker.notices if notice.gstin.upper() == gstin]
        priority, action, count = next_step(uploads[gstin], reviews[gstin], held[gstin], filings, notices)
        status = {filing.return_type: filing.status for filing in filings}
        rows.append(ClientOverview(
            code=code, name=name, gstin=gstin, frequency=frequency, upload=uploads[gstin], review=reviews[gstin],
            held=held[gstin], gstr1=status.get("GSTR1", ""), gstr3b=status.get("GSTR3B", ""),
            open_notices=sum(notice.is_open for notice in notices), priority=priority, action=action,
            action_count=count, folder=folders[gstin],
        ))
    rows.sort(key=lambda row: (PRIORITIES.index(row.priority), row.code))
    return PracticeOverview(period, fy, rows)


def workbook_path(period: str) -> Path:
    return report_paths.period_report(period, report_paths.DASHBOARD, f"practice_overview_{period}.xlsx")


def write_workbook(path: Path, headers: Sequence[str], rows: Sequence[Sequence[str | int]]) -> Path:
    """Save the table as an Excel sheet, with the same headings and wording as on the screen."""
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(list(rows), columns=list(headers)).to_excel(path, sheet_name="Practice overview", index=False)
    return path
