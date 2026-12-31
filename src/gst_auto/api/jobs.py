"""Background jobs for work that takes minutes (reading bills with the AI, fetching email).

A request submits a job and gets its id straight away; the client polls ``GET /jobs/{id}`` or follows
``GET /jobs/{id}/events``. Jobs run one at a time,
in the order submitted, and hold the workspace write lock while they run, so they cannot overlap each other or a write
request. While one runs, write requests are answered with 409 instead of waiting.

Jobs are kept in memory: a restart forgets them (the work they did is in the files). The last 100 are kept.
"""
import logging
import threading
import uuid
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime

from gst_auto.api import locking
from gst_auto.core.log_config import audit, redact
from gst_auto.models import Job

MAX_KEPT = 100
MAX_MESSAGES = 200
logger = logging.getLogger(__name__)


class AlreadyRunning(Exception):
    """A job of this kind is already waiting or running; `job` is that one."""

    def __init__(self, job: Job) -> None:
        super().__init__(f"A '{job.kind}' job is already {job.status}.")
        self.job = job


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class JobManager:
    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}
        self._futures: dict[str, Future[None]] = {}
        self._versions: dict[str, int] = {}  # counts each change of a job, so a stream can tell it has seen the latest
        self._lock = threading.Lock()
        self._changed = threading.Condition(self._lock)
        self._current = threading.local()  # the id of the job this thread is running
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="job")
        self._handler = _Capture(self)
        logging.getLogger("gst_auto").addHandler(self._handler)

    def submit(self, kind: str, username: str, work: Callable[[], dict[str, object]]) -> Job:
        """Queue `work` (which returns a JSON-friendly result). Raises AlreadyRunning for a duplicate of `kind`."""
        with self._lock:
            for job in self._jobs.values():
                if job.kind == kind and not job.finished:
                    raise AlreadyRunning(job)
            job = Job(uuid.uuid4().hex[:12], kind, "queued", username, _now())
            self._jobs[job.id] = job
            self._versions[job.id] = 0
            self._futures[job.id] = self._executor.submit(self._run, job.id, work)
            self._forget_old()
        audit("job submitted", job=job.id, kind=kind, by=username)
        return job

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def snapshot(self, job_id: str) -> tuple[Job | None, int]:
        """The job and its change count, or ``(None, -1)`` when there is no such job."""
        with self._lock:
            return self._jobs.get(job_id), self._versions.get(job_id, -1)

    def wait_for_change(self, job_id: str, seen: int, timeout: float) -> tuple[Job | None, int]:
        """Block until the job's change count differs from `seen` or `timeout` seconds pass; return it as `snapshot` does."""
        with self._changed:
            self._changed.wait_for(lambda: self._versions.get(job_id, -1) != seen, timeout)
            return self._jobs.get(job_id), self._versions.get(job_id, -1)

    def list(self) -> list[Job]:
        with self._lock:
            return sorted(self._jobs.values(), key=lambda job: job.submitted_at, reverse=True)

    def wait(self, job_id: str, timeout: float = 30) -> Job:
        """Block until the job has finished (for tests and scripts)."""
        future = self._futures.get(job_id)
        if future is not None:
            future.result(timeout)
        job = self.get(job_id)
        if job is None:
            raise KeyError(job_id)
        return job

    def shutdown(self) -> None:
        logging.getLogger("gst_auto").removeHandler(self._handler)
        self._executor.shutdown(wait=False, cancel_futures=True)

    # ---------- inside the worker thread ----------
    def _update(self, job_id: str, change: Callable[[Job], Job]) -> None:
        with self._lock:
            self._jobs[job_id] = change(self._jobs[job_id])
            self._touch(job_id)

    def _touch(self, job_id: str) -> None:
        """Record a change of the job and wake the streams waiting for one. The caller holds the lock."""
        self._versions[job_id] = self._versions.get(job_id, 0) + 1
        self._changed.notify_all()

    def _run(self, job_id: str, work: Callable[[], dict[str, object]]) -> None:
        self._current.job_id = job_id
        try:
            with locking.write_lock:  # waits for any request that is writing, then keeps the others out
                self._update(job_id, lambda job: replace(job, status="running", started_at=_now()))
                try:
                    result = work()
                except Exception as exc:
                    logger.exception("Job %s failed", job_id)
                    error = redact(f"{type(exc).__name__}: {exc}")
                    self._update(job_id, lambda job: replace(job, status="failed", finished_at=_now(), error=error))
                else:
                    self._update(job_id, lambda job: replace(job, status="succeeded", finished_at=_now(), result=result))
        finally:
            self._current.job_id = ""
            job = self.get(job_id)
            if job is not None:
                audit("job finished", job=job_id, kind=job.kind, status=job.status)

    def add_message(self, text: str) -> None:
        """Add a line of progress to the job running on this thread (ignored on any other thread)."""
        job_id: str = getattr(self._current, "job_id", "")
        if not job_id:
            return
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None:
                self._jobs[job_id] = replace(job, messages=(*job.messages, text)[-MAX_MESSAGES:])
                self._touch(job_id)

    def _forget_old(self) -> None:
        finished = [job for job in sorted(self._jobs.values(), key=lambda job: job.submitted_at) if job.finished]
        for job in finished[: max(0, len(self._jobs) - MAX_KEPT)]:
            self._jobs.pop(job.id, None)
            self._futures.pop(job.id, None)
            self._versions.pop(job.id, None)
            self._changed.notify_all()  # a stream of a forgotten job ends


class _Capture(logging.Handler):
    """Copies what the program logs on a job's thread into that job, so a client can show progress."""

    def __init__(self, manager: JobManager) -> None:
        super().__init__(level=logging.INFO)
        self._manager = manager

    def emit(self, record: logging.LogRecord) -> None:
        if record.name == "gst_auto.audit":
            return
        self._manager.add_message(redact(record.getMessage()))
