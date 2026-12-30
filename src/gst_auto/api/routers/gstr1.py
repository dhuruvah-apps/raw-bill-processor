"""GSTR-1: what each client's return looks like, freezing it, nil returns, note questions and the IFF file."""
import logging
import tempfile
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, UploadFile, status
from fastapi.responses import FileResponse

from gst_auto.api.deps import UNPROCESSABLE, Operator, Viewer, exclusive
from gst_auto.api.params import Period, resolve_period, stored_file
from gst_auto.api.schemas import (
    BlockerOut,
    FreezeIn,
    FreezeOut,
    Gstr1ClientOut,
    Gstr1OverviewOut,
    NilIn,
    NoteAnswersIn,
    NoteQuestionOut,
    SeriesGapOut,
    SkippedClientOut,
)
from gst_auto.core.log_config import audit
from gst_auto.models import Gstr1Client, Gstr1Overview
from gst_auto.pipeline import gstr1_builder

router = APIRouter(prefix="/gstr1", tags=["gstr1"])
logger = logging.getLogger(__name__)
_period = resolve_period

MAX_IFF_BYTES = 10 * 1024 * 1024
FREEZABLE = {gstr1_builder.READY, gstr1_builder.CHANGED}


def _blockers(client: Gstr1Client) -> list[BlockerOut]:
    found: list[BlockerOut] = []
    if client.status != gstr1_builder.BLOCKED:
        return found
    if client.held:
        found.append(BlockerOut(code="held_bills", detail=f"{client.held} held bill(s) or failed file(s) in Exceptions"))
    if client.flagged:
        found.append(BlockerOut(code="gst_errors", detail=f"{client.flagged} approved bill(s) have GST errors"))
    if client.unplaced_notes:
        found.append(BlockerOut(code="notes_need_answer", detail=client.problem or "Notes to unregistered buyers need an answer"))
    elif client.problem:
        found.append(BlockerOut(code="sales_file", detail=client.problem))
    if client.band_missing:
        found.append(BlockerOut(code="turnover_band_missing", detail="Set the client's turnover band in the master data"))
    if client.iff_missing:
        found.append(BlockerOut(code="iff_file_missing", detail=f"Import the IFF file of {', '.join(client.iff_missing)}"))
    return found


def _status(value: str) -> Literal["READY", "FROZEN", "CHANGED", "BLOCKED", "NO_SALES", "QUARTERLY"]:
    for known in ("READY", "FROZEN", "CHANGED", "BLOCKED", "NO_SALES", "QUARTERLY"):
        if value == known:
            return known
    raise ValueError(f"Unknown GSTR-1 status '{value}'.")


def _client_out(client: Gstr1Client) -> Gstr1ClientOut:
    return Gstr1ClientOut(
        client_code=client.code, name=client.name, gstin=client.gstin, frequency=client.frequency, status=_status(client.status),
        can_freeze=client.status in FREEZABLE, blockers=_blockers(client), bills=client.bills, taxable=client.taxable, igst=client.igst,
        cgst=client.cgst, sgst=client.sgst, cess=client.cess, tax=client.tax, held=client.held, flagged=client.flagged,
        waiting=client.waiting, nil_return=client.nil_return, version=client.version, frozen_at=client.frozen_at,
        json_file=client.json_file, review_file=client.review_file,
        gaps=[
            SeriesGapOut(doc_num=gap.doc_num, series=gap.series, first=gap.first, last=gap.last, found=gap.found, missing=list(gap.missing))
            for gap in client.gaps
        ],
        earlier_dated=client.earlier_dated,
        unplaced_notes=[NoteQuestionOut(type="CRN" if kind == "CRN" else "DBN", number=number) for kind, number in client.unplaced_notes],
        turnover_band=client.turnover_band, months=list(client.months), iff_missing=list(client.iff_missing),
        iff_excluded=client.iff_excluded, quantity_check=list(client.quantity_check),
    )


def _overview_out(overview: Gstr1Overview) -> Gstr1OverviewOut:
    counts = {name: overview.count(name) for name in gstr1_builder.STATUS_ORDER}
    return Gstr1OverviewOut(period=overview.period, fy=overview.fy, counts=counts, clients=[_client_out(c) for c in overview.clients])


