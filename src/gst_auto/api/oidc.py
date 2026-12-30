"""Signing in through an OpenID Connect identity provider: the authorization code flow with PKCE.

The browser is sent to the provider, the person signs in there (with the provider's own two-factor), and the provider sends
back a code. The API exchanges the code for an ID token, checks the token (signature against the provider's published keys,
issuer, audience, expiry and the nonce of this very sign-in) and then issues its own access and refresh tokens, so everything
after sign-in works as it does for a password. Nothing the browser sends is trusted before it has been checked: the state
and the PKCE verifier travel in a signed, short-lived cookie that only this browser has.
"""
import base64
import hashlib
import hmac
import logging
import os
import secrets
import time
from datetime import UTC, datetime, timedelta
from typing import cast
from urllib.parse import urlencode, urlparse

import httpx
import jwt
from jwt import PyJWK, PyJWKSet

from gst_auto.api import security
from gst_auto.api.users import UserStore
from gst_auto.core.log_config import audit
from gst_auto.models import OidcConfig, OidcEndpoints, OidcIdentity, User

logger = logging.getLogger(__name__)

ISSUER_VARIABLE = "GST_AUTO_API_OIDC_ISSUER"
CLIENT_ID_VARIABLE = "GST_AUTO_API_OIDC_CLIENT_ID"
CLIENT_SECRET_VARIABLE = "GST_AUTO_API_OIDC_CLIENT_SECRET"
REDIRECT_URI_VARIABLE = "GST_AUTO_API_OIDC_REDIRECT_URI"
SCOPES_VARIABLE = "GST_AUTO_API_OIDC_SCOPES"
FRONTEND_URL_VARIABLE = "GST_AUTO_API_OIDC_FRONTEND_URL"
AUTO_CREATE_VARIABLE = "GST_AUTO_API_OIDC_AUTO_CREATE_DOMAINS"
OTHER_VARIABLES = (CLIENT_ID_VARIABLE, CLIENT_SECRET_VARIABLE, REDIRECT_URI_VARIABLE, SCOPES_VARIABLE, FRONTEND_URL_VARIABLE, AUTO_CREATE_VARIABLE)

ALLOWED_ALGORITHMS = ("RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512")  # never HS*, never none
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
TRANSACTION_MINUTES = 10
TIMEOUT_SECONDS = 10
CACHE_SECONDS = 3600
KEY_REFETCH_SECONDS = 60  # an unknown key id causes at most one refetch of the provider's keys a minute
LEEWAY_SECONDS = 60
SUBJECT_MAX = 255


