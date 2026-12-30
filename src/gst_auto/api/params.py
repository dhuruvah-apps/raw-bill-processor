"""Pieces several routers share: the period query parameter and serving a stored file safely."""
import mimetypes
from pathlib import Path
from typing import Annotated

from fastapi import HTTPException, Query, status
from fastapi.responses import FileResponse

from gst_auto.core import app_settings

PERIOD_PATTERN = r"^(0[1-9]|1[0-2])-20\d{2}$"
Period = Annotated[
    str | None, Query(pattern=PERIOD_PATTERN, description="MM-YYYY, for example 11-2026. Left out: the starting period in Settings."),
]
INLINE_TYPES = {"application/pdf", "image/jpeg", "image/png", "image/webp", "image/bmp", "image/tiff"}  # shown in the browser


def resolve_period(period: str | None) -> str:
    return period or app_settings.default_period()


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
