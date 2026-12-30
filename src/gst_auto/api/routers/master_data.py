"""Clients and vendors: the master data every other screen starts from."""
import logging
import tempfile
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Response, UploadFile, status

from gst_auto.api.deps import UNPROCESSABLE, Operator, Viewer, exclusive
from gst_auto.api.schemas import ClientRecord, DatasetInfo, ImportOut, SkippedRow, VendorRecord
from gst_auto.core.log_config import audit
from gst_auto.models import Dataset
from gst_auto.pipeline import master_data, setup_clients

router = APIRouter(prefix="/master-data", tags=["master-data"])
logger = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
REQUEST_TOO_LARGE = 413
UPLOAD_SUFFIXES = {".csv", ".txt", ".xlsx", ".xlsm", ".xls"}
TEMPLATE_TYPES = {".csv": "text/csv", ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}


def _fail(exc: ValueError) -> HTTPException:
    """The HTTP error for a master-data ValueError: 404 for a record that is not there, 409 for a clash, else 422."""
    message = str(exc)
    if "no longer exists" in message:
        return HTTPException(status.HTTP_404_NOT_FOUND, message)
    if "already" in message:
        return HTTPException(status.HTTP_409_CONFLICT, message)
    return HTTPException(UNPROCESSABLE, message)


def _info(dataset: Dataset) -> DatasetInfo:
    return DatasetInfo(
        name=dataset.name, key=dataset.key, columns=list(dataset.columns), required=list(dataset.required), hints=dict(dataset.hints),
    )


def _find(dataset: Dataset, key: str) -> dict[str, str]:
    wanted = key.strip().upper()
    for record in master_data.list_records(dataset):
        if record.get(dataset.key, "").strip().upper() == wanted:
            return record
    raise HTTPException(status.HTTP_404_NOT_FOUND, f"{key} is not in the {dataset.name}.")


def _save(dataset: Dataset, record: dict[str, str], original_key: str | None) -> dict[str, str]:
    try:
        return master_data.save_record(dataset, record, original_key)
    except ValueError as exc:
        raise _fail(exc) from exc
    except OSError as exc:
        logger.exception("Could not save the %s master file", dataset.name)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "The master file could not be written.") from exc


def _read_upload(file: UploadFile, directory: Path) -> Path:
    """Save an uploaded file in `directory` under a name of our own, refusing odd types and anything over the limit."""
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in UPLOAD_SUFFIXES:
        raise HTTPException(UNPROCESSABLE, f"Upload a {', '.join(sorted(UPLOAD_SUFFIXES))} file.")
    target = directory / f"upload{suffix}"
    size = 0
    with open(target, "wb") as handle:
        while chunk := file.file.read(64 * 1024):
            size += len(chunk)
            if size > MAX_UPLOAD_BYTES:
                raise HTTPException(REQUEST_TOO_LARGE, f"The file is over {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.")
            handle.write(chunk)
    return target


def _import(dataset: Dataset, file: UploadFile, username: str) -> ImportOut:
    with tempfile.TemporaryDirectory() as folder:
        source = _read_upload(file, Path(folder))
        try:
            result = master_data.import_master(dataset, source)
        except (ValueError, OSError) as exc:
            raise HTTPException(UNPROCESSABLE, str(exc)) from exc
    audit(f"{dataset.name} imported", added=result.added, updated=result.updated, skipped=len(result.skipped), by=username)
    if dataset is master_data.CLIENTS and result.added:
        _create_folders()
    return ImportOut(
        dataset=result.dataset, added=result.added, updated=result.updated, unchanged=result.unchanged,
        skipped=[SkippedRow(row=row, reason=reason) for row, reason in result.skipped], backup_made=result.backup is not None,
    )


def _create_folders() -> None:
    """Intake looks for uploads in each client's folders, so a new client gets them at once (as the desktop app does)."""
    try:
        setup_clients.generate_folders()
    except OSError:
        logger.exception("The record was saved but the client folders could not be created")


def _template(dataset: Dataset, format: str) -> Response:
    suffix = f".{format}"
    with tempfile.TemporaryDirectory() as folder:
        path = master_data.write_template(dataset, Path(folder) / f"{dataset.name}_template{suffix}")
        content = path.read_bytes()
    return Response(
        content, media_type=TEMPLATE_TYPES[suffix], headers={"Content-Disposition": f'attachment; filename="{dataset.name}_template{suffix}"'},
    )


@router.get("", response_model=list[DatasetInfo])
def datasets(_: Viewer) -> list[DatasetInfo]:
    """The master data sets with their columns, which are required, and a hint for each column."""
    return [_info(dataset) for dataset in master_data.DATASETS.values()]


