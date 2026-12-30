"""Held bills and failed files: bills that could not go straight to review, and what the operator can do about them."""
import logging
from dataclasses import asdict
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Response, status
from fastapi.responses import FileResponse

from gst_auto.api.deps import UNPROCESSABLE, Operator, Viewer, exclusive
from gst_auto.api.params import Period, resolve_period, stored_file
from gst_auto.api.schemas import (
    DiscardFileIn,
    DiscardIn,
    ExceptionCounts,
    FailedFileOut,
    HeldBillOut,
    LineItemOut,
    MoveIn,
    MoveOut,
    MoveTarget,
    ReleaseIn,
    ReleaseOut,
)
from gst_auto.core.log_config import audit
from gst_auto.models import HeldBill
from gst_auto.pipeline import bill_review, exception_review

router = APIRouter(prefix="/exceptions", tags=["exceptions"])
logger = logging.getLogger(__name__)
_period = resolve_period


def _held_out(held: HeldBill, period: str) -> HeldBillOut:
    bill = held.bill
    amounts = bill.amounts
    return HeldBillOut(
        client_code=held.client_code, record_hash=held.record_hash,
        reason_codes=[code.strip() for code in held.exception_reason.split(";") if code.strip()], reason_text=held.reason_text,
        supply_direction=bill.supply_direction, voucher_type=bill.voucher_type, invoice_no=bill.invoice_no, invoice_date=bill.invoice_date,
        counterparty_gstin=bill.counterparty_gstin, counterparty_name=bill.counterparty_name, seller_gstin=bill.seller_gstin,
        buyer_gstin=bill.buyer_gstin, seller_name=bill.seller_name, buyer_name=bill.buyer_name, pos_state_code=bill.pos_state_code,
        hsn_sac=bill.hsn_sac, taxable_value=amounts.taxable_value, cgst=amounts.cgst, sgst=amounts.sgst, igst=amounts.igst,
        cess=amounts.cess, grand_total=amounts.grand_total, items=[LineItemOut(**asdict(item)) for item in bill.items],
        source_file=bill.source_file, suggested_target=exception_review.suggest_target(period, held),
    )


def _fail(exc: ValueError) -> HTTPException:
    """404 for something already handled, 409 for a clash, else 422. A refused release carries its list of reasons."""
    message = str(exc)
    if "could not be found" in message or "not found" in message:
        return HTTPException(status.HTTP_404_NOT_FOUND, message)
    if "already" in message:
        return HTTPException(status.HTTP_409_CONFLICT, message)
    if message.startswith("The bill still cannot be released"):
        head, *lines = message.splitlines()
        return HTTPException(UNPROCESSABLE, {"message": head.rstrip(":"), "reasons": [line.removeprefix("- ") for line in lines]})
    return HTTPException(UNPROCESSABLE, message)


def _held(period: str, client_code: str, record_hash: str) -> HeldBill:
    for held in exception_review.list_exceptions(period):
        if held.client_code == client_code and held.record_hash == record_hash:
            return held
    raise HTTPException(status.HTTP_404_NOT_FOUND, "The held bill could not be found. It may already have been handled.")


# ---------- reading ----------
@router.get("/summary", response_model=ExceptionCounts)
def counts(_: Viewer, period: Period = None) -> ExceptionCounts:
    """How many held bills and failed files wait for the operator (the desktop app's Exceptions button)."""
    chosen = _period(period)
    bills, files = len(exception_review.list_exceptions(chosen)), len(exception_review.list_failed_files(chosen))
    return ExceptionCounts(held_bills=bills, failed_files=files, total=bills + files)


@router.get("/bills", response_model=list[HeldBillOut])
def list_held(_: Viewer, period: Period = None, client_code: str | None = None) -> list[HeldBillOut]:
    """Bills held back at intake, with why, and the client each probably belongs to."""
    chosen = _period(period)
    held = exception_review.list_exceptions(chosen)
    if client_code:
        held = [item for item in held if item.client_code.upper() == client_code.strip().upper()]
    return [_held_out(item, chosen) for item in held]


@router.get("/files", response_model=list[FailedFileOut])
def list_failed(_: Viewer, period: Period = None, client_code: str | None = None) -> list[FailedFileOut]:
    """Files that could not be read at all."""
    rows = exception_review.list_failed_files(_period(period))
    if client_code:
        rows = [row for row in rows if row["client_code"].upper() == client_code.strip().upper()]
    return [
        FailedFileOut(client_code=row["client_code"], source_file=row.get("source_file", ""), error=row.get("error", ""), has_file=bool(row.get("has_file")))
        for row in rows
    ]


