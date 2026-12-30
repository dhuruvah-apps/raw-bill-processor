"""Sign in, refresh, sign out, and who am I."""
import logging

from fastapi import APIRouter, HTTPException, Request, Response, status

from gst_auto.api import security
from gst_auto.api.deps import UNPROCESSABLE, CurrentUser, SetupUser, Store
from gst_auto.api.ratelimit import login_limiter
from gst_auto.api.schemas import (
    LoginIn,
    LoginTotpIn,
    Message,
    MfaRequiredOut,
    PasswordChangeIn,
    RefreshIn,
    TokenOut,
    TotpDisableIn,
    TotpEnabledOut,
    TotpEnableIn,
    TotpSetupIn,
    TotpSetupOut,
    UserOut,
)
from gst_auto.api.users import AuthError, Locked, UserStore
from gst_auto.core.log_config import audit
from gst_auto.models import TokenPair, User

router = APIRouter(prefix="/auth", tags=["auth"])
logger = logging.getLogger(__name__)

REFRESH_COOKIE = "gst_refresh"
COOKIE_PATH = "/api/v1/auth"  # the browser sends the cookie to the auth endpoints only
CLIENT_HEADER = "X-GST-Client"  # a cookie-borne refresh must carry it: a page on another site cannot add a custom header


def user_out(user: User) -> UserOut:
    return UserOut(
        username=user.username, role=user.role, active=user.active, practice=user.practice, totp_enabled=user.totp_enabled,
        mfa_setup_required=security.totp_required_for(user.role) and not user.totp_enabled and user.password_login,
        email=user.email, password_login=user.password_login,
    )


def token_out(user: User, tokens: TokenPair, *, cookie: bool) -> TokenOut:
    return TokenOut(
        access_token=tokens.access_token, refresh_token=None if cookie else tokens.refresh_token,
        expires_in=tokens.expires_in, user=user_out(user),
    )


def set_refresh_cookie(response: Response, request: Request, token: str) -> None:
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


def limited_address(request: Request) -> str:
    """Who is signing in, for the rate limit and the log. Raises 429 when this address has tried too often."""
    address = request.client.host if request.client else "unknown"
    if not login_limiter.allow(address):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many sign-in attempts. Wait a minute.", headers={"Retry-After": "60"})
    return address


def _signed_in(user: User, store: UserStore, request: Request, response: Response, *, cookie: bool, address: str, second_factor: bool) -> TokenOut:
    audit("login", user=user.username, role=user.role, address=address, second_factor=second_factor)
    tokens = store.issue_tokens(user)
    if cookie:
        set_refresh_cookie(response, request, tokens.refresh_token)
    return token_out(user, tokens, cookie=cookie)


@router.post("/login", response_model=TokenOut | MfaRequiredOut)
def login(body: LoginIn, request: Request, response: Response, store: Store) -> TokenOut | MfaRequiredOut:
    """Exchange a username and password for an access token (15 minutes) and a single-use refresh token. A browser sets
    `use_cookie` so the refresh token never reaches its scripts. A user with two-factor sign-in on gets `mfa_required`
    and an `mfa_token` instead, and finishes with POST /auth/login/totp."""
    address = limited_address(request)
    try:
        user = store.authenticate(body.username, body.password)
    except Locked as exc:
        audit("login refused", user=body.username.strip().lower(), reason="locked", address=address)
        raise HTTPException(status.HTTP_423_LOCKED, str(exc)) from exc
    except AuthError as exc:
        audit("login refused", user=body.username.strip().lower(), reason="credentials", address=address)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc), headers={"WWW-Authenticate": "Bearer"}) from exc
    if user.totp_enabled:
        audit("login password accepted", user=user.username, address=address, waiting_for="second factor")
        return MfaRequiredOut(mfa_token=security.create_mfa_token(user.id), expires_in=security.MFA_MINUTES * 60)
    return _signed_in(user, store, request, response, cookie=body.use_cookie, address=address, second_factor=False)


