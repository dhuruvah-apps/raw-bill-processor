"""Bills: read, queue, correct, approve or reject, and look at the original."""
import logging
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from fastapi.responses import FileResponse

from gst_auto.api.deps import UNPROCESSABLE, Jobs, Operator, Viewer, exclusive
from gst_auto.api.jobs import AlreadyRunning
from gst_auto.api.params import Period, resolve_period, stored_file
from gst_auto.api.routers.jobs import job_out
from gst_auto.api.schemas import (
    ApprovalStatus,
    BillEditIn,
    BillOut,
    BillPage,
    ClientBillCounts,
    DecisionIn,
    JobOut,
    LineItemOut,
)
from gst_auto.core.secrets import missing_required_secrets
from gst_auto.models import Bill
from gst_auto.pipeline import bill_edit, bill_review, intake
from gst_auto.pipeline.bill_checks import NOTE_SEPARATOR, has_guess
from gst_auto.pipeline.gstr1_payload import UnplacedNoteError

router = APIRouter(prefix="/bills", tags=["bills"])
logger = logging.getLogger(__name__)
_period = resolve_period

def _bill_out(row: dict[str, str], period: str) -> BillOut:
    bill = Bill.from_row(row)
    amounts = bill.amounts
    return BillOut(
        record_hash=bill.record_hash, client_code=row.get("client_code", ""), client_gstin=row.get("client_gstin", ""), period=period,
        approval_status=_status(row.get("approval_status", "PENDING")), queued_at=row.get("queued_at", ""), operator=row.get("operator", ""),
        decided_at=row.get("decided_at", ""), rejection_reason=row.get("rejection_reason", ""),
        supply_direction=bill.supply_direction, voucher_type=bill.voucher_type, invoice_no=bill.invoice_no, invoice_date=bill.invoice_date,
        counterparty_gstin=bill.counterparty_gstin, counterparty_name=bill.counterparty_name, pos_state_code=bill.pos_state_code,
        hsn_sac=bill.hsn_sac, taxable_value=amounts.taxable_value, cgst=amounts.cgst, sgst=amounts.sgst, igst=amounts.igst,
        cess=amounts.cess, grand_total=amounts.grand_total, items=[LineItemOut(**asdict(item)) for item in bill.items],
        source_file=bill.source_file, review_notes=[note for note in bill.review_notes.split(NOTE_SEPARATOR) if note],
        needs_confirmation=has_guess(bill.review_notes), original_invoice_no=bill.original_invoice_no,
        original_invoice_date=bill.original_invoice_date, against_b2cl=bill.against_b2cl,
    )


def _status(value: str) -> ApprovalStatus:
    return "APPROVED" if value == "APPROVED" else "REJECTED" if value == "REJECTED" else "PENDING"


def _find(period: str, record_hash: str) -> dict[str, str]:
    for row in bill_review.queued_bill_rows(period, None):
        if row.get("record_hash") == record_hash:
            return row
    raise HTTPException(status.HTTP_404_NOT_FOUND, "There is no such bill in this period.")


def _need_secrets() -> None:
    """Reading bills needs the Gemini key; refuse early, as the desktop app does, instead of failing inside a job."""
    missing = missing_required_secrets()
    if missing:
        raise HTTPException(status.HTTP_409_CONFLICT, f"Set these first (PUT /settings/secrets): {', '.join(missing)}")


def _submit(jobs: Jobs, response: Response, kind: str, username: str, work: Callable[[], dict[str, object]]) -> JobOut:
    try:
        job = jobs.submit(kind, username, work)
    except AlreadyRunning as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, {"message": str(exc), "job_id": exc.job.id}) from exc
    response.status_code = status.HTTP_202_ACCEPTED
    response.headers["Location"] = f"/api/v1/jobs/{job.id}"
    return job_out(job)


