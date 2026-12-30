"""Pieces several routers share: the period query parameter and serving a stored file safely."""
import mimetypes
from pathlib import Path
from typing import Annotated

from fastapi import HTTPException, Query, status
from fastapi.responses import FileResponse

from gst_auto.api.deps import UNPROCESSABLE
from gst_auto.core import app_settings
from gst_auto.core.periods import financial_year

PERIOD_PATTERN = r"^(0[1-9]|1[0-2])-20\d{2}$"
Period = Annotated[
    str | None, Query(pattern=PERIOD_PATTERN, description="MM-YYYY, for example 11-2026. Left out: the starting period in Settings."),
]
FY_PATTERN = r"^(20\d{2})-(\d{2})$"
FinancialYear = Annotated[
    str | None, Query(pattern=FY_PATTERN, description="YYYY-YY, for example 2026-27. Left out: the year of the starting period in Settings."),
]
INLINE_TYPES = {"application/pdf", "image/jpeg", "image/png", "image/webp", "image/bmp", "image/tiff"}  # shown in the browser


def resolve_period(period: str | None) -> str:
    return period or app_settings.default_period()


def resolve_financial_year(fy: str | None) -> str:
    """The financial year asked for, or that of the starting period. Raises 422 when the two years do not follow each other."""
    if fy is None:
        return financial_year(app_settings.default_period())
    first, second = int(fy[:4]), int(fy[5:])
    if second != (first + 1) % 100:
        raise HTTPException(UNPROCESSABLE, f"'{fy}' is not a financial year: the second year must follow the first.")
    return fy


def stored_file(folder: Path, name: str) -> FileResponse:
    """A file of `folder`, by a name taken from stored data. Only the bare file name is used and the file must be
    inside the folder, so no stored value can point elsewhere. PDFs and images open in the browser; other types download."""
    base = folder.resolve()
    bare = Path(name).name
    path = (base / bare).resolve()
    if not bare or base not in path.parents or not path.is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "The file is not there.")
    media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    disposition = "inline" if media_type in INLINE_TYPES else "attachment"
    return FileResponse(path, media_type=media_type, content_disposition_type=disposition, filename=path.name)
