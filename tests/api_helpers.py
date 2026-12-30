"""Helpers for the API tests: sign-in headers, URLs and the app's job manager."""
from typing import TYPE_CHECKING, cast

from fastapi.testclient import TestClient

from gst_auto.api.app import API_PREFIX
from gst_auto.api.jobs import JobManager
from gst_auto.api.users import SqliteUserStore
from gst_auto.models import Role

if TYPE_CHECKING:
    from fastapi import FastAPI

PASSWORD = "correct horse battery"


def url(path: str) -> str:
    return f"{API_PREFIX}{path}"


def sign_in(api: TestClient, role: Role) -> dict[str, str]:
    """Make a user of the role and return the headers of a signed-in request."""
    name = f"{role}-user"
    SqliteUserStore().create_user(name, PASSWORD, role)
    reply = api.post(url("/auth/login"), json={"username": name, "password": PASSWORD})
    return {"Authorization": f"Bearer {reply.json()['access_token']}"}


def jobs_of(api: TestClient) -> JobManager:
    """The job manager of the app under test."""
    manager: JobManager = cast("FastAPI", api.app).state.jobs
    return manager
