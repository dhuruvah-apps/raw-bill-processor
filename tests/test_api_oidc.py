"""Signing in through an OpenID Connect identity provider, against a fake provider that is run in the test."""
import base64
import hashlib
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import cast
from urllib.parse import parse_qs, parse_qsl, urlparse

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from httpx2 import Response
from jwt.algorithms import RSAAlgorithm

from gst_auto.api import oidc, security
from gst_auto.api.app import create_app
from gst_auto.api.ratelimit import login_limiter
from gst_auto.api.users import SqliteUserStore, clean_email
from gst_auto.models import Role
from tests.api_helpers import PASSWORD, sign_in, url
from tests.sample_clients import Workspace

ISSUER = "https://idp.example.com"
CLIENT_ID = "bill-processor"
CLIENT_SECRET = "a-client-secret-from-the-provider"
CALLBACK = "https://api.example.com/api/v1/auth/oidc/callback"
FRONTEND = "https://app.example.com/signed-in"
WEB = {"X-GST-Client": "web"}

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _jwk(key: rsa.RSAPrivateKey, kid: str) -> dict[str, object]:
    public = cast("dict[str, object]", RSAAlgorithm.to_jwk(key.public_key(), as_dict=True))
    return {**public, "kid": kid, "use": "sig", "alg": "RS256"}


class Idp:
    """A provider that does what a real one does: discovery, keys, and a token endpoint that checks the client, the redirect address and PKCE."""

    def __init__(self) -> None:
        self.codes: dict[str, dict[str, str]] = {}
        self.mode = "normal"
        self.claims: dict[str, object] = {}
        self.signing_key = KEY
        self.kid = "key-1"
        self.discovery_issuer = ISSUER
        self.published = [_jwk(KEY, "key-1")]
        self.token_requests = 0

    def authorize(self, location: str, *, sub: str = "sub-asha", email: str | None = "asha@example.com", verified: bool = True) -> str:
        """What the provider does once the person has signed in: remember the request and hand back a code."""
        query = {name: values[0] for name, values in parse_qs(urlparse(location).query).items()}
        assert query["response_type"] == "code" and query["code_challenge_method"] == "S256" and query["client_id"] == CLIENT_ID
        assert query["redirect_uri"] == CALLBACK and "openid" in query["scope"].split()
        code = f"code-{len(self.codes) + 1}-{sub}"
        self.codes[code] = {"nonce": query["nonce"], "challenge": query["code_challenge"], "sub": sub, "email": email or "", "verified": str(verified)}
        return code

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/.well-known/openid-configuration":
            return httpx.Response(200, json={
                "issuer": self.discovery_issuer, "authorization_endpoint": f"{ISSUER}/authorize", "token_endpoint": f"{ISSUER}/token", "jwks_uri": f"{ISSUER}/jwks",
            })
        if path == "/jwks":
            return httpx.Response(200, json={"keys": self.published})
        if path == "/token":
            return self._token(request)
        return httpx.Response(404)

    def _token(self, request: httpx.Request) -> httpx.Response:
        self.token_requests += 1
        if self.mode == "down":
            raise httpx.ConnectError("the provider is down", request=request)
        expected = "Basic " + base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
        form = dict(parse_qsl(request.content.decode()))
        entry = self.codes.pop(form.get("code", ""), None)  # a code works once
        challenge = base64.urlsafe_b64encode(hashlib.sha256(form.get("code_verifier", "").encode()).digest()).rstrip(b"=").decode()
        if (
            self.mode == "token_refused" or entry is None or request.headers.get("authorization") != expected or form.get("grant_type") != "authorization_code"
            or form.get("redirect_uri") != CALLBACK or challenge != entry["challenge"]
        ):
            return httpx.Response(400, json={"error": "invalid_grant"})
        now = datetime.now(UTC)
        claims: dict[str, object] = {
            "iss": ISSUER, "aud": CLIENT_ID, "sub": entry["sub"], "iat": now, "exp": now + timedelta(minutes=5), "nonce": entry["nonce"],
            "name": "Asha Raman", "email_verified": entry["verified"] == "True",
        }
        if entry["email"]:
            claims["email"] = entry["email"]
        claims.update(self.claims)
        return httpx.Response(200, json={"id_token": self._sign(claims), "access_token": "opaque", "token_type": "Bearer"})

    def _sign(self, claims: dict[str, object]) -> str:
        if self.mode == "hs256":
            return jwt.encode(claims, CLIENT_SECRET, algorithm="HS256", headers={"kid": self.kid})
        if self.mode == "none":
            return jwt.encode(claims, "", algorithm="none")
        if self.mode == "other_key":
            return jwt.encode(claims, OTHER_KEY, algorithm="RS256", headers={"kid": self.kid})
        if self.mode == "unknown_kid":
            return jwt.encode(claims, self.signing_key, algorithm="RS256", headers={"kid": "nobody-has-this"})
        return jwt.encode(claims, self.signing_key, algorithm="RS256", headers={"kid": self.kid})