def _codes(overview: Gstr1Overview, requested: list[str]) -> list[str]:
    """The requested client codes, upper-cased; 422 naming any that are not clients."""
    codes = list(dict.fromkeys(code.strip().upper() for code in requested if code.strip()))
    unknown = [code for code in codes if code not in {client.code for client in overview.clients}]
    if unknown:
        raise HTTPException(UNPROCESSABLE, f"Not clients in the master data: {', '.join(unknown)}")
    return codes


def _read(period: str) -> Gstr1Overview:
    try:
        return gstr1_builder.gstr1_overview(period)
    except (ValueError, OSError) as exc:
        raise HTTPException(UNPROCESSABLE, str(exc)) from exc


def _find(overview: Gstr1Overview, client_code: str) -> Gstr1Client:
    for client in overview.clients:
        if client.code == client_code.strip().upper():
            return client
    raise HTTPException(status.HTTP_404_NOT_FOUND, f"{client_code} is not a client in the master data.")


def _why_not(client: Gstr1Client, cancelled: set[str], *, nil: bool) -> str:
    if nil:
        return "Only a client with no approved sales can have a nil return." if client.status != gstr1_builder.NO_SALES else "Not created."
    if client.status in FREEZABLE and client.gaps and client.code not in cancelled:
        return "It has missing document numbers: confirm they were cancelled to freeze it."
    if client.status == gstr1_builder.FROZEN:
        return "Already frozen, and nothing has changed since."
    return f"Its status is {client.status}, so it cannot be frozen now."


# ---------- reading ----------
@router.get("", response_model=Gstr1OverviewOut)
def overview(_: Viewer, period: Period = None) -> Gstr1OverviewOut:
    """Every client's GSTR-1 status for the period, most urgent first. Only reads, from the last time the bills were
    checked; use `POST /gstr1/refresh` to check them again first."""
    return _overview_out(_read(_period(period)))


@router.post("/refresh", response_model=Gstr1OverviewOut, dependencies=[Depends(exclusive)])
def refresh(_: Operator, period: Period = None) -> Gstr1OverviewOut:
    """Check the approved bills for GST errors again (this rewrites each client's sales file) and return the overview."""
    try:
        return _overview_out(gstr1_builder.prepare_gstr1(_period(period)))
    except (ValueError, OSError) as exc:
        raise HTTPException(UNPROCESSABLE, str(exc)) from exc


@router.get("/{client_code}/files/{kind}")
def download(client_code: str, kind: Literal["json", "review"], _: Viewer, period: Period = None) -> FileResponse:
    """The frozen GSTR-1 JSON (to upload to the GST portal) or its Excel review copy."""
    client = _find(_read(_period(period)), client_code)
    name = client.json_file if kind == "json" else client.review_file
    if not name:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Nothing is frozen for this client and period yet.")
    return stored_file(client.folder, name)


# ---------- freezing ----------
def _run(period: str, freeze: list[str], nil: list[str], cancelled: list[str], username: str) -> Gstr1Overview:
    try:
        return gstr1_builder.prepare_gstr1(
            period, freeze_codes=freeze, nil_codes=nil, gaps_confirmed=cancelled, operator=username, confirmed=True,
        )
    except (ValueError, OSError) as exc:
        raise HTTPException(UNPROCESSABLE, str(exc)) from exc


