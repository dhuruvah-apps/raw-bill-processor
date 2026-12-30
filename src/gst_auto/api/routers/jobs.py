"""Background jobs: submit work elsewhere, then poll here."""
from collections.abc import Callable

from fastapi import APIRouter, HTTPException, Response, status

from gst_auto.api.deps import Jobs, Operator
from gst_auto.api.jobs import AlreadyRunning
from gst_auto.api.schemas import JobOut
from gst_auto.models import Job

router = APIRouter(prefix="/jobs", tags=["jobs"])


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
