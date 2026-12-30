"""Health, version and the log files."""
from collections import deque
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, status

from gst_auto import __version__
from gst_auto.api.deps import Admin, Viewer
from gst_auto.api.schemas import HealthOut, LogFileOut, LogTailOut, VersionOut
from gst_auto.core import log_config
from gst_auto.core.log_config import audit

router = APIRouter(prefix="/system", tags=["system"])
MAX_TAIL = 2000


@router.get("/health", response_model=HealthOut)
def health() -> HealthOut:
    """For a load balancer or uptime check. Public, and says nothing about the system."""
    return HealthOut()


@router.get("/version", response_model=VersionOut)
def version(_: Viewer) -> VersionOut:
    return VersionOut(version=__version__)


def _log_files() -> dict[str, Path]:
    """Every log file, by the id the API shows (its path under the logs folder). Requests are matched against this
    list, never turned into a path, so no name can point outside the folder."""
    root = log_config.log_root()
    return {path.relative_to(root).as_posix(): path for path in sorted(root.rglob("*.log"))} if root.exists() else {}


@router.get("/logs", response_model=list[LogFileOut])
def list_logs(_: Admin) -> list[LogFileOut]:
    """The log files, newest first. Admin only: logs hold client names and invoice numbers."""
    files = [
        LogFileOut(id=name, size_bytes=path.stat().st_size, modified=datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds"))
        for name, path in _log_files().items()
    ]
    return sorted(files, key=lambda item: item.modified, reverse=True)


@router.get("/logs/{log_id:path}", response_model=LogTailOut)
def read_log(log_id: str, admin: Admin, lines: int = Query(200, ge=1, le=MAX_TAIL)) -> LogTailOut:
    """The last `lines` lines of one log file."""
    path = _log_files().get(log_id)
    if path is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "There is no such log file.")
    audit("log read", file=log_id, by=admin.username)
    with open(path, encoding="utf-8", errors="replace") as handle:
        tail = [line.rstrip("\r\n") for line in deque(handle, maxlen=lines)]
    return LogTailOut(id=log_id, lines=tail)