@router.get("/targets", response_model=list[MoveTarget])
def targets(_: Viewer, period: Period = None) -> list[MoveTarget]:
    """The clients a held bill can be moved to."""
    return [MoveTarget(client_code=code, gstin=gstin) for code, gstin in exception_review.move_targets(_period(period))]


@router.get("/bills/{client_code}/{record_hash}/source")
def held_source(client_code: str, record_hash: str, _: Viewer, period: Period = None) -> FileResponse:
    """The original file of a held bill, from the client's archive."""
    held = _held(_period(period), client_code, record_hash)
    return stored_file(held.period_dir / exception_review.PROCESSED_DIR / "raw_archive", held.bill.source_file)


@router.get("/files/{client_code}/source")
def failed_source(client_code: str, source_file: str, _: Viewer, period: Period = None) -> FileResponse:
    """The failed copy of a file that could not be read (while it is still in the Exceptions folder)."""
    for row in exception_review.list_failed_files(_period(period)):
        if row["client_code"] == client_code and row.get("source_file") == source_file:
            return stored_file(Path(row["period_dir"]) / exception_review.EXCEPTIONS_DIR, f"FAILED_{Path(source_file).name}")
    raise HTTPException(status.HTTP_404_NOT_FOUND, "The failed file could not be found.")


# ---------- acting ----------
@router.post("/bills/{client_code}/{record_hash}/release", response_model=ReleaseOut, dependencies=[Depends(exclusive)])
def release(client_code: str, record_hash: str, body: ReleaseIn, operator: Operator, period: Period = None) -> ReleaseOut:
    """Correct a held bill and release it to review. It must then pass every check a fresh bill passes; if it does
    not, the 422 lists what is still wrong and nothing changes. The released bill appears in `GET /bills`."""
    chosen = _period(period)
    changes = dict(body.changes.model_dump(exclude_none=True).items())
    if body.confirm_guess:
        changes["confirm_guess"] = "Y"
    items = None if body.items is None else [item.model_dump() for item in body.items]
    try:
        new_hash = exception_review.release_exception(chosen, client_code, record_hash, changes, operator.username, items)
    except ValueError as exc:
        raise _fail(exc) from exc
    bill_review.queue_processed_bills(chosen)  # as the desktop app does, so it shows up for review at once
    audit("held bill released", client=client_code, period=chosen, bill=new_hash[:12], by=operator.username)
    return ReleaseOut(record_hash=new_hash)


@router.post("/bills/{client_code}/{record_hash}/move", response_model=MoveOut, dependencies=[Depends(exclusive)])
def move(client_code: str, record_hash: str, body: MoveIn, operator: Operator, period: Period = None) -> MoveOut:
    """Move a bill that was dropped into the wrong client's folder to the client whose GSTIN is printed on it."""
    chosen = _period(period)
    try:
        result = exception_review.move_exception(chosen, client_code, record_hash, body.target_code, operator.username)
    except ValueError as exc:
        raise _fail(exc) from exc
    bill_review.queue_processed_bills(chosen)
    audit("held bill moved", client=client_code, to=body.target_code, period=chosen, by=operator.username)
    return MoveOut(record_hash=result.record_hash, target_code=result.target_code, released=result.released, reasons=list(result.reasons))


@router.post("/bills/{client_code}/{record_hash}/discard", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(exclusive)])
def discard(client_code: str, record_hash: str, body: DiscardIn, operator: Operator, period: Period = None) -> Response:
    """Throw away a held bill that is not a real invoice, is a duplicate or was dropped in by mistake. The reason is
    logged and the archived original stays."""
    try:
        exception_review.discard_exception(_period(period), client_code, record_hash, body.reason, operator.username)
    except ValueError as exc:
        raise _fail(exc) from exc
    audit("held bill discarded", client=client_code, bill=record_hash[:12], by=operator.username)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/files/{client_code}/discard", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(exclusive)])
def discard_file(client_code: str, body: DiscardFileIn, operator: Operator, period: Period = None) -> Response:
    """Set aside a file that could not be read and is not wanted. It is moved to a `discarded` folder, not deleted."""
    try:
        exception_review.discard_failed_file(_period(period), client_code, body.source_file, body.reason, operator.username)
    except ValueError as exc:
        raise _fail(exc) from exc
    audit("failed file discarded", client=client_code, file=Path(body.source_file).name, by=operator.username)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
