"""Exports: the approved bills as Tally Prime voucher-import files."""
import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import FileResponse

from gst_auto.api.deps import UNPROCESSABLE, Operator, Viewer, exclusive
from gst_auto.api.params import Period, resolve_period, stored_file
from gst_auto.api.schemas import TallyExportOut, TallyFileOut
from gst_auto.core.log_config import audit
from gst_auto.models import TallyFile
from gst_auto.pipeline import exception_review, tally_export

router = APIRouter(prefix="/exports", tags=["exports"])
logger = logging.getLogger(__name__)
_period = resolve_period


def _file_out(file: TallyFile) -> TallyFileOut:
    return TallyFileOut(client_code=file.client_code, name=file.name, file_name=file.path.name, vouchers=file.vouchers)


def _list(period: str) -> list[TallyFile]:
    try:
        return tally_export.list_tally_files(period)
    except FileNotFoundError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except (ValueError, OSError) as exc:
        raise HTTPException(UNPROCESSABLE, str(exc)) from exc


@router.get("/tally", response_model=list[TallyFileOut])
def list_tally(_: Viewer, period: Period = None) -> list[TallyFileOut]:
    """The Tally files the last export left for the period, one per client, with their voucher counts."""
    return [_file_out(file) for file in _list(_period(period))]


@router.post("/tally", response_model=TallyExportOut, dependencies=[Depends(exclusive)])
def export_tally(
    operator: Operator,
    period: Period = None,
    leave_out_held: Annotated[
        bool, Query(description="Export even though bills are held in Exceptions. Those bills will be missing from the files."),
    ] = False,
) -> TallyExportOut:
    """Write each client's Tally voucher file from its approved bills, replacing the earlier one; a client with no approved
    bills gets none. While bills are held in Exceptions (or files failed) the export is refused with **409**, because
    they would be missing from Tally unnoticed: release or discard them, or send `leave_out_held=true`."""
    chosen = _period(period)
    try:
        held = exception_review.count_open(chosen)
        if held and not leave_out_held:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                {
                    "code": "exceptions_open",
                    "message": f"{held} held bill(s) or failed file(s) are waiting for {chosen} and would be missing from the export.",
                    "held": held,
                },
            )
        files = tally_export.export_tally_files(chosen)
    except FileNotFoundError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except (ValueError, OSError) as exc:
        raise HTTPException(UNPROCESSABLE, str(exc)) from exc
    audit("tally export requested", period=chosen, files=len(files), held_left_out=held, by=operator.username)
    return TallyExportOut(period=chosen, files=[_file_out(file) for file in files], held_left_out=held)


@router.get("/tally/{client_code}")
def download_tally(client_code: str, _: Viewer, period: Period = None) -> FileResponse:
    """One client's Tally file, to import into Tally Prime (Import Data > Vouchers)."""
    wanted = client_code.strip().upper()
    for file in _list(_period(period)):
        if file.client_code.upper() == wanted:
            return stored_file(file.path.parent, file.path.name)
    raise HTTPException(status.HTTP_404_NOT_FOUND, f"There is no Tally file for {client_code} in this period. Export first.")