# ---------- clients ----------
@router.get("/clients", response_model=list[ClientRecord])
def list_clients(_: Viewer) -> list[ClientRecord]:
    return [ClientRecord(**record) for record in master_data.list_records(master_data.CLIENTS)]


@router.get("/clients/template")
def client_template(_: Viewer, format: str = Query("xlsx", pattern="^(xlsx|csv)$")) -> Response:
    """An empty clients file with the right columns, ready to fill in and import."""
    return _template(master_data.CLIENTS, format)


@router.post("/clients/import", response_model=ImportOut, dependencies=[Depends(exclusive)])
def import_clients(file: UploadFile, operator: Operator) -> ImportOut:
    """Merge clients from an uploaded .csv or Excel file. Rows that cannot be used are listed with the reason."""
    return _import(master_data.CLIENTS, file, operator.username)


@router.get("/clients/{gstin}", response_model=ClientRecord)
def get_client(gstin: str, _: Viewer) -> ClientRecord:
    return ClientRecord(**_find(master_data.CLIENTS, gstin))


@router.post("/clients", response_model=ClientRecord, status_code=status.HTTP_201_CREATED, dependencies=[Depends(exclusive)])
def create_client(body: ClientRecord, operator: Operator) -> ClientRecord:
    saved = _save(master_data.CLIENTS, body.model_dump(), None)
    audit("client saved", gstin=saved["gstin"], code=saved["client_code"], by=operator.username)
    _create_folders()
    return ClientRecord(**saved)


@router.put("/clients/{gstin}", response_model=ClientRecord, dependencies=[Depends(exclusive)])
def update_client(gstin: str, body: ClientRecord, operator: Operator) -> ClientRecord:
    """Change a client. The GSTIN and the client code cannot change: they name its folders and reports."""
    saved = _save(master_data.CLIENTS, body.model_dump(), gstin.strip().upper())
    audit("client updated", gstin=saved["gstin"], by=operator.username)
    return ClientRecord(**saved)


@router.delete("/clients/{gstin}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(exclusive)])
def delete_client(gstin: str, operator: Operator) -> None:
    """Remove a client from the master file (a backup is kept). Its folders and bills stay on disk."""
    try:
        master_data.delete_record(master_data.CLIENTS, gstin)
    except ValueError as exc:
        raise _fail(exc) from exc
    audit("client deleted", gstin=gstin.strip().upper(), by=operator.username)


# ---------- vendors ----------
@router.get("/vendors", response_model=list[VendorRecord])
def list_vendors(_: Viewer) -> list[VendorRecord]:
    return [VendorRecord(**record) for record in master_data.list_records(master_data.VENDORS)]


@router.get("/vendors/template")
def vendor_template(_: Viewer, format: str = Query("xlsx", pattern="^(xlsx|csv)$")) -> Response:
    """An empty vendors file with the right columns, ready to fill in and import."""
    return _template(master_data.VENDORS, format)


@router.post("/vendors/import", response_model=ImportOut, dependencies=[Depends(exclusive)])
def import_vendors(file: UploadFile, operator: Operator) -> ImportOut:
    return _import(master_data.VENDORS, file, operator.username)


@router.get("/vendors/{gstin}", response_model=VendorRecord)
def get_vendor(gstin: str, _: Viewer) -> VendorRecord:
    return VendorRecord(**_find(master_data.VENDORS, gstin))


@router.post("/vendors", response_model=VendorRecord, status_code=status.HTTP_201_CREATED, dependencies=[Depends(exclusive)])
def create_vendor(body: VendorRecord, operator: Operator) -> VendorRecord:
    saved = _save(master_data.VENDORS, body.model_dump(), None)
    audit("vendor saved", gstin=saved["supplier_gstin"], by=operator.username)
    return VendorRecord(**saved)


@router.put("/vendors/{gstin}", response_model=VendorRecord, dependencies=[Depends(exclusive)])
def update_vendor(gstin: str, body: VendorRecord, operator: Operator) -> VendorRecord:
    saved = _save(master_data.VENDORS, body.model_dump(), gstin.strip().upper())
    audit("vendor updated", gstin=saved["supplier_gstin"], by=operator.username)
    return VendorRecord(**saved)


@router.delete("/vendors/{gstin}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(exclusive)])
def delete_vendor(gstin: str, operator: Operator) -> None:
    try:
        master_data.delete_record(master_data.VENDORS, gstin)
    except ValueError as exc:
        raise _fail(exc) from exc
    audit("vendor deleted", gstin=gstin.strip().upper(), by=operator.username)