@pytest.fixture(autouse=True)
def fresh_state() -> Iterator[None]:
    login_limiter.reset()
    oidc.reset_cache()
    yield
    login_limiter.reset()
    oidc.reset_cache()


@pytest.fixture
def idp(monkeypatch: pytest.MonkeyPatch) -> Idp:
    provider = Idp()
    monkeypatch.setattr(oidc, "http_client", lambda: httpx.Client(transport=httpx.MockTransport(provider.handler)))
    return provider


def configure(monkeypatch: pytest.MonkeyPatch, *, frontend: str | None = FRONTEND, domains: str = "") -> None:
    monkeypatch.setenv(oidc.ISSUER_VARIABLE, ISSUER)
    monkeypatch.setenv(oidc.CLIENT_ID_VARIABLE, CLIENT_ID)
    monkeypatch.setenv(oidc.CLIENT_SECRET_VARIABLE, CLIENT_SECRET)
    monkeypatch.setenv(oidc.REDIRECT_URI_VARIABLE, CALLBACK)
    monkeypatch.setenv(oidc.FRONTEND_URL_VARIABLE, frontend or "")
    monkeypatch.setenv(oidc.AUTO_CREATE_VARIABLE, domains)


@pytest.fixture
def api(workspace: Workspace, idp: Idp, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    configure(monkeypatch)
    return TestClient(create_app())


def register(username: str = "asha", email: str = "asha@example.com", role: Role = "operator", password: str | None = None) -> None:
    SqliteUserStore().create_user(username, password, role, email=email)


def through_the_provider(
    api: TestClient, idp: Idp, *, state: str | None = None, sub: str = "sub-asha", email: str | None = "asha@example.com", verified: bool = True,
) -> Response:
    """Start a sign-in, let the person sign in at the provider, and return what the callback answers."""
    login_limiter.reset()
    start = api.get(url("/auth/oidc/login"), follow_redirects=False)
    assert start.status_code == 302, start.text
    code = idp.authorize(start.headers["location"], sub=sub, email=email, verified=verified)
    sent_state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
    return api.get(url("/auth/oidc/callback"), params={"code": code, "state": state or sent_state}, follow_redirects=False)


def error_of(reply: Response) -> str:
    """The error code a failed sign-in sent the browser back to the web app with."""
    assert reply.status_code == 303, reply.text
    location = urlparse(reply.headers["location"])
    assert f"{location.scheme}://{location.netloc}{location.path}" == FRONTEND
    return parse_qs(location.query)["oidc_error"][0]


def access_token_after(api: TestClient) -> str:
    """What the web app does after the redirect: trade the refresh cookie for an access token."""
    reply = api.post(url("/auth/refresh"), headers=WEB)
    assert reply.status_code == 200, reply.text
    return cast("str", reply.json()["access_token"])


# ---------- is it set up ----------
def test_without_settings_it_is_off_and_nothing_answers(workspace: Workspace) -> None:
    api = TestClient(create_app())

    assert api.get(url("/auth/oidc/status")).json() == {"enabled": False, "login_url": None}
    assert api.get(url("/auth/oidc/login"), follow_redirects=False).status_code == 404
    assert api.get(url("/auth/oidc/callback"), params={"code": "x", "state": "y"}).status_code == 404


def test_with_settings_the_status_says_where_to_start(api: TestClient) -> None:
    assert api.get(url("/auth/oidc/status")).json() == {"enabled": True, "login_url": "/api/v1/auth/oidc/login"}


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({oidc.ISSUER_VARIABLE: "http://idp.example.com"}, "https"),
        ({oidc.CLIENT_ID_VARIABLE: ""}, "CLIENT_ID"),
        ({oidc.REDIRECT_URI_VARIABLE: ""}, "REDIRECT_URI"),
        ({oidc.REDIRECT_URI_VARIABLE: "http://api.example.com/cb"}, "https"),
        ({oidc.FRONTEND_URL_VARIABLE: "http://app.example.com"}, "https"),
        ({oidc.AUTO_CREATE_VARIABLE: "example"}, "domains"),
        ({oidc.AUTO_CREATE_VARIABLE: "a@example.com"}, "domains"),
        ({oidc.ISSUER_VARIABLE: "https://user:pw@idp.example.com"}, "plain web address"),
    ],
)
def test_an_incomplete_or_unsafe_setting_stops_the_server(monkeypatch: pytest.MonkeyPatch, changes: dict[str, str], message: str) -> None:
    configure(monkeypatch)
    for name, value in changes.items():
        monkeypatch.setenv(name, value)

    with pytest.raises(RuntimeError, match=message):
        create_app()


