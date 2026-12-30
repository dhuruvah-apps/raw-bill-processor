"""Compliance checks: the GST error check, who has uploaded, and the practice overview."""
import csv
import logging
import tempfile
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response, status
from fastapi.responses import FileResponse

from gst_auto.api.deps import UNPROCESSABLE, Operator, Viewer, exclusive
from gst_auto.api.params import Period, resolve_period, stored_file
from gst_auto.api.schemas import (
    ClientHygieneOut,
    ClientOverviewOut,
    ClientUploadOut,
    FlaggedBillOut,
    HygieneReportOut,
    PracticeOverviewOut,
    UploadStatusOut,
)
from gst_auto.core import report_paths
from gst_auto.core.log_config import audit
from gst_auto.models import ClientOverview, HygieneReport, PracticeOverview, UploadStatusReport
from gst_auto.pipeline import hygiene, intake_status, practice_overview

router = APIRouter(prefix="/compliance", tags=["compliance"])
logger = logging.getLogger(__name__)
_period = resolve_period

EXPORT_HEADERS = (
    "Client code", "Client", "GSTIN", "Frequency", "Upload", "Waiting for review", "Approved", "Rejected", "Held",
    "GSTR-1", "GSTR-3B", "Open notices", "Priority", "Next step", "Count",
)
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _failure(exc: ValueError | OSError) -> HTTPException:
    return HTTPException(UNPROCESSABLE, str(exc))


# ---------- the GST error check ----------
def _hygiene_out(report: HygieneReport) -> HygieneReportOut:
    return HygieneReportOut(
        period=report.period, checked=report.checked, flagged=report.flagged, not_approved=report.not_approved,
        clients=[
            ClientHygieneOut(
                client_code=row.code, name=row.name, sales_ok=row.sales_ok, purchases_ok=row.purchases_ok, flagged=row.flagged,
                not_approved=row.not_approved, status=row.status,
            )
            for row in report.clients
        ],
        has_errors_list=report.exceptions_report is not None,
    )


def _errors_file(period: str) -> Path:
    return report_paths.period_report(period, report_paths.HYGIENE, f"all_hygiene_exceptions_{period}.csv")


@router.post("/gst-errors/check", response_model=HygieneReportOut, dependencies=[Depends(exclusive)])
def check_gst_errors(operator: Operator, period: Period = None) -> HygieneReportOut:
    """Check the approved bills of every client for GST errors. This rewrites each client's sales and purchase files
    that the returns are built from, and the list of flagged bills. Bills that are not approved yet are left out and
    counted."""
    chosen = _period(period)
    try:
        report = hygiene.run_hygiene_for_period(chosen, approved_only=True)
    except (ValueError, OSError) as exc:
        raise _failure(exc) from exc
    audit("gst error check", period=chosen, flagged=report.flagged, by=operator.username)
    return _hygiene_out(report)


