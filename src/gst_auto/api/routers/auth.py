"""Sign in, refresh, sign out, and who am I."""
import logging

from fastapi import APIRouter, HTTPException, Request, Response, status

from gst_auto.api import security
from gst_auto.api.deps import UNPROCESSABLE, CurrentUser, Store
from gst_auto.api.ratelimit import login_limiter
from gst_auto.api.schemas import LoginIn, Message, PasswordChangeIn, RefreshIn, TokenOut, UserOut
from gst_auto.api.users import AuthError, Locked
from gst_auto.core.log_config import audit
from gst_auto.models import TokenPair, User

router = APIRouter(prefix="/auth", tags=["auth"])
logger = logging.getLogger(__name__)

REFRESH_COOKIE = "gst_refresh"
COOKIE_PATH = "/api/v1/auth"  # the browser sends the cookie to the auth endpoints only
CLIENT_HEADER = "X-GST-Client"  # a cookie-borne refresh must carry it: a page on another site cannot add a custom header


def user_out(user: User) -> UserOut:
    return UserOut(username=user.username, role=user.role, active=user.active, practice=user.practice)


def token_out(user: User, tokens: TokenPair, *, cookie: bool) -> TokenOut:
    return TokenOut(
        access_token=tokens.access_token, refresh_token=None if cookie else tokens.refresh_token,
        expires_in=tokens.expires_in, user=user_out(user),
    )


def _set_cookie(response: Response, request: Request, token: str) -> None:
    response.set_cookie(
        REFRESH_COOKIE, token, max_age=security.REFRESH_DAYS * 86400, path=COOKIE_PATH, httponly=True, samesite="strict",
        secure=request.url.scheme == "https",  # behind a proxy, run the server with --behind-proxy so this is right
    )


def _refresh_token(body: RefreshIn | None, request: Request) -> tuple[str, bool]:
    """The refresh token and whether it came from the cookie. A cookie needs the X-GST-Client header (CSRF guard)."""
    if body is not None and body.refresh_token:
        return body.refresh_token, False
    cookie = request.cookies.get(REFRESH_COOKIE, "")
    if not cookie:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "There is no refresh token.", headers={"WWW-Authenticate": "Bearer"})
    if CLIENT_HEADER not in request.headers:
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"Send the {CLIENT_HEADER} header with a cookie-based refresh.")
    return cookie, True


@router.post("/login", response_model=TokenOut)
def login(body: LoginIn, request: Request, response: Response, store: Store) -> TokenOut:
    """Exchange a username and password for an access token (15 minutes) and a single-use refresh token. A browser sets
    `use_cookie` so the refresh token never reaches its scripts."""
    address = request.client.host if request.client else "unknown"
    if not login_limiter.allow(address):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many sign-in attempts. Wait a minute.", headers={"Retry-After": "60"})
    try:
        user = store.authenticate(body.username, body.password)
    except Locked as exc:
        audit("login refused", user=body.username.strip().lower(), reason="locked", address=address)
        raise HTTPException(status.HTTP_423_LOCKED, str(exc)) from exc
    except AuthError as exc:
        audit("login refused", user=body.username.strip().lower(), reason="credentials", address=address)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc), headers={"WWW-Authenticate": "Bearer"}) from exc
    audit("login", user=user.username, role=user.role, address=address)
    tokens = store.issue_tokens(user)
    if body.use_cookie:
        _set_cookie(response, request, tokens.refresh_token)
    return token_out(user, tokens, cookie=body.use_cookie)


@router.post("/refresh", response_model=TokenOut)
def refresh(request: Request, response: Response, store: Store, body: RefreshIn | None = None) -> TokenOut:
    """Swap a refresh token (from the body or the cookie) for a new pair. Each refresh token works once."""
    token, from_cookie = _refresh_token(body, request)
    try:
        user, tokens = store.rotate_refresh(token)
    except AuthError as exc:
        response.delete_cookie(REFRESH_COOKIE, path=COOKIE_PATH)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc), headers={"WWW-Authenticate": "Bearer"}) from exc
    if from_cookie:
        _set_cookie(response, request, tokens.refresh_token)
    return token_out(user, tokens, cookie=from_cookie)


@router.post("/logout", response_model=Message)
def logout(request: Request, response: Response, store: Store, body: RefreshIn | None = None) -> Message:
    """End a session: the refresh token stops working (an access token lasts out its few minutes)."""
    token = (body.refresh_token if body else None) or request.cookies.get(REFRESH_COOKIE, "")
    if token:
        store.revoke_refresh(token)
    response.delete_cookie(REFRESH_COOKIE, path=COOKIE_PATH)
    return Message(detail="Signed out.")


@router.get("/me", response_model=UserOut)
def me(user: CurrentUser) -> UserOut:
    return user_out(user)


@router.post("/change-password", response_model=Message)
def change_password(body: PasswordChangeIn, user: CurrentUser, store: Store) -> Message:
    """Change your own password. Every session of yours is signed out, including this one's refresh token."""
    try:
        store.authenticate(user.username, body.current_password)
    except AuthError as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "The current password is not right.") from exc
    try:
        store.change_password(user.username, body.new_password)
    except ValueError as exc:
        raise HTTPException(UNPROCESSABLE, str(exc)) from exc
    audit("password changed", user=user.username)
    return Message(detail="Password changed. Sign in again.")