def test_settings_without_an_issuer_are_a_mistake_not_a_silent_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(oidc.CLIENT_ID_VARIABLE, CLIENT_ID)

    with pytest.raises(RuntimeError, match="is set but GST_AUTO_API_OIDC_ISSUER is not"):
        create_app()


def test_localhost_may_use_plain_http_for_development(monkeypatch: pytest.MonkeyPatch) -> None:
    configure(monkeypatch)
    monkeypatch.setenv(oidc.ISSUER_VARIABLE, "http://localhost:8080/realms/test")
    monkeypatch.setenv(oidc.REDIRECT_URI_VARIABLE, "http://127.0.0.1:8000/api/v1/auth/oidc/callback")

    assert create_app() is not None


# ---------- starting ----------
def test_login_sends_the_browser_to_the_provider_with_pkce_state_and_a_cookie_only_this_browser_has(api: TestClient, idp: Idp) -> None:
    start = api.get(url("/auth/oidc/login"), follow_redirects=False)

    location = urlparse(start.headers["location"])
    query = {name: values[0] for name, values in parse_qs(location.query).items()}
    assert start.status_code == 302 and f"{location.scheme}://{location.netloc}{location.path}" == f"{ISSUER}/authorize"
    assert query["response_type"] == "code" and query["client_id"] == CLIENT_ID and query["redirect_uri"] == CALLBACK
    assert query["scope"] == "openid email profile" and query["code_challenge_method"] == "S256"
    assert len(query["state"]) >= 40 and len(query["nonce"]) >= 40 and query["state"] != query["nonce"]
    cookie = start.headers["set-cookie"]
    assert cookie.startswith("gst_oidc=") and "HttpOnly" in cookie and "SameSite=lax" in cookie and "Path=/api/v1/auth/oidc" in cookie


def test_each_sign_in_gets_its_own_state_nonce_and_verifier(api: TestClient) -> None:
    first = parse_qs(urlparse(api.get(url("/auth/oidc/login"), follow_redirects=False).headers["location"]).query)
    second = parse_qs(urlparse(api.get(url("/auth/oidc/login"), follow_redirects=False).headers["location"]).query)

    assert all(first[name] != second[name] for name in ("state", "nonce", "code_challenge"))


