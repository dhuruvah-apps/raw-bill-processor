"""A background job: what the API reports about long-running work (processing bills, fetching email)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

JobStatus = Literal["queued", "running", "succeeded", "failed"]


@dataclass(frozen=True, slots=True)
class Job:
    id: str
    kind: str  # what it does, e.g. "process-bills"
    status: JobStatus
    submitted_by: str
    submitted_at: str
    started_at: str = ""
    finished_at: str = ""
    result: dict[str, object] = field(default_factory=dict[str, object])  # filled in when it succeeds
    error: str = ""  # filled in when it fails
    messages: tuple[str, ...] = ()  # what the run reported as it went (the last few lines)

    @property
    def finished(self) -> bool:
        return self.status in {"succeeded", "failed"}
