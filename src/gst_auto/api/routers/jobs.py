"""Background jobs: submit work elsewhere, then poll here or follow the job's event stream."""
import asyncio
from collections.abc import AsyncIterator, Callable

from fastapi import APIRouter, HTTPException, Response, status
from fastapi.responses import StreamingResponse

from gst_auto.api.deps import Jobs, Operator
from gst_auto.api.jobs import AlreadyRunning, JobManager
from gst_auto.api.schemas import JobOut
from gst_auto.models import Job

router = APIRouter(prefix="/jobs", tags=["jobs"])
HEARTBEAT_SECONDS = 15.0  # a comment line this often keeps a proxy from closing a stream that is quiet
WAKE_SECONDS = 1.0  # how long a stream waits for a change at a time, so a closed connection is noticed soon
STREAM_HEADERS = {"Cache-Control": "no-store", "X-Accel-Buffering": "no"}  # the second stops nginx from buffering the stream


class EventStreamResponse(StreamingResponse):
    media_type = "text/event-stream"


def job_out(job: Job) -> JobOut:
    return JobOut(
        id=job.id, kind=job.kind, status=job.status, submitted_by=job.submitted_by, submitted_at=job.submitted_at,
        started_at=job.started_at, finished_at=job.finished_at, result=job.result, error=job.error, messages=list(job.messages),
    )


def submit_job(jobs: Jobs, response: Response, kind: str, username: str, work: Callable[[], dict[str, object]]) -> JobOut:
    """Queue `work` and answer 202 with the job and where to poll it; 409 when a job of this kind is already waiting or running."""
    try:
        job = jobs.submit(kind, username, work)
    except AlreadyRunning as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, {"message": str(exc), "job_id": exc.job.id}) from exc
    response.status_code = status.HTTP_202_ACCEPTED
    response.headers["Location"] = f"/api/v1/jobs/{job.id}"
    return job_out(job)


@router.get("", response_model=list[JobOut])
def list_jobs(_: Operator, jobs: Jobs) -> list[JobOut]:
    """Recent jobs, newest first (the last 100; a restart forgets them)."""
    return [job_out(job) for job in jobs.list()]


@router.get("/{job_id}", response_model=JobOut)
def get_job(job_id: str, _: Operator, jobs: Jobs) -> JobOut:
    """One job: its status, the progress lines it logged so far, and its result or error."""
    job = jobs.get(job_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "There is no such job.")
    return job_out(job)


def _event(job: Job) -> str:
    return f"event: job\ndata: {job_out(job).model_dump_json()}\n\n"


async def _follow(jobs: JobManager, job_id: str) -> AsyncIterator[str]:
    """The job as it is now, then again after every change, up to and including its last state."""
    job, version = jobs.snapshot(job_id)
    idle = 0.0
    while job is not None:
        yield _event(job)
        if job.finished:
            return
        while True:
            job, changed = await asyncio.to_thread(jobs.wait_for_change, job_id, version, WAKE_SECONDS)
            if changed != version:
                version, idle = changed, 0.0
                break
            idle += WAKE_SECONDS
            if idle >= HEARTBEAT_SECONDS:
                idle = 0.0
                yield ": keep-alive\n\n"


@router.get(
    "/{job_id}/events",
    response_class=EventStreamResponse,
    responses={
        200: {
            "description": "A server-sent event stream. Each `job` event carries the whole job as JSON, the same as `GET /jobs/{job_id}` "
            "(JobOut): the first at once, then one after every new progress line or change of status. The stream ends after the "
            "event whose status is `succeeded` or `failed`. A `: keep-alive` comment is sent about every 15 seconds while the job is "
            "queued or running. Send the bearer token in the Authorization header (a browser's EventSource cannot, so read the "
            "stream with fetch).",
            "content": {"text/event-stream": {"schema": {"type": "string"}}},
        }
    },
)
def job_events(job_id: str, _: Operator, jobs: Jobs) -> EventStreamResponse:
    """Follow a job live instead of polling it. Reads only: it never waits for the workspace lock."""
    if jobs.get(job_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "There is no such job.")
    return EventStreamResponse(_follow(jobs, job_id), headers=STREAM_HEADERS)