def test_a_provider_that_cannot_be_reached_is_a_502(api: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    monkeypatch.setattr(oidc, "http_client", lambda: httpx.Client(transport=httpx.MockTransport(refuse)))

    assert api.get(url("/auth/oidc/login"), follow_redirects=False).status_code == 502


def test_a_provider_that_says_it_is_someone_else_is_refused(api: TestClient, idp: Idp) -> None:
    idp.discovery_issuer = "https://evil.example.com"

    assert api.get(url("/auth/oidc/login"), follow_redirects=False).status_code == 502


# ---------- signing in ----------
def test_a_registered_user_signs_in_and_the_web_app_gets_a_refresh_cookie(api: TestClient, idp: Idp) -> None:
    register(email="Asha@Example.com")  # stored lower case

    reply = through_the_provider(api, idp)

    assert reply.status_code == 303 and reply.headers["location"] == FRONTEND
    cookies = reply.headers.get_list("set-cookie")
    refresh = next(cookie for cookie in cookies if cookie.startswith("gst_refresh="))
    assert "HttpOnly" in refresh and "SameSite=strict" in refresh.replace("Strict", "strict")
    assert any(cookie.startswith("gst_oidc=") and "Max-Age=0" in cookie for cookie in cookies)  # the one-time cookie is gone
    token = access_token_after(api)
    me = api.get(url("/auth/me"), headers={"Authorization": f"Bearer {token}"}).json()
    assert (me["username"], me["role"], me["email"], me["password_login"]) == ("asha", "operator", "asha@example.com", False)


def test_the_identity_is_remembered_so_a_changed_email_still_signs_in_the_same_user(api: TestClient, idp: Idp) -> None:
    register()
    through_the_provider(api, idp)

    again = through_the_provider(api, idp, email="asha.new@example.com")  # same provider account, new address

    assert again.status_code == 303 and again.headers["location"] == FRONTEND
    token = access_token_after(api)
    assert api.get(url("/auth/me"), headers={"Authorization": f"Bearer {token}"}).json()["username"] == "asha"


def test_a_user_with_a_password_may_use_the_provider_too(api: TestClient, idp: Idp) -> None:
    register(password=PASSWORD)

    assert through_the_provider(api, idp).headers["location"] == FRONTEND
    assert api.post(url("/auth/login"), json={"username": "asha", "password": PASSWORD}).status_code == 200


def test_without_a_web_app_the_callback_answers_with_the_tokens(workspace: Workspace, idp: Idp, monkeypatch: pytest.MonkeyPatch) -> None:
    configure(monkeypatch, frontend=None)
    api = TestClient(create_app())
    register()

    reply = through_the_provider(api, idp)

    body = reply.json()
    assert reply.status_code == 200 and body["user"]["username"] == "asha" and body["refresh_token"] is None
    assert api.get(url("/auth/me"), headers={"Authorization": f"Bearer {body['access_token']}"}).status_code == 200
    assert "gst_refresh=" in reply.headers["set-cookie"]


def test_a_user_who_only_has_the_provider_cannot_use_a_password(api: TestClient, idp: Idp) -> None:
    register()

    attempt = api.post(url("/auth/login"), json={"username": "asha", "password": PASSWORD})

    assert attempt.status_code == 401


# ---------- refusals ----------
@pytest.mark.parametrize(
    ("email", "verified"),
    [
        ("stranger@example.com", True),  # nobody registered that address
        ("asha@example.com", False),  # a registered address the provider does not vouch for
        (None, True),
    ],
)
def test_a_person_who_is_not_registered_or_not_verified_is_refused(api: TestClient, idp: Idp, email: str | None, verified: bool) -> None:
    register()

    reply = through_the_provider(api, idp, email=email, verified=verified)

    assert error_of(reply) == "not_registered"
    assert not any(cookie.startswith("gst_refresh=") for cookie in reply.headers.get_list("set-cookie"))


def test_a_switched_off_user_is_refused_even_with_a_remembered_identity(api: TestClient, idp: Idp) -> None:
    register()
    other_admin = SqliteUserStore()
    other_admin.create_user("boss", PASSWORD, "admin")
    through_the_provider(api, idp)
    other_admin.update("asha", active=False)

    assert error_of(through_the_provider(api, idp)) == "inactive"


def test_a_second_provider_account_with_the_same_email_does_not_take_over_a_linked_user(api: TestClient, idp: Idp) -> None:
    register()
    through_the_provider(api, idp, sub="sub-asha")

    reply = through_the_provider(api, idp, sub="sub-someone-else")  # the address changed hands at the provider

    assert error_of(reply) == "not_registered"


def test_an_admin_can_unlink_the_identity_so_the_next_sign_in_matches_again(api: TestClient, idp: Idp) -> None:
    register()
    through_the_provider(api, idp, sub="sub-asha")
    admin = sign_in(api, "admin")

    unlinked = api.delete(url("/users/asha/oidc"), headers=admin)
    again = through_the_provider(api, idp, sub="sub-new-person")

    assert unlinked.status_code == 200 and again.status_code == 303 and again.headers["location"] == FRONTEND
    assert api.delete(url("/users/nobody/oidc"), headers=admin).status_code == 404
    assert api.delete(url("/users/asha/oidc"), headers=sign_in(api, "viewer")).status_code == 403


def test_the_provider_reporting_an_error_sends_the_person_back_with_denied(api: TestClient) -> None:
    reply = api.get(url("/auth/oidc/callback"), params={"error": "access_denied", "state": "x"}, follow_redirects=False)

    assert error_of(reply) == "denied"


def test_a_callback_that_does_not_belong_to_this_browser_is_refused(api: TestClient, idp: Idp) -> None:
    register()

    wrong_state = through_the_provider(api, idp, state="not-the-state-we-sent")
    api.cookies.clear()
    no_cookie = api.get(url("/auth/oidc/callback"), params={"code": "c", "state": "s"}, follow_redirects=False)
    no_code = api.get(url("/auth/oidc/callback"), follow_redirects=False)

    assert (error_of(wrong_state), error_of(no_cookie), error_of(no_code)) == ("invalid", "invalid", "invalid")


def test_a_sign_in_that_took_too_long_or_a_forged_cookie_is_refused(api: TestClient, idp: Idp) -> None:
    register()
    start = api.get(url("/auth/oidc/login"), follow_redirects=False)
    state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
    old = jwt.encode(
        {"iss": security.ISSUER, "typ": "oidc", "st": state, "nn": "n", "cv": "v", "exp": datetime.now(UTC) - timedelta(minutes=1)},
        security.signing_secret(), algorithm=security.ALGORITHM,
    )
    forged = jwt.encode({"iss": security.ISSUER, "typ": "oidc", "st": state, "nn": "n", "cv": "v", "exp": datetime.now(UTC) + timedelta(minutes=5)}, "a different key" * 3, algorithm="HS256")

    results: list[str] = []
    for cookie in (old, forged):
        api.cookies.clear()
        api.cookies.set("gst_oidc", cookie, path="/api/v1/auth/oidc")
        results.append(error_of(api.get(url("/auth/oidc/callback"), params={"code": "c", "state": state}, follow_redirects=False)))

    assert results == ["expired", "invalid"]


@pytest.mark.parametrize(
    "tamper",
    [
        {"claims": {"nonce": "another-sign-in"}},
        {"claims": {"aud": "some-other-client"}},
        {"claims": {"iss": "https://evil.example.com"}},
        {"claims": {"exp": datetime(2020, 1, 1, tzinfo=UTC)}},
        {"claims": {"sub": ""}},
        {"claims": {"aud": [CLIENT_ID, "another"]}},  # several audiences need azp to be this client
        {"mode": "other_key"},  # signed by a key the provider never published
        {"mode": "hs256"},  # the classic: signed with the client secret as an HMAC key
        {"mode": "none"},
        {"mode": "unknown_kid"},
        {"mode": "token_refused"},
    ],
)
def test_an_id_token_that_does_not_check_out_never_signs_anyone_in(api: TestClient, idp: Idp, tamper: dict[str, object]) -> None:
    register()
    idp.mode = str(tamper.get("mode", "normal"))
    idp.claims = cast("dict[str, object]", tamper.get("claims", {}))

    reply = through_the_provider(api, idp)

    assert error_of(reply) == "failed"
    assert not any(cookie.startswith("gst_refresh=") for cookie in reply.headers.get_list("set-cookie"))
    assert api.post(url("/auth/refresh"), headers=WEB).status_code == 401


def test_a_provider_that_is_down_during_the_sign_in_sends_the_person_back_with_an_error(api: TestClient, idp: Idp) -> None:
    register()
    idp.mode = "down"

    assert error_of(through_the_provider(api, idp)) == "provider_unreachable"


def test_a_code_cannot_be_used_twice_and_pkce_binds_it_to_this_browser(api: TestClient, idp: Idp) -> None:
    register()
    start = api.get(url("/auth/oidc/login"), follow_redirects=False)
    code = idp.authorize(start.headers["location"])
    state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
    stolen_cookie = api.cookies.get("gst_oidc", path="/api/v1/auth/oidc")
    assert stolen_cookie

    first = api.get(url("/auth/oidc/callback"), params={"code": code, "state": state}, follow_redirects=False)
    api.cookies.set("gst_oidc", stolen_cookie, path="/api/v1/auth/oidc")
    replay = api.get(url("/auth/oidc/callback"), params={"code": code, "state": state}, follow_redirects=False)

    assert first.headers["location"] == FRONTEND and error_of(replay) == "failed"


def test_without_a_web_app_a_failure_is_json_with_a_code(workspace: Workspace, idp: Idp, monkeypatch: pytest.MonkeyPatch) -> None:
    configure(monkeypatch, frontend=None)
    api = TestClient(create_app())

    reply = through_the_provider(api, idp, email="stranger@example.com")

    assert reply.status_code == 403 and reply.json()["detail"]["code"] == "not_registered"


def test_when_the_provider_changes_its_keys_they_are_fetched_again_but_not_more_than_once_a_minute(
    api: TestClient, idp: Idp, monkeypatch: pytest.MonkeyPatch,
) -> None:
    register()
    now = [1000.0]
    monkeypatch.setattr(oidc, "_clock", lambda: now[0])
    assert through_the_provider(api, idp).headers["location"] == FRONTEND  # the first key is cached

    idp.signing_key, idp.kid, idp.published = OTHER_KEY, "key-2", [_jwk(OTHER_KEY, "key-2")]
    too_soon = through_the_provider(api, idp)
    now[0] += 120
    later = through_the_provider(api, idp)

    assert error_of(too_soon) == "failed" and later.headers["location"] == FRONTEND


# ---------- who may be created ----------
def test_only_listed_domains_get_a_new_viewer_and_only_with_a_verified_address(workspace: Workspace, idp: Idp, monkeypatch: pytest.MonkeyPatch) -> None:
    configure(monkeypatch, domains="example.com, @Other.org")
    api = TestClient(create_app())

    stranger = through_the_provider(api, idp, sub="s-1", email="bob@evil.com")
    sub_domain = through_the_provider(api, idp, sub="s-2", email="bob@mail.example.com")
    unverified = through_the_provider(api, idp, sub="s-3", email="bob@example.com", verified=False)
    created = through_the_provider(api, idp, sub="s-4", email="newbie@example.com")
    other = through_the_provider(api, idp, sub="s-5", email="Kavi@other.org")

    assert [error_of(stranger), error_of(sub_domain), error_of(unverified)] == ["not_registered"] * 3
    assert created.headers["location"] == FRONTEND and other.headers["location"] == FRONTEND
    token = access_token_after(api)
    me = api.get(url("/auth/me"), headers={"Authorization": f"Bearer {token}"}).json()
    assert (me["username"], me["role"], me["password_login"]) == ("kavi", "viewer", False)
    store = SqliteUserStore()
    newbie = store.get("newbie")
    assert newbie is not None and newbie.role == "viewer" and newbie.email == "newbie@example.com"
    assert len(store.list_users()) == 2


def test_a_created_user_is_the_same_user_next_time_and_a_taken_name_gets_digits(workspace: Workspace, idp: Idp, monkeypatch: pytest.MonkeyPatch) -> None:
    configure(monkeypatch, domains="example.com")
    api = TestClient(create_app())
    SqliteUserStore().create_user("newbie", PASSWORD, "viewer")  # the name is taken

    through_the_provider(api, idp, sub="s-4", email="newbie@example.com")
    through_the_provider(api, idp, sub="s-4", email="newbie@example.com")

    names = sorted(user.username for user in SqliteUserStore().list_users())
    assert names == ["newbie", "newbie2"]
    assert SqliteUserStore().find_by_identity(ISSUER, "s-4") is not None


def test_an_admin_signing_in_only_through_the_provider_does_not_need_a_local_authenticator(api: TestClient, idp: Idp, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(security.REQUIRE_TOTP_VARIABLE, "admin")
    register("boss", "boss@example.com", "admin")
    SqliteUserStore().create_user("clerk", PASSWORD, "admin")  # an admin with a password is still held to the rule
    through_the_provider(api, idp, sub="sub-boss", email="boss@example.com")
    token = access_token_after(api)

    boss = api.get(url("/settings"), headers={"Authorization": f"Bearer {token}"})
    clerk_login = api.post(url("/auth/login"), json={"username": "clerk", "password": PASSWORD}).json()
    clerk = api.get(url("/settings"), headers={"Authorization": f"Bearer {clerk_login['access_token']}"})

    assert boss.status_code == 200 and clerk.status_code == 403


# ---------- user administration ----------
def test_an_admin_makes_a_provider_only_user_with_an_email_and_no_password(api: TestClient) -> None:
    admin = sign_in(api, "admin")

    created = api.post(url("/users"), headers=admin, json={"username": "kavi", "email": "Kavi@Example.com", "role": "operator"})
    no_way_in = api.post(url("/users"), headers=admin, json={"username": "nobody"})
    taken = api.post(url("/users"), headers=admin, json={"username": "kavi2", "email": "kavi@example.com"})
    bad = api.post(url("/users"), headers=admin, json={"username": "kavi3", "email": "not an address"})

    assert created.status_code == 201
    assert (created.json()["email"], created.json()["password_login"]) == ("kavi@example.com", False)
    assert no_way_in.status_code == taken.status_code == bad.status_code == 422
    assert "e-mail" in no_way_in.json()["detail"] and "already taken" in taken.json()["detail"]


def test_an_admin_sets_and_clears_an_email_and_a_password_makes_a_password_login_possible(api: TestClient) -> None:
    admin = sign_in(api, "admin")
    api.post(url("/users"), headers=admin, json={"username": "kavi", "email": "kavi@example.com"})

    cleared = api.patch(url("/users/kavi"), headers=admin, json={"email": ""})
    set_again = api.patch(url("/users/kavi"), headers=admin, json={"email": "Kavi.R@Example.com"})
    with_password = api.patch(url("/users/kavi"), headers=admin, json={"new_password": PASSWORD})
    nothing = api.patch(url("/users/kavi"), headers=admin, json={})

    assert cleared.json()["email"] == "" and set_again.json()["email"] == "kavi.r@example.com"
    assert with_password.json()["password_login"] is True
    assert api.post(url("/auth/login"), json={"username": "kavi", "password": PASSWORD}).status_code == 200
    assert nothing.status_code == 422


def test_an_email_belongs_to_one_user(api: TestClient) -> None:
    admin = sign_in(api, "admin")
    api.post(url("/users"), headers=admin, json={"username": "kavi", "email": "kavi@example.com"})
    api.post(url("/users"), headers=admin, json={"username": "ravi", "email": "ravi@example.com"})

    clash = api.patch(url("/users/ravi"), headers=admin, json={"email": "KAVI@example.com"})

    assert clash.status_code == 422 and "belongs to another user" in clash.json()["detail"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [("  Asha@Example.COM ", "asha@example.com"), ("", ""), ("   ", "")],
)
def test_an_email_is_stored_lower_case_or_not_at_all(text: str, expected: str) -> None:
    assert clean_email(text) == expected


@pytest.mark.parametrize("text", ["asha", "asha@", "@example.com", "asha@example", "a b@example.com", "a@@example.com"])
def test_something_that_is_not_an_email_is_refused(text: str) -> None:
    with pytest.raises(ValueError, match="not an e-mail"):
        clean_email(text)


def test_the_transaction_cookie_is_signed_and_only_for_this_purpose() -> None:
    sealed = oidc.seal_transaction("s", "n", "v")

    assert oidc.open_transaction(sealed) == ("s", "n", "v")
    with pytest.raises(oidc.OidcError):
        oidc.open_transaction(security.create_mfa_token(1))  # a token for something else, signed with the same key
    with pytest.raises(oidc.OidcError):
        oidc.open_transaction(sealed[:-3] + "abc")


def test_the_user_list_shows_who_has_a_password_and_each_ones_email(api: TestClient) -> None:
    admin = sign_in(api, "admin")
    api.post(url("/users"), headers=admin, json={"username": "kavi", "email": "kavi@example.com"})

    users = {user["username"]: user for user in api.get(url("/users"), headers=admin).json()}

    assert users["kavi"]["password_login"] is False and users["kavi"]["email"] == "kavi@example.com"
    assert users["admin-user"]["password_login"] is True