class OidcError(Exception):
    """A sign-in through the provider did not work. `code` is short and safe to hand to a browser; the message is safe to show."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


_endpoint_cache: dict[str, tuple[float, OidcEndpoints]] = {}
_key_cache: dict[str, tuple[float, PyJWKSet]] = {}


def _clock() -> float:
    return time.monotonic()


def reset_cache() -> None:
    _endpoint_cache.clear()
    _key_cache.clear()


def http_client() -> httpx.Client:
    """The client used to talk to the provider: no redirects followed, and a time limit."""
    return httpx.Client(timeout=TIMEOUT_SECONDS, follow_redirects=False)


# ---------- configuration ----------
def _check_url(name: str, value: str) -> str:
    parts = urlparse(value)
    local = (parts.hostname or "") in LOCAL_HOSTS
    if parts.scheme != "https" and not (parts.scheme == "http" and local):
        raise RuntimeError(f"{name} must be an https address (http only for localhost): '{value}'.")
    if not parts.netloc or parts.username or parts.password or parts.fragment:
        raise RuntimeError(f"{name} is not a plain web address: '{value}'.")
    return value


def load_config() -> OidcConfig | None:
    """The identity provider settings from the environment, or None when none is set up. Raises RuntimeError for a setting that
    is incomplete or unsafe, so a mistake stops the server instead of leaving sign-in half configured."""
    issuer = os.environ.get(ISSUER_VARIABLE, "").strip()
    if not issuer:
        stray = [name for name in OTHER_VARIABLES if os.environ.get(name, "").strip()]
        if stray:
            raise RuntimeError(f"{', '.join(stray)} is set but {ISSUER_VARIABLE} is not.")
        return None
    client_id = os.environ.get(CLIENT_ID_VARIABLE, "").strip()
    redirect_uri = os.environ.get(REDIRECT_URI_VARIABLE, "").strip()
    if not client_id or not redirect_uri:
        raise RuntimeError(f"With {ISSUER_VARIABLE} set, {CLIENT_ID_VARIABLE} and {REDIRECT_URI_VARIABLE} are needed too.")
    scopes = tuple(os.environ.get(SCOPES_VARIABLE, "").split()) or ("openid", "email", "profile")
    frontend = os.environ.get(FRONTEND_URL_VARIABLE, "").strip()
    domains = frozenset(item.strip().lstrip("@").lower() for item in os.environ.get(AUTO_CREATE_VARIABLE, "").split(",") if item.strip())
    for domain in domains:
        if "." not in domain or "@" in domain or any(ch.isspace() for ch in domain):
            raise RuntimeError(f"{AUTO_CREATE_VARIABLE} must list domains such as example.com: '{domain}'.")
    return OidcConfig(
        issuer=_check_url(ISSUER_VARIABLE, issuer),
        client_id=client_id,
        client_secret=os.environ.get(CLIENT_SECRET_VARIABLE, "").strip(),
        redirect_uri=_check_url(REDIRECT_URI_VARIABLE, redirect_uri),
        scopes=scopes if "openid" in scopes else ("openid", *scopes),
        frontend_url=_check_url(FRONTEND_URL_VARIABLE, frontend) if frontend else "",
        auto_create_domains=domains,
    )


# ---------- talking to the provider ----------
def _address_in(document: dict[str, object], name: str) -> str:
    value = document.get(name)
    if not isinstance(value, str):
        raise OidcError("failed", "The identity provider's configuration is incomplete.")
    try:
        return _check_url(name, value)
    except RuntimeError as exc:
        logger.warning("[OIDC] %s", exc)
        raise OidcError("failed", "The identity provider's configuration is not acceptable.") from exc


def discover(config: OidcConfig, client: httpx.Client) -> OidcEndpoints:
    """The provider's addresses, from its discovery document (kept for an hour). Its `issuer` must be the one configured."""
    cached = _endpoint_cache.get(config.issuer)
    if cached is not None and _clock() - cached[0] < CACHE_SECONDS:
        return cached[1]
    response = client.get(f"{config.issuer.rstrip('/')}/.well-known/openid-configuration")
    response.raise_for_status()
    document = cast("dict[str, object]", response.json())
    if document.get("issuer") != config.issuer:
        logger.warning("[OIDC] the provider says its issuer is %r, not the configured one", document.get("issuer"))
        raise OidcError("failed", "The identity provider is not the one configured.")
    endpoints = OidcEndpoints(
        authorization=_address_in(document, "authorization_endpoint"),
        token=_address_in(document, "token_endpoint"),
        jwks_uri=_address_in(document, "jwks_uri"),
    )
    _endpoint_cache[config.issuer] = (_clock(), endpoints)
    return endpoints


def _fetch_keys(endpoints: OidcEndpoints, client: httpx.Client) -> PyJWKSet:
    response = client.get(endpoints.jwks_uri)
    response.raise_for_status()
    try:
        keys = PyJWKSet.from_dict(cast("dict[str, object]", response.json()))
    except jwt.PyJWTError as exc:
        logger.warning("[OIDC] the provider's keys could not be read: %s", exc)
        raise OidcError("failed", "The identity provider's signing keys could not be read.") from exc
    _key_cache[endpoints.jwks_uri] = (_clock(), keys)
    return keys


