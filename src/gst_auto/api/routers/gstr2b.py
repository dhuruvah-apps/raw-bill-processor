"""GSTR-2B: put the portal's file in, match the purchase books to it, and read what differs."""
import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile, status
from fastapi.responses import FileResponse

from gst_auto.api.deps import UNPROCESSABLE, Operator, Viewer, exclusive
from gst_auto.api.params import Period, resolve_period, stored_file
from gst_auto.api.schemas import (
    Gstr2bFileOut,
    Recon2bClientOut,
    Recon2bPage,
    Recon2bReportOut,
    Recon2bRowOut,
    Recon2bStatus,
    Recon2bTotalsOut,
)
from gst_auto.core.log_config import audit
from gst_auto.models import Recon2bClient, Recon2bReport
from gst_auto.pipeline import gstr2b_reconciler as reconciler
from gst_auto.pipeline.gstr2b_reconciler import ReconRow

router = APIRouter(prefix="/gstr2b", tags=["gstr2b"])
logger = logging.getLogger(__name__)
_period = resolve_period

MAX_UPLOAD_BYTES = 20 * 1024 * 1024
STATUSES: tuple[Recon2bStatus, ...] = (
    "EXACT_MATCH", "FUZZY_TOLERANCE_MATCH", "VALUE_OR_TAX_MISMATCH", "INELIGIBLE_IN_2B", "IN_BOOKS_NOT_IN_2B", "IN_2B_NOT_IN_BOOKS",
)


def _status(value: str) -> Recon2bStatus:
    for known in STATUSES:
        if value == known:
            return known
    raise ValueError(f"Unknown reconciliation status '{value}'.")


def _client_out(client: Recon2bClient) -> Recon2bClientOut:
    return Recon2bClientOut(
        client_code=client.client_code, name=client.name, gstin=client.gstin, frequency=client.frequency, status=client.status,
        books_itc=client.books_itc, gstr2b_itc=client.gstr2b_itc, eligible_itc=client.eligible_itc, held_itc=client.held_itc,
        igst_claimable=client.igst_claimable, cgst_claimable=client.cgst_claimable, sgst_claimable=client.sgst_claimable,
        cess_claimable=client.cess_claimable, matched=client.matched, in_books_not_in_2b=client.in_books_not_in_2b,
        value_tax_mismatches=client.value_tax_mismatches, in_2b_not_in_books=client.in_2b_not_in_books,
    )


def _report_out(period: str, report: Recon2bReport | None) -> Recon2bReportOut:
    clients = report.clients if report is not None else []
    return Recon2bReportOut(
        period=period, reconciled=report is not None, vendor_followups=report.vendor_followups if report is not None else 0,
        totals=Recon2bTotalsOut(
            books_itc=round(sum(client.books_itc for client in clients), 2), gstr2b_itc=round(sum(client.gstr2b_itc for client in clients), 2),
            eligible_itc=round(sum(client.eligible_itc for client in clients), 2), held_itc=round(sum(client.held_itc for client in clients), 2),
        ),
        clients=[_client_out(client) for client in clients],
    )


def _row_out(row: ReconRow) -> Recon2bRowOut:
    return Recon2bRowOut(
        supplier_gstin=row["supplier_gstin"], supplier_name=row["supplier_name"], invoice_no=row["invoice_no"], invoice_date=row["invoice_date"],
        status=_status(row["recon_status"]), ims_action=row["ims_action"], taxable_books=row["taxable_books"], taxable_2b=row["taxable_2b"],
        tax_books=row["tax_books"], tax_2b=row["tax_2b"], tax_difference=row["tax_diff_books_minus_2b"], claimable_itc=row["claimable_itc_3b"],
        igst_claimable=row["igst_claimable"], cgst_claimable=row["cgst_claimable"], sgst_claimable=row["sgst_claimable"],
        cess_claimable=row["cess_claimable"],
    )


def _known_client(client_code: str) -> str:
    """The client's code as stored. 404 for an unknown client, 409 without master data."""
    try:
        return reconciler.find_client(client_code)[0]
    except FileNotFoundError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


def _files_out(period: str, code: str) -> list[Gstr2bFileOut]:
    return [Gstr2bFileOut(name=path.name, size_bytes=path.stat().st_size) for path in reconciler.list_gstr2b_files(period, code)]


# ---------- the result ----------
@router.get("", response_model=Recon2bReportOut)
def read_report(_: Viewer, period: Period = None) -> Recon2bReportOut:
    """Where every client's purchase books stand against its GSTR-2B, from the last reconciliation. `reconciled` is false
    when it has not been run for the period. The amounts are working figures for a person to check, not advice on what
    to claim in GSTR-3B."""
    chosen = _period(period)
    return _report_out(chosen, reconciler.load_report(chosen))


