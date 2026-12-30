"""Sign in through the identity provider (OpenID Connect): start it, and finish it when the provider sends the person back."""
import hmac
import logging
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel

from gst_auto.api import oidc
from gst_auto.api.deps import Store
from gst_auto.api.routers.auth import limited_address, set_refresh_cookie, token_out
from gst_auto.core.log_config import audit
from gst_auto.models import OidcConfig

router = APIRouter(prefix="/auth/oidc", tags=["auth"])
logger = logging.getLogger(__name__)

TRANSACTION_COOKIE = "gst_oidc"
COOKIE_PATH = "/api/v1/auth/oidc"
LOGIN_PATH = "/api/v1/auth/oidc/login"
FAILURE_STATUS = {
    "denied": status.HTTP_403_FORBIDDEN,
    "invalid": status.HTTP_400_BAD_REQUEST,
    "expired": status.HTTP_400_BAD_REQUEST,
    "failed": status.HTTP_401_UNAUTHORIZED,
    "not_registered": status.HTTP_403_FORBIDDEN,
    "inactive": status.HTTP_403_FORBIDDEN,
    "provider_unreachable": status.HTTP_502_BAD_GATEWAY,
}


class OidcStatusOut(BaseModel):
    enabled: bool
    login_url: str | None = None


def _config() -> OidcConfig:
    config = oidc.load_config()
    if config is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Signing in through an identity provider is not set up.")
    return config


def _failure(config: OidcConfig, error: oidc.OidcError) -> Response:
    """A browser that started on a web app goes back to it with a short error code; anything else gets the error as JSON."""
    response: Response
    if config.frontend_url:
        joiner = "&" if "?" in config.frontend_url else "?"
        response = RedirectResponse(f"{config.frontend_url}{joiner}{urlencode({'oidc_error': error.code})}", status_code=status.HTTP_303_SEE_OTHER)
    else:
        body = {"detail": {"code": error.code, "message": str(error)}}
        response = JSONResponse(body, status_code=FAILURE_STATUS.get(error.code, status.HTTP_400_BAD_REQUEST))
    response.delete_cookie(TRANSACTION_COOKIE, path=COOKIE_PATH)
    return response


@router.get("/status", response_model=OidcStatusOut)
def oidc_status() -> OidcStatusOut:
    """Whether signing in through an identity provider is set up, and where it starts. Public, so a sign-in page can show the button."""
    config = oidc.load_config()
    return OidcStatusOut(enabled=config is not None, login_url=LOGIN_PATH if config is not None else None)


@router.get("/login", response_class=RedirectResponse, status_code=status.HTTP_302_FOUND)
def oidc_login(request: Request) -> RedirectResponse:
    """Send the browser to the identity provider. Navigate to this address (it is not a fetch): the provider's page opens,
    and when the person has signed in there the browser comes back to /auth/oidc/callback."""
    config = _config()
    limited_address(request)
    try:
        with oidc.http_client() as client:
            endpoints = oidc.discover(config, client)
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("[OIDC] the identity provider could not be reached: %s", exc)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "The identity provider could not be reached.") from exc
    except oidc.OidcError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    state, nonce, verifier = oidc.new_transaction()
    response = RedirectResponse(oidc.authorization_url(config, endpoints, state, nonce, verifier), status_code=status.HTTP_302_FOUND)
    response.set_cookie(
        TRANSACTION_COOKIE, oidc.seal_transaction(state, nonce, verifier), max_age=oidc.TRANSACTION_MINUTES * 60, path=COOKIE_PATH,
        httponly=True, samesite="lax",  # lax: the provider sends the browser back with a top-level GET, which strict would not carry the cookie on
        secure=request.url.scheme == "https",
    )
    return response


@router.get("/callback")
def oidc_callback(
    request: Request, store: Store, code: str | None = None, state: str | None = None, error: str | None = None,
) -> Response:
    """Where the identity provider sends the browser back. It checks the sign-in, ties it to a user here and issues the
    same tokens a password sign-in does: the refresh token as an HttpOnly cookie, and the browser goes on to the configured web
    app (which then calls POST /auth/refresh to get an access token). Without a web app configured, the reply is the tokens as JSON."""
    config = _config()
    address = limited_address(request)
    try:
        if error is not None:
            raise oidc.OidcError("denied", "The sign-in was not completed at the identity provider.")
        cookie = request.cookies.get(TRANSACTION_COOKIE, "")
        if not code or not state or not cookie:
            raise oidc.OidcError("invalid", "The sign-in could not be matched to this browser. Try again.")
        expected_state, nonce, verifier = oidc.open_transaction(cookie)
        if not hmac.compare_digest(expected_state, state):
            raise oidc.OidcError("invalid", "The sign-in could not be matched to this browser. Try again.")
        try:
            with oidc.http_client() as client:
                endpoints = oidc.discover(config, client)
                id_token = oidc.exchange_code(config, endpoints, code, verifier, client)
                identity = oidc.verify_id_token(config, endpoints, id_token, nonce, client)
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("[OIDC] the identity provider could not be reached or answered badly: %s", exc)
            raise oidc.OidcError("provider_unreachable", "The identity provider could not be reached.") from exc
        user = oidc.resolve_user(store, config, identity)
    except oidc.OidcError as exc:
        audit("login refused", reason=f"oidc {exc.code}", address=address)
        return _failure(config, exc)

    tokens = store.issue_tokens(user)
    audit("login", user=user.username, role=user.role, address=address, method="oidc")
    response: Response
    if config.frontend_url:
        response = RedirectResponse(config.frontend_url, status_code=status.HTTP_303_SEE_OTHER)
    else:
        response = JSONResponse(token_out(user, tokens, cookie=True).model_dump(mode="json"))
    set_refresh_cookie(response, request, tokens.refresh_token)
    response.delete_cookie(TRANSACTION_COOKIE, path=COOKIE_PATH)
    return response