def _pick(keys: PyJWKSet, key_id: object) -> PyJWK | None:
    for jwk in keys.keys:
        if jwk.key_id == key_id or (key_id is None and len(keys.keys) == 1):
            return jwk
    return None


def _signing_key(endpoints: OidcEndpoints, key_id: object, client: httpx.Client) -> PyJWK:
    """The provider's key with this id. Keys are kept for an hour; an id that is not among them (the provider changed its keys)
    fetches them again, but not more than once a minute."""
    cached = _key_cache.get(endpoints.jwks_uri)
    if cached is None or _clock() - cached[0] >= CACHE_SECONDS:
        jwk = _pick(_fetch_keys(endpoints, client), key_id)
    else:
        jwk = _pick(cached[1], key_id)
        if jwk is None and _clock() - cached[0] >= KEY_REFETCH_SECONDS:
            jwk = _pick(_fetch_keys(endpoints, client), key_id)
    if jwk is None:
        logger.warning("[OIDC] no signing key with id %r", key_id)
        raise OidcError("failed", "The sign-in could not be verified.")
    return jwk


# ---------- one sign-in ----------
def new_transaction() -> tuple[str, str, str]:
    """A fresh ``(state, nonce, PKCE verifier)`` for one sign-in."""
    return secrets.token_urlsafe(32), secrets.token_urlsafe(32), secrets.token_urlsafe(64)