@router.post("/login/totp", response_model=TokenOut)
def login_totp(body: LoginTotpIn, request: Request, response: Response, store: Store) -> TokenOut:
    """The second step of signing in with two-factor on: the `mfa_token` from POST /auth/login and the code from the
    authenticator app (or an unused recovery code). Wrong codes count toward the same lock-out as wrong passwords."""
    address = limited_address(request)
    try:
        user_id = security.decode_mfa_token(body.mfa_token)
    except security.TokenError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "That sign-in step has expired. Sign in again.", headers={"WWW-Authenticate": "Bearer"}) from exc
    try:
        user = store.verify_second_factor(user_id, body.code)
    except Locked as exc:
        audit("login refused", user=str(user_id), reason="locked", address=address)
        raise HTTPException(status.HTTP_423_LOCKED, str(exc)) from exc
    except AuthError as exc:
        audit("login refused", user=str(user_id), reason="second factor", address=address)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc), headers={"WWW-Authenticate": "Bearer"}) from exc
    return _signed_in(user, store, request, response, cookie=body.use_cookie, address=address, second_factor=True)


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
        set_refresh_cookie(response, request, tokens.refresh_token)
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
def me(user: SetupUser) -> UserOut:
    """Who you are. `mfa_setup_required` says that your role must use two-factor sign-in and you have not set it up yet:
    until you have, every other endpoint answers 403 `mfa_setup_required`."""
    return user_out(user)


@router.post("/change-password", response_model=Message)
def change_password(body: PasswordChangeIn, user: SetupUser, store: Store) -> Message:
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


# ---------- two-factor sign-in ----------
def _password_is_right(store: UserStore, user: User, password: str) -> None:
    try:
        store.authenticate(user.username, password)
    except AuthError as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "The current password is not right.") from exc


def _code_is_right(store: UserStore, user: User, code: str) -> None:
    try:
        store.verify_second_factor(user.id, code)
    except Locked as exc:
        raise HTTPException(status.HTTP_423_LOCKED, str(exc)) from exc
    except AuthError as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from exc


@router.post("/totp/setup", response_model=TotpSetupOut)
def totp_setup(body: TotpSetupIn, user: SetupUser, store: Store) -> TotpSetupOut:
    """Start setting up two-factor sign-in: a new secret to put in an authenticator app, as text and as an otpauth:// address
    for a QR code. It does nothing to sign-in until POST /auth/totp/enable has seen a code from the app. Asks for your
    password, so a stolen access token cannot enrol someone else's phone. Calling it again makes a new secret."""
    _password_is_right(store, user, body.current_password)
    try:
        secret = store.begin_totp(user.username)
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    audit("totp setup started", user=user.username)
    return TotpSetupOut(secret=secret, otpauth_uri=security.totp_uri(secret, user.username))


@router.post("/totp/enable", response_model=TotpEnabledOut)
def totp_enable(body: TotpEnableIn, user: SetupUser, store: Store) -> TotpEnabledOut:
    """Turn two-factor sign-in on, with a code from the app that has the secret from the setup. The reply holds the one-time
    recovery codes, which are shown only this once."""
    try:
        codes = store.confirm_totp(user.username, body.code)
    except Locked as exc:
        raise HTTPException(status.HTTP_423_LOCKED, str(exc)) from exc
    except AuthError as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    audit("totp enabled", user=user.username)
    return TotpEnabledOut(recovery_codes=codes)


@router.post("/totp/disable", response_model=Message)
def totp_disable(body: TotpDisableIn, user: CurrentUser, store: Store) -> Message:
    """Turn two-factor sign-in off. Needs your password and a current code (or an unused recovery code). Your sessions end."""
    if not user.totp_enabled:
        raise HTTPException(status.HTTP_409_CONFLICT, "Two-factor sign-in is not on.")
    _password_is_right(store, user, body.current_password)
    _code_is_right(store, user, body.code)
    store.disable_totp(user.username)
    audit("totp disabled", user=user.username, by=user.username)
    return Message(detail="Two-factor sign-in is off. Sign in again.")