@router.get("/gst-errors", response_model=list[FlaggedBillOut])
def flagged_bills(_: Viewer, period: Period = None) -> list[FlaggedBillOut]:
    """The bills the last check flagged, with what is wrong with each."""
    path = _errors_file(_period(period))
    if not path.exists():
        return []
    with open(path, encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    return [
        FlaggedBillOut(
            client_code=row.get("client_code", ""), legal_name=row.get("legal_name", ""), supply_direction=row.get("supply_direction", ""),
            voucher_type=row.get("voucher_type", ""), invoice_no=row.get("invoice_no", ""), invoice_date=row.get("invoice_date", ""),
            counterparty_gstin=row.get("counterparty_gstin", ""), counterparty_name=row.get("counterparty_name", ""),
            taxable_value=row.get("taxable_value", ""), grand_total=row.get("grand_total", ""),
            errors=[error.strip() for error in row.get("hygiene_errors", "").split(";") if error.strip()],
        )
        for row in rows
    ]


@router.get("/gst-errors/file")
def flagged_file(_: Viewer, period: Period = None) -> FileResponse:
    """The flagged bills as a CSV file."""
    path = _errors_file(_period(period))
    if not path.exists():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No bills are flagged for this period.")
    return stored_file(path.parent, path.name)


# ---------- who has uploaded ----------
def _upload_out(report: UploadStatusReport) -> UploadStatusOut:
    waiting = {client.code for client in intake_status.pending_uploads(report)}
    counts: dict[str, int] = {}
    for client in report.clients:
        counts[client.status] = counts.get(client.status, 0) + 1
    return UploadStatusOut(
        period=report.period, counts=counts,
        clients=[
            ClientUploadOut(
                client_code=row.code, name=row.name, gstin=row.gstin, frequency=row.frequency, files=row.files, clean=row.clean,
                exceptions=row.exceptions, status=row.status, email=row.email, needs_reminder=row.code in waiting,
            )
            for row in report.clients
        ],
    )


@router.post("/uploads/scan", response_model=UploadStatusOut, dependencies=[Depends(exclusive)])
def scan_uploads(operator: Operator, period: Period = None) -> UploadStatusOut:
    """Look in every client's folder and report who has uploaded for the period. This rewrites the follow-up list of
    clients with no uploads that the reminder emails are built from."""
    chosen = _period(period)
    try:
        report = intake_status.scan_intake_status(chosen)
    except (ValueError, OSError) as exc:
        raise _failure(exc) from exc
    audit("upload scan", period=chosen, clients=len(report.clients), by=operator.username)
    return _upload_out(report)


# ---------- the practice overview ----------
def _overview(period: str) -> PracticeOverview:
    try:
        return practice_overview.build_overview(period)
    except (ValueError, OSError) as exc:
        raise _failure(exc) from exc


def _priority(value: str) -> Literal["URGENT", "ATTENTION", "ON_TRACK", "DONE"]:
    for known in ("URGENT", "ATTENTION", "ON_TRACK", "DONE"):
        if value == known:
            return known
    raise ValueError(f"Unknown priority '{value}'.")


def _client_row(row: ClientOverview) -> ClientOverviewOut:
    return ClientOverviewOut(
        client_code=row.code, name=row.name, gstin=row.gstin, frequency=row.frequency, upload=row.upload, waiting=row.review.waiting,
        approved=row.review.approved, rejected=row.review.rejected, held=row.held, gstr1=row.gstr1, gstr3b=row.gstr3b,
        open_notices=row.open_notices, priority=_priority(row.priority), action=row.action, action_count=row.action_count,
    )


def _overview_out(overview: PracticeOverview) -> PracticeOverviewOut:
    return PracticeOverviewOut(
        period=overview.period, fy=overview.fy, counts={name: overview.count(name) for name in practice_overview.PRIORITIES},
        gstr1_filed=overview.gstr1_filed, gstr3b_filed=overview.gstr3b_filed, clients=[_client_row(row) for row in overview.clients],
    )


@router.get("/overview", response_model=PracticeOverviewOut, dependencies=[Depends(exclusive)])
def overview(_: Viewer, period: Period = None) -> PracticeOverviewOut:
    """Every client with where the period stands and what to do next, most urgent first. Building it refreshes the
    filing register, so while a background job has the files this answers 409 and can be tried again."""
    return _overview_out(_overview(_period(period)))


@router.get("/overview/export", dependencies=[Depends(exclusive)])
def export_overview(_: Viewer, period: Period = None) -> Response:
    """The overview as an Excel sheet."""
    chosen = _period(period)
    data = _overview(chosen)
    rows = [
        (
            row.code, row.name, row.gstin, row.frequency, row.upload, row.review.waiting, row.review.approved, row.review.rejected,
            row.held, row.gstr1, row.gstr3b, row.open_notices, row.priority, row.action, row.action_count,
        )
        for row in data.clients
    ]
    with tempfile.TemporaryDirectory() as folder:
        path = practice_overview.write_workbook(Path(folder) / f"practice_overview_{chosen}.xlsx", EXPORT_HEADERS, rows)
        content = path.read_bytes()
    return Response(
        content, media_type=XLSX, headers={"Content-Disposition": f'attachment; filename="practice_overview_{chosen}.xlsx"'},
    )
