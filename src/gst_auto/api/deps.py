"""Request-wide helpers: who is calling, what they may do, and the lock that keeps writers from overlapping."""
from collections.abc import Callable, Iterator
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from gst_auto.api import locking, security
from gst_auto.api.jobs import JobManager
from gst_auto.api.users import SqliteUserStore, UserStore
from gst_auto.models import Role, User

bearer = HTTPBearer(auto_error=False)
UNPROCESSABLE = 422  # a value the API understood but cannot accept; the detail names the field


def get_store(request: Request) -> UserStore:
    store: UserStore | None = getattr(request.app.state, "user_store", None)
    if store is None:
        store = SqliteUserStore()
        request.app.state.user_store = store
    return store


def get_jobs(request: Request) -> JobManager:
    jobs: JobManager | None = getattr(request.app.state, "jobs", None)
    if jobs is None:
        jobs = JobManager()
        request.app.state.jobs = jobs
    return jobs


Store = Annotated[UserStore, Depends(get_store)]
Jobs = Annotated[JobManager, Depends(get_jobs)]


def _signed_in_user(credentials: HTTPAuthorizationCredentials | None, store: UserStore) -> User:
    unauthorised = HTTPException(
        status.HTTP_401_UNAUTHORIZED, "Sign in first.", headers={"WWW-Authenticate": "Bearer"},
    )
    if credentials is None:
        raise unauthorised
    try:
        claims = security.decode_access_token(credentials.credentials)
        user = store.get_by_id(int(str(claims["sub"])))
    except (security.TokenError, ValueError) as exc:
        raise unauthorised from exc
    if user is None or not user.active:
        raise unauthorised
    return user


def setup_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)], store: Store,
) -> User:
    """The signed-in user, even one who still has to set up two-factor sign-in. Only the endpoints that let them do that,
    and see who they are, use this; everything else uses `current_user`."""
    return _signed_in_user(credentials, store)


def current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)], store: Store,
) -> User:
    """The signed-in user. The account is read on every call, so disabling it or changing its role takes effect at once.
    A user whose role must use two-factor sign-in (GST_AUTO_API_REQUIRE_TOTP) but has not set it up is answered 403 until
    they have, unless they have no password and can only sign in through the identity provider, whose two-factor it then is."""
    user = _signed_in_user(credentials, store)
    if security.totp_required_for(user.role) and not user.totp_enabled and user.password_login:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            {"code": "mfa_setup_required", "message": "Set up two-factor sign-in first (POST /auth/totp/setup, then /auth/totp/enable)."},
        )
    return user


CurrentUser = Annotated[User, Depends(current_user)]
SetupUser = Annotated[User, Depends(setup_user)]


def require(role: Role) -> Callable[[User], User]:
    """A dependency that lets through users whose role is at least `role` and answers 403 to the rest."""

    def check(user: CurrentUser) -> User:
        if not user.allows(role):
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"This needs the {role} role.")
        return user

    return check


Viewer = Annotated[User, Depends(require("viewer"))]
Operator = Annotated[User, Depends(require("operator"))]
Admin = Annotated[User, Depends(require("admin"))]


def exclusive(_: CurrentUser) -> Iterator[None]:
    """Hold the write lock for the whole request. It depends on the signed-in user, so anonymous callers are turned
    away before they can queue for it. While a background job holds the lock the answer is 409, not a long wait."""
    try:
        with locking.writing():
            yield
    except locking.Busy as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "A background job is running and has the files. Try again when it has finished.",
            headers={"Retry-After": str(locking.WAIT_SECONDS)},
        ) from exc