@router.post("/reconcile", response_model=Recon2bReportOut, dependencies=[Depends(exclusive)])
def reconcile(operator: Operator, period: Period = None) -> Recon2bReportOut:
    """Match each client's purchase books to its GSTR-2B files and write the reports and the vendor follow-up list. The books
    are the purchase bills that passed the GST error check (POST /compliance/gst-errors/check), so run that first. A client
    with bills but no GSTR-2B file is `MISSING_2B_FILE`, and all its ITC is held."""
    chosen = _period(period)
    try:
        report = reconciler.run_step6_reconciliation(chosen)
    except FileNotFoundError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except (ValueError, OSError) as exc:
        raise HTTPException(UNPROCESSABLE, str(exc)) from exc
    audit("gstr2b reconciled", period=chosen, clients=len(report.clients), by=operator.username)
    return _report_out(chosen, report)


@router.get("/{client_code}", response_model=Recon2bPage)
def read_client(
    client_code: str,
    _: Viewer,
    period: Period = None,
    recon_status: Annotated[Recon2bStatus | None, Query(alias="status", description="Only invoices with this result.")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Recon2bPage:
    """Invoice by invoice, what the last reconciliation found for one client."""
    chosen = _period(period)
    code = _known_client(client_code)
    rows = reconciler.load_client_recon(chosen, code)
    if rows is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This client has not been reconciled for the period. Run POST /gstr2b/reconcile.")
    if recon_status is not None:
        rows = [row for row in rows if row["recon_status"] == recon_status]
    return Recon2bPage(total=len(rows), items=[_row_out(row) for row in rows[offset : offset + limit]])


@router.get("/{client_code}/report")
def download_report(client_code: str, _: Viewer, period: Period = None) -> FileResponse:
    """The reconciliation of one client as an Excel workbook: every invoice, the ones to chase vendors for, and the ones in
    GSTR-2B that are not in the books."""
    chosen = _period(period)
    path = reconciler.recon_report_path(chosen, _known_client(client_code))
    if path is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This client has not been reconciled for the period.")
    return stored_file(path.parent, path.name)


# ---------- the GSTR-2B files ----------
@router.get("/{client_code}/files", response_model=list[Gstr2bFileOut])
def list_files(client_code: str, _: Viewer, period: Period = None) -> list[Gstr2bFileOut]:
    """The GSTR-2B files the reconciliation reads for the client and period."""
    chosen = _period(period)
    return _files_out(chosen, _known_client(client_code))


@router.post("/{client_code}/files", response_model=list[Gstr2bFileOut], dependencies=[Depends(exclusive)])
def upload_file(
    client_code: str,
    file: UploadFile,
    operator: Operator,
    period: Period = None,
    replace: Annotated[bool, Query(description="Replace the files already there. Without it, an upload is refused (409) when there are some.")] = False,
) -> list[Gstr2bFileOut]:
    """Upload the client's GSTR-2B as downloaded from the GST portal (.json, or .xlsx/.xls). A JSON file is checked to be for
    this client's GSTIN and this period. Every file in the folder is read, so a second upload would count invoices twice:
    it is refused unless `replace` is true, which removes the earlier files. Only the JSON layout has been checked against the
    portal's format; prefer it to Excel."""
    chosen = _period(period)
    code = _known_client(client_code)
    content = bytearray()
    while chunk := file.file.read(64 * 1024):
        content.extend(chunk)
        if len(content) > MAX_UPLOAD_BYTES:
            raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, f"The file is over {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.")
    try:
        reconciler.save_gstr2b_file(chosen, code, file.filename or "", bytes(content), replace=replace)
    except reconciler.Gstr2bFileExists as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT, {"code": "gstr2b_exists", "message": f"{exc} Send replace=true to replace them.", "files": exc.names},
        ) from exc
    except (ValueError, OSError) as exc:
        raise HTTPException(UNPROCESSABLE, str(exc)) from exc
    audit("gstr2b file uploaded", client=code, period=chosen, replace=replace, by=operator.username)
    return _files_out(chosen, code)


@router.delete("/{client_code}/files/{name}", response_model=list[Gstr2bFileOut], dependencies=[Depends(exclusive)])
def delete_file(client_code: str, name: str, operator: Operator, period: Period = None) -> list[Gstr2bFileOut]:
    """Remove one GSTR-2B file, for example one uploaded for the wrong client by hand."""
    chosen = _period(period)
    code = _known_client(client_code)
    try:
        reconciler.delete_gstr2b_file(chosen, code, name)
    except ValueError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    audit("gstr2b file deleted", client=code, period=chosen, by=operator.username)
    return _files_out(chosen, code)