@router.post("/freeze", response_model=FreezeOut, dependencies=[Depends(exclusive)])
def freeze(body: FreezeIn, operator: Operator, period: Period = None) -> FreezeOut:
    """Freeze the chosen clients' GSTR-1: the JSON, a review workbook and a snapshot are written and numbered.

    The request must carry `confirm_no_unsupported_supplies: true`, the operator's declaration that the period has none
    of the supplies this tool cannot include (it is recorded with the snapshot). A client that cannot be frozen is
    listed in `skipped` with the reason; nothing is forced through."""
    chosen = _period(period)
    current = _read(chosen)
    codes = _codes(current, body.client_codes)
    cancelled = [code.strip().upper() for code in body.cancelled_numbers_confirmed_for]
    audit("gstr1 freeze requested", period=chosen, clients=",".join(codes), no_unsupported_supplies_confirmed=True, by=operator.username)
    before = {client.code: client.version for client in current.clients}
    result = _run(chosen, codes, [], cancelled, operator.username)
    after = {client.code: client for client in result.clients}
    frozen = [code for code in codes if after[code].version > before.get(code, 0)]
    skipped = [
        SkippedClientOut(client_code=code, reason=_why_not(after[code], set(cancelled), nil=False)) for code in codes if code not in frozen
    ]
    return FreezeOut(frozen=frozen, skipped=skipped, overview=_overview_out(result))


@router.post("/nil", response_model=FreezeOut, dependencies=[Depends(exclusive)])
def nil_return(body: NilIn, operator: Operator, period: Period = None) -> FreezeOut:
    """Create a nil GSTR-1 for clients with no approved sales. Only on the operator's say-so, never automatically: both
    confirmations must be sent."""
    chosen = _period(period)
    current = _read(chosen)
    codes = _codes(current, body.client_codes)
    audit("gstr1 nil requested", period=chosen, clients=",".join(codes), no_sales_confirmed=True, by=operator.username)
    before = {client.code: client.version for client in current.clients}
    result = _run(chosen, [], codes, [], operator.username)
    after = {client.code: client for client in result.clients}
    created = [code for code in codes if after[code].version > before.get(code, 0)]
    skipped = [SkippedClientOut(client_code=code, reason=_why_not(after[code], set(), nil=True)) for code in codes if code not in created]
    return FreezeOut(frozen=created, skipped=skipped, overview=_overview_out(result))


# ---------- questions the return needs answered ----------
@router.post("/{client_code}/notes", response_model=Gstr1OverviewOut, dependencies=[Depends(exclusive)])
def answer_notes(client_code: str, body: NoteAnswersIn, operator: Operator, period: Period = None) -> Gstr1OverviewOut:
    """Answer the questions about a client's credit and debit notes to unregistered buyers (was the invoice a B2CL
    invoice?). The client's notes are then checked again. `unplaced_notes` in the overview lists the open questions."""
    chosen = _period(period)
    client = _find(_read(chosen), client_code)
    answers: dict[tuple[str, str], str] = {(answer.type, answer.number): "Y" if answer.against_b2cl else "N" for answer in body.answers}
    try:
        result = gstr1_builder.answer_notes(chosen, client.code, answers)
    except (ValueError, OSError) as exc:
        raise HTTPException(UNPROCESSABLE, str(exc)) from exc
    audit("gstr1 note answers", client=client.code, period=chosen, answers=len(answers), by=operator.username)
    return _overview_out(result)


@router.post("/{client_code}/iff", response_model=Gstr1OverviewOut, dependencies=[Depends(exclusive)])
def import_iff(client_code: str, file: UploadFile, operator: Operator, period: Period = None) -> Gstr1OverviewOut:
    """Upload the IFF file a quarterly client filed in month 1 or 2 of the quarter, so its invoices and notes are not
    reported a second time. Send it while preparing the last month of the quarter."""
    chosen = _period(period)
    client = _find(_read(chosen), client_code)
    if Path(file.filename or "").suffix.lower() != ".json":
        raise HTTPException(UNPROCESSABLE, "Upload the IFF file as a .json file.")
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "iff.json"
        size = 0
        with open(source, "wb") as handle:
            while chunk := file.file.read(64 * 1024):
                size += len(chunk)
                if size > MAX_IFF_BYTES:
                    raise HTTPException(413, f"The file is over {MAX_IFF_BYTES // (1024 * 1024)} MB.")
                handle.write(chunk)
        try:
            result = gstr1_builder.import_iff(chosen, client.code, source)
        except (ValueError, OSError) as exc:
            raise HTTPException(UNPROCESSABLE, str(exc)) from exc
    audit("gstr1 iff uploaded", client=client.code, period=chosen, by=operator.username)
    return _overview_out(result)