# ---------- reading ----------
@router.get("", response_model=BillPage)
def list_bills(
    _: Viewer,
    period: Period = None,
    approval_status: Annotated[
        ApprovalStatus | Literal["ALL"], Query(description="Only bills with this status, or ALL for every bill."),
    ] = "PENDING",
    client_code: str | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> BillPage:
    """The bills in the period's approval queue, by default those waiting for a decision."""
    chosen = _period(period)
    rows = bill_review.queued_bill_rows(chosen, None if approval_status == "ALL" else approval_status)
    if client_code:
        rows = [row for row in rows if row.get("client_code", "").upper() == client_code.strip().upper()]
    return BillPage(total=len(rows), items=[_bill_out(row, chosen) for row in rows[offset : offset + limit]])


@router.get("/summary", response_model=list[ClientBillCounts])
def summary(_: Viewer, period: Period = None) -> list[ClientBillCounts]:
    """For every client: how many bills wait for review, are approved or were rejected. Only reads."""
    chosen = _period(period)
    result: list[ClientBillCounts] = []
    for code, gstin, period_dir in bill_review.client_periods(chosen):
        counts = bill_review.review_counts(period_dir)
        result.append(ClientBillCounts(
            client_code=code, client_gstin=gstin, waiting=counts.waiting, approved=counts.approved, rejected=counts.rejected,
        ))
    return result


@router.get("/{record_hash}", response_model=BillOut)
def get_bill(record_hash: str, _: Viewer, period: Period = None) -> BillOut:
    chosen = _period(period)
    return _bill_out(_find(chosen, record_hash), chosen)


@router.get("/{record_hash}/source")
def get_source(record_hash: str, _: Viewer, period: Period = None) -> FileResponse:
    """The file the bill was read from, to show beside its details. PDFs and images open in the browser."""
    chosen = _period(period)
    row = _find(chosen, record_hash)
    return stored_file(Path(row["period_dir"]) / "02_Processed" / "raw_archive", row.get("source_file", ""))


# ---------- background work ----------
@router.post("/process", response_model=JobOut, status_code=status.HTTP_202_ACCEPTED)
def process_bills(operator: Operator, jobs: Jobs, response: Response, period: Period = None) -> JobOut:
    """Read every file waiting in the clients' upload folders (this takes minutes), then queue the bills for review.
    Returns a job to poll at GET /jobs/{id}."""
    _need_secrets()
    chosen = _period(period)

    def work() -> dict[str, object]:
        intake.sweep_existing_backlog()
        bill_review.queue_processed_bills(chosen)
        return {"period": chosen, "pending": len(bill_review.pending_bill_rows(chosen))}

    return _submit(jobs, response, "process-bills", operator.username, work)


@router.post("/retry", response_model=JobOut, status_code=status.HTTP_202_ACCEPTED)
def retry_failed(operator: Operator, jobs: Jobs, response: Response, period: Period = None) -> JobOut:
    """Process the files that failed before once more, then queue what came out of them."""
    _need_secrets()
    chosen = _period(period)

    def work() -> dict[str, object]:
        still_failed = intake.retry_failed_files()
        bill_review.queue_processed_bills(chosen)
        return {"period": chosen, "still_failed": still_failed, "pending": len(bill_review.pending_bill_rows(chosen))}

    return _submit(jobs, response, "retry-bills", operator.username, work)


@router.post("/queue", dependencies=[Depends(exclusive)])
def queue_bills(_: Operator, period: Period = None) -> dict[str, int]:
    """Put bills that were read but are not in the approval queue yet into it. Quick; no job."""
    chosen = _period(period)
    bill_review.queue_processed_bills(chosen)
    return {"pending": len(bill_review.pending_bill_rows(chosen))}


# ---------- changing ----------
def _edit_error(exc: ValueError) -> HTTPException:
    message = str(exc)
    if "could not be found" in message:
        return HTTPException(status.HTTP_404_NOT_FOUND, message)
    if "still pending" in message or "already exists" in message:
        return HTTPException(status.HTTP_409_CONFLICT, message)
    return HTTPException(UNPROCESSABLE, message)


@router.patch("/{record_hash}", response_model=BillOut, dependencies=[Depends(exclusive)])
def edit_bill(record_hash: str, body: BillEditIn, operator: Operator, period: Period = None) -> BillOut:
    """Correct a pending bill's details, amounts or line items. Correcting the GSTIN or invoice number gives the bill a
    new `record_hash`, which is in the response. The amounts are checked against each other and nothing is saved when
    they do not add up."""
    chosen = _period(period)
    changes = {name: value for name, value in body.changes.model_dump(exclude_none=True).items()}
    if body.confirm_guess:
        changes[bill_edit.CONFIRM_GUESS] = "Y"
    items = None if body.items is None else [item.model_dump() for item in body.items]
    try:
        new_hash = bill_edit.update_bill(chosen, record_hash, changes, operator.username, items=items)
    except ValueError as exc:
        raise _edit_error(exc) from exc
    return _bill_out(_find(chosen, new_hash), chosen)


@router.post("/{record_hash}/decision", response_model=BillOut, dependencies=[Depends(exclusive)])
def decide(record_hash: str, body: DecisionIn, operator: Operator, period: Period = None) -> BillOut:
    """Approve or reject a bill. A bill with a guessed rate or HSN, or a note to an unregistered buyer that cannot be
    placed in the GSTR-1, is refused with 409 and a `code` saying what to do first."""
    chosen = _period(period)
    try:
        found = bill_review.decide_bill(chosen, record_hash, body.status, operator.username, body.reason)
    except bill_review.UnconfirmedGuessError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, {"code": "guess_unconfirmed", "message": str(exc)}) from exc
    except UnplacedNoteError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, {"code": "note_unplaced", "message": str(exc)}) from exc
    if not found:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "There is no such bill in this period.")
    return _bill_out(_find(chosen, record_hash), chosen)