def _challenge(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")


def authorization_url(config: OidcConfig, endpoints: OidcEndpoints, state: str, nonce: str, verifier: str) -> str:
    query = urlencode({
        "response_type": "code", "client_id": config.client_id, "redirect_uri": config.redirect_uri, "scope": " ".join(config.scopes),
        "state": state, "nonce": nonce, "code_challenge": _challenge(verifier), "code_challenge_method": "S256",
    })
    return f"{endpoints.authorization}{'&' if '?' in endpoints.authorization else '?'}{query}"


def seal_transaction(state: str, nonce: str, verifier: str) -> str:
    """What the browser keeps in a cookie between leaving for the provider and coming back: signed, so it cannot be changed."""
    now = datetime.now(UTC)
    claims = {"iss": security.ISSUER, "typ": "oidc", "st": state, "nn": nonce, "cv": verifier, "iat": now, "exp": now + timedelta(minutes=TRANSACTION_MINUTES)}
    return jwt.encode(claims, security.signing_secret(), algorithm=security.ALGORITHM)


def open_transaction(cookie: str) -> tuple[str, str, str]:
    """The ``(state, nonce, verifier)`` sealed into the cookie. Raises OidcError when it is missing, forged or too old."""
    try:
        claims = cast(
            "dict[str, object]",
            jwt.decode(cookie, security.signing_secret(), algorithms=[security.ALGORITHM], issuer=security.ISSUER, options={"require": ["exp"]}),
        )
    except jwt.ExpiredSignatureError as exc:
        raise OidcError("expired", "The sign-in took too long. Try again.") from exc
    except jwt.PyJWTError as exc:
        raise OidcError("invalid", "The sign-in could not be matched to this browser. Try again.") from exc
    if claims.get("typ") != "oidc":
        raise OidcError("invalid", "The sign-in could not be matched to this browser. Try again.")
    return str(claims.get("st", "")), str(claims.get("nn", "")), str(claims.get("cv", ""))


def exchange_code(config: OidcConfig, endpoints: OidcEndpoints, code: str, verifier: str, client: httpx.Client) -> str:
    """Trade the code for the provider's ID token."""
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": config.redirect_uri, "code_verifier": verifier}
    if config.client_secret:
        response = client.post(endpoints.token, data=form, auth=(config.client_id, config.client_secret))
    else:
        response = client.post(endpoints.token, data={**form, "client_id": config.client_id})
    if response.status_code != 200:
        logger.warning("[OIDC] the token endpoint answered HTTP %s", response.status_code)
        raise OidcError("failed", "The identity provider did not accept the sign-in.")
    body = cast("dict[str, object]", response.json())
    id_token = body.get("id_token")
    if not isinstance(id_token, str) or not id_token:
        raise OidcError("failed", "The identity provider did not return an ID token.")
    return id_token


def verify_id_token(config: OidcConfig, endpoints: OidcEndpoints, id_token: str, nonce: str, client: httpx.Client) -> OidcIdentity:
    """Who the ID token says signed in, once its signature, issuer, audience, dates and nonce have all been checked."""
    try:
        header = jwt.get_unverified_header(id_token)
    except jwt.PyJWTError as exc:
        raise OidcError("failed", "The sign-in could not be verified.") from exc
    algorithm = header.get("alg")
    if algorithm not in ALLOWED_ALGORITHMS:
        logger.warning("[OIDC] an ID token with the algorithm %r was refused", algorithm)
        raise OidcError("failed", "The sign-in could not be verified.")
    jwk = _signing_key(endpoints, header.get("kid"), client)
    try:
        claims = cast(
            "dict[str, object]",
            jwt.decode(
                id_token, jwk, algorithms=[str(algorithm)], audience=config.client_id, issuer=config.issuer, leeway=LEEWAY_SECONDS,
                options={"require": ["exp", "iat", "sub", "iss", "aud"]},
            ),
        )
    except jwt.PyJWTError as exc:
        logger.warning("[OIDC] an ID token was refused: %s", exc)
        raise OidcError("failed", "The sign-in could not be verified.") from exc
    if not hmac.compare_digest(str(claims.get("nonce", "")), nonce):
        logger.warning("[OIDC] an ID token with the wrong nonce was refused")
        raise OidcError("failed", "The sign-in could not be verified.")
    audience = claims.get("aud")
    if isinstance(audience, list) and len(cast("list[object]", audience)) > 1 and claims.get("azp") != config.client_id:
        raise OidcError("failed", "The sign-in could not be verified.")
    subject = str(claims.get("sub", ""))
    if not subject or len(subject) > SUBJECT_MAX:
        raise OidcError("failed", "The sign-in could not be verified.")
    return OidcIdentity(
        issuer=config.issuer, subject=subject, email=str(claims.get("email", "")).strip().lower(),
        email_verified=claims.get("email_verified") in (True, "true"), name=str(claims.get("name", "")),
    )


# ---------- who the person is here ----------
def resolve_user(store: UserStore, config: OidcConfig, identity: OidcIdentity) -> User:
    """The user a verified identity signs in as. A known identity is the user it was tied to. Otherwise the verified e-mail
    address is matched to a user an admin registered with it, and the identity is tied to that user. Only for an e-mail domain
    the deployment lists is a new viewer made. An unverified address is never used: anyone can claim one at some providers."""
    user = store.find_by_identity(identity.issuer, identity.subject)
    if user is None:
        if not identity.email or not identity.email_verified:
            raise OidcError("not_registered", "The identity provider did not give a verified e-mail address.")
        user = store.find_by_email(identity.email)
        if user is not None:
            if not user.active:
                raise OidcError("inactive", "This account is switched off.")
            if store.has_identity(user.id, identity.issuer):
                raise OidcError("not_registered", "This user is already tied to another account at the provider. An admin can unlink it.")
            store.link_identity(user.id, identity.issuer, identity.subject)
        else:
            if identity.email.rpartition("@")[2] not in config.auto_create_domains:
                raise OidcError("not_registered", "No user is registered for this e-mail address. Ask an admin to add you.")
            user = store.create_oidc_user(identity.email, "viewer")
            store.link_identity(user.id, identity.issuer, identity.subject)
            audit("user created", user=user.username, role=user.role, by="oidc sign-in", email=True)
    if not user.active:
        raise OidcError("inactive", "This account is switched off.")
    return user
