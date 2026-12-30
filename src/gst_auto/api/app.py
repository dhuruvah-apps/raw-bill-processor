"""The FastAPI application: routers under /api/v1, security headers, and optional CORS and host checks."""
import logging
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware

from gst_auto import __version__
from gst_auto.api import oidc as oidc_config
from gst_auto.api import security
from gst_auto.api.routers import (
    auth,
    bills,
    compliance,
    exceptions,
    exports,
    gstr1,
    gstr2b,
    jobs,
    master_data,
    notifications,
    oidc,
    settings,
    system,
    tracker,
    users,
)

if TYPE_CHECKING:
    from gst_auto.api.jobs import JobManager

API_PREFIX = "/api/v1"
CORS_VARIABLE = "GST_AUTO_API_CORS_ORIGINS"  # comma-separated origins of a browser front end; none by default
HOSTS_VARIABLE = "GST_AUTO_API_ALLOWED_HOSTS"  # comma-separated host names the API answers to; any by default
DOCS_VARIABLE = "GST_AUTO_API_DOCS"  # set to 1 to serve /docs and /openapi.json (off by default on a public server)
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",  # responses hold client financial data
    "Strict-Transport-Security": "max-age=31536000",  # browsers ignore it over plain HTTP
}
logger = logging.getLogger(__name__)


def _list(variable: str) -> list[str]:
    return [item.strip() for item in os.environ.get(variable, "").split(",") if item.strip()]


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    yield
    manager: JobManager | None = getattr(app.state, "jobs", None)
    if manager is not None:
        manager.shutdown()


def create_app() -> FastAPI:
    security.totp_required_from()  # a mistyped setting stops the server here, not at the first request
    oidc_config.load_config()  # likewise for the identity provider settings
    docs = os.environ.get(DOCS_VARIABLE, "") == "1"
    app = FastAPI(
        title="Raw Bill Processor API", version=__version__, lifespan=lifespan,
        docs_url="/docs" if docs else None, redoc_url=None, openapi_url="/openapi.json" if docs else None,
    )

    origins = _list(CORS_VARIABLE)
    if "*" in origins:
        raise RuntimeError(f"{CORS_VARIABLE} must list explicit origins: '*' is not allowed because the API uses credentials.")
    if origins:
        app.add_middleware(
            CORSMiddleware, allow_origins=origins, allow_credentials=True,  # credentials: the refresh cookie; origins are explicit
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"], allow_headers=["Authorization", "Content-Type", "X-GST-Client"],
        )
    hosts = _list(HOSTS_VARIABLE)
    if hosts:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)

    @app.middleware("http")
    async def add_security_headers(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        return response

    for router in (
        system.router, auth.router, oidc.router, users.router, settings.router, master_data.router, bills.router, exceptions.router,
        gstr1.router, gstr2b.router, compliance.router, tracker.router, notifications.router, exports.router, jobs.router,
    ):
        app.include_router(router, prefix=API_PREFIX)
    return app
