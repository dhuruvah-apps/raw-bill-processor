"""Two-factor sign-in (an authenticator app) in the REST API."""
import re
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import cast

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from pyotp.totp import TOTP

from gst_auto.api import security, server
from gst_auto.api.app import create_app
from gst_auto.api.ratelimit import login_limiter
from gst_auto.api.users import DATABASE_FILE, MAX_FAILED_LOGINS, SqliteUserStore
from gst_auto.core import data_paths
from gst_auto.models import Role
from tests.api_helpers import PASSWORD, sign_in, url
from tests.sample_clients import Workspace

START = 1_800_000_000.0  # a fixed moment on a 30-second boundary


class Clock:
    """The time the server sees, moved by hand so that each sign-in can use the next code."""

    def __init__(self) -> None:
        self.now = START

    def advance(self) -> None:
        self.now += security.TOTP_PERIOD

    def code(self, secret: str, steps: int = 0) -> str:
        return TOTP(secret).at(self.now + security.TOTP_PERIOD * steps)


@pytest.fixture(autouse=True)
def fresh_limiter() -> Iterator[None]:
    login_limiter.reset()
    yield
    login_limiter.reset()


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    moment = Clock()
    monkeypatch.setattr(security, "clock", lambda: moment.now)
    return moment


@pytest.fixture
def api(workspace: Workspace) -> TestClient:
    return TestClient(create_app())


def login(api: TestClient, name: str = "asha") -> dict[str, str]:
    login_limiter.reset()
    reply = api.post(url("/auth/login"), json={"username": name, "password": PASSWORD})
    assert reply.status_code == 200, reply.text
    return cast("dict[str, str]", reply.json())


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def enrol(api: TestClient, clock: Clock, name: str = "asha") -> tuple[str, list[str]]:
    """A user with two-factor on: the secret in their app and their recovery codes. The server clock is left one step on."""
    SqliteUserStore().create_user(name, PASSWORD, "operator")
    headers = bearer(login(api, name)["access_token"])
    secret = api.post(url("/auth/totp/setup"), headers=headers, json={"current_password": PASSWORD}).json()["secret"]
    enabled = api.post(url("/auth/totp/enable"), headers=headers, json={"code": clock.code(secret)})
    assert enabled.status_code == 200, enabled.text
    clock.advance()  # the code just used cannot be used again
    return secret, enabled.json()["recovery_codes"]


def finish(api: TestClient, mfa_token: str, code: str, **extra: object) -> Response:
    return api.post(url("/auth/login/totp"), json={"mfa_token": mfa_token, "code": code, **extra})


# ---------- setting it up ----------
def test_setting_up_gives_a_secret_and_a_qr_address_and_enabling_gives_recovery_codes(api: TestClient, clock: Clock) -> None:
    SqliteUserStore().create_user("asha", PASSWORD, "operator")
    headers = bearer(login(api)["access_token"])

    wrong_password = api.post(url("/auth/totp/setup"), headers=headers, json={"current_password": "not the password"})
    setup = api.post(url("/auth/totp/setup"), headers=headers, json={"current_password": PASSWORD}).json()
    still_off = login(api)
    wrong_code = api.post(url("/auth/totp/enable"), headers=headers, json={"code": "000000"})
    enabled = api.post(url("/auth/totp/enable"), headers=headers, json={"code": clock.code(setup["secret"])})
    again = api.post(url("/auth/totp/setup"), headers=headers, json={"current_password": PASSWORD})

    assert wrong_password.status_code == 403
    assert setup["otpauth_uri"].startswith("otpauth://totp/") and "asha" in setup["otpauth_uri"] and setup["secret"] in setup["otpauth_uri"]
    assert "access_token" in still_off  # a secret that was never confirmed changes nothing about signing in
    assert wrong_code.status_code == 403
    codes = enabled.json()["recovery_codes"]
    assert enabled.status_code == 200 and len(codes) == 10 and len(set(codes)) == 10
    assert all(re.fullmatch(r"[0-9a-f]{5}(-[0-9a-f]{5}){3}", code) for code in codes)
    assert api.get(url("/auth/me"), headers=headers).json()["totp_enabled"] is True
    assert again.status_code == 409


def test_enabling_without_a_setup_is_refused(api: TestClient) -> None:
    SqliteUserStore().create_user("asha", PASSWORD, "operator")
    headers = bearer(login(api)["access_token"])

    assert api.post(url("/auth/totp/enable"), headers=headers, json={"code": "123456"}).status_code == 409


# ---------- signing in with it ----------
def test_a_right_password_alone_gets_no_tokens_and_the_mfa_token_opens_nothing(api: TestClient, clock: Clock) -> None:
    enrol(api, clock)

    first_step = api.post(url("/auth/login"), json={"username": "asha", "password": PASSWORD}).json()

    assert first_step["mfa_required"] is True and first_step["expires_in"] == security.MFA_MINUTES * 60
    assert "access_token" not in first_step and "refresh_token" not in first_step
    assert api.get(url("/auth/me"), headers=bearer(first_step["mfa_token"])).status_code == 401


def test_the_second_step_gives_the_tokens(api: TestClient, clock: Clock) -> None:
    secret, _ = enrol(api, clock)
    mfa = login(api)["mfa_token"]

    done = finish(api, mfa, clock.code(secret))

    body = done.json()
    assert done.status_code == 200 and body["user"]["totp_enabled"] is True
    assert api.get(url("/auth/me"), headers=bearer(body["access_token"])).json()["username"] == "asha"
    assert body["refresh_token"]


def test_a_browser_gets_the_refresh_token_in_a_cookie(api: TestClient, clock: Clock) -> None:
    secret, _ = enrol(api, clock)

    done = finish(api, login(api)["mfa_token"], clock.code(secret), use_cookie=True)

    assert done.status_code == 200 and done.json()["refresh_token"] is None
    assert "gst_refresh" in done.headers["set-cookie"] and "HttpOnly" in done.headers["set-cookie"]


@pytest.mark.parametrize("code", ["000000", "12345", "1234567", "abcdef", "", "  "])
def test_a_wrong_or_malformed_code_is_refused(api: TestClient, clock: Clock, code: str) -> None:
    enrol(api, clock)

    assert finish(api, login(api)["mfa_token"], code).status_code == 401


def test_a_code_works_only_once(api: TestClient, clock: Clock) -> None:
    secret, _ = enrol(api, clock)
    mfa = login(api)["mfa_token"]
    code = clock.code(secret)

    first = finish(api, mfa, code)
    replay = finish(api, mfa, code)

    assert first.status_code == 200 and replay.status_code == 401


def test_the_next_step_is_accepted_for_clocks_that_differ_a_little_but_an_older_one_is_not(api: TestClient, clock: Clock) -> None:
    secret, _ = enrol(api, clock)
    older = clock.code(secret)

    assert finish(api, login(api)["mfa_token"], clock.code(secret, steps=1)).status_code == 200
    assert finish(api, login(api)["mfa_token"], older).status_code == 401  # behind the one just used


def test_an_access_token_or_garbage_is_not_an_mfa_token(api: TestClient, clock: Clock) -> None:
    secret, _ = enrol(api, clock)
    SqliteUserStore().create_user("ravi", PASSWORD, "viewer")
    other = login(api, "ravi")["access_token"]

    assert finish(api, other, clock.code(secret)).status_code == 401
    assert finish(api, "garbage", clock.code(secret)).status_code == 401


def test_wrong_codes_lock_the_account_and_signing_in_again_does_not_clear_the_count(api: TestClient, clock: Clock) -> None:
    secret, _ = enrol(api, clock)
    mfa = login(api)["mfa_token"]
    for _ in range(MAX_FAILED_LOGINS - 1):
        assert finish(api, login(api)["mfa_token"], "000000").status_code == 401  # the right password each time

    last = finish(api, mfa, "000000")
    locked_for_password = api.post(url("/auth/login"), json={"username": "asha", "password": PASSWORD})
    right_code_while_locked = finish(api, mfa, clock.code(secret))

    assert last.status_code == 401
    assert locked_for_password.status_code == 423 and right_code_while_locked.status_code == 423


# ---------- recovery codes ----------
def test_a_recovery_code_signs_in_once_however_it_is_typed(api: TestClient, clock: Clock) -> None:
    _, codes = enrol(api, clock)
    typed = codes[0].replace("-", " ").upper()

    first = finish(api, login(api)["mfa_token"], typed)
    again = finish(api, login(api)["mfa_token"], codes[0])
    other = finish(api, login(api)["mfa_token"], codes[1])

    assert (first.status_code, again.status_code, other.status_code) == (200, 401, 200)


# ---------- turning it off ----------
def test_turning_it_off_needs_the_password_and_a_code_and_ends_the_sessions(api: TestClient, clock: Clock) -> None:
    secret, _ = enrol(api, clock)
    tokens = finish(api, login(api)["mfa_token"], clock.code(secret)).json()
    headers = bearer(tokens["access_token"])
    clock.advance()

    wrong_password = api.post(url("/auth/totp/disable"), headers=headers, json={"current_password": "nope nope nope", "code": clock.code(secret)})
    wrong_code = api.post(url("/auth/totp/disable"), headers=headers, json={"current_password": PASSWORD, "code": "000000"})
    off = api.post(url("/auth/totp/disable"), headers=headers, json={"current_password": PASSWORD, "code": clock.code(secret)})

    assert (wrong_password.status_code, wrong_code.status_code, off.status_code) == (403, 403, 200)
    assert api.post(url("/auth/refresh"), json={"refresh_token": tokens["refresh_token"]}).status_code == 401
    assert "access_token" in login(api)  # a password is enough again
    assert api.post(url("/auth/totp/disable"), headers=bearer(login(api)["access_token"]), json={"current_password": PASSWORD, "code": "000000"}).status_code == 409


# ---------- lost phone ----------
def test_an_admin_can_reset_a_users_two_factor(api: TestClient, clock: Clock) -> None:
    enrol(api, clock)
    admin = sign_in(api, "admin")
    viewer = sign_in(api, "viewer")

    refused = api.delete(url("/users/asha/totp"), headers=viewer)
    reset = api.delete(url("/users/asha/totp"), headers=admin)

    assert refused.status_code == 403
    assert reset.status_code == 200 and reset.json()["totp_enabled"] is False
    assert "access_token" in login(api)
    assert api.delete(url("/users/nobody/totp"), headers=admin).status_code == 404


def test_the_command_line_resets_it_for_a_user_nobody_else_can_help(api: TestClient, clock: Clock, capsys: pytest.CaptureFixture[str]) -> None:
    enrol(api, clock)

    assert server.main(["reset-totp", "Asha"]) == 0
    assert "access_token" in login(api)
    assert server.main(["reset-totp", "nobody"]) == 1
    assert "no user 'nobody'" in capsys.readouterr().err


# ---------- how it is stored ----------
def test_the_secret_is_stored_encrypted_and_a_changed_signing_secret_leaves_recovery_codes_working(
    api: TestClient, clock: Clock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret, codes = enrol(api, clock)
    with sqlite3.connect(data_paths.data_file(DATABASE_FILE)) as db:
        (stored,) = db.execute("SELECT totp_secret FROM users WHERE username = 'asha'").fetchone()
        digests = {row[0] for row in db.execute("SELECT digest FROM recovery_codes")}
    assert stored != "" and secret not in stored
    assert not digests & set(codes)  # only digests of the recovery codes are kept

    monkeypatch.setenv(security.SECRET_VARIABLE, "a different signing secret of 40 characters!!")
    unreadable = finish(api, login(api)["mfa_token"], clock.code(secret))
    recovered = finish(api, login(api)["mfa_token"], codes[0])

    assert unreadable.status_code == 401 and "Ask an admin" in unreadable.json()["detail"]
    assert recovered.status_code == 200


def test_a_user_database_from_before_two_factor_is_upgraded(tmp_path: Path) -> None:
    path = tmp_path / "old.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL, "
            "role TEXT NOT NULL, practice TEXT NOT NULL DEFAULT 'default', active INTEGER NOT NULL DEFAULT 1, "
            "failed_logins INTEGER NOT NULL DEFAULT 0, locked_until TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL)"
        )
        db.execute(
            "INSERT INTO users (username, password_hash, role, created_at) VALUES ('old', ?, 'viewer', 'then')", (security.hash_password(PASSWORD),),
        )

    store = SqliteUserStore(str(path))

    user = store.get("old")
    assert user is not None and user.totp_enabled is False and user.email == "" and user.password_login is True
    assert store.authenticate("old", PASSWORD).username == "old"
    assert store.begin_totp("old")
    assert store.set_email("old", "old@example.com").email == "old@example.com"


# ---------- making it required ----------
def test_admins_must_use_two_factor_unless_the_setting_says_otherwise(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(security.REQUIRE_TOTP_VARIABLE)
    assert security.totp_required_from() == "admin"

    monkeypatch.setenv(security.REQUIRE_TOTP_VARIABLE, " Off ")
    assert security.totp_required_from() is None


def test_a_mistyped_setting_stops_the_server_instead_of_switching_the_rule_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(security.REQUIRE_TOTP_VARIABLE, "admins")

    with pytest.raises(RuntimeError, match="must be off, viewer, operator or admin"):
        create_app()


@pytest.mark.parametrize(
    ("policy", "role", "restricted"),
    [
        ("off", "admin", False),
        ("admin", "admin", True),
        ("admin", "operator", False),
        ("operator", "operator", True),
        ("operator", "admin", True),
        ("operator", "viewer", False),
        ("viewer", "viewer", True),
    ],
)
def test_the_setting_names_the_weakest_role_that_must_use_it(
    api: TestClient, monkeypatch: pytest.MonkeyPatch, policy: str, role: Role, restricted: bool
) -> None:
    monkeypatch.setenv(security.REQUIRE_TOTP_VARIABLE, policy)
    SqliteUserStore().create_user("asha", PASSWORD, role)
    signed_in = api.post(url("/auth/login"), json={"username": "asha", "password": PASSWORD}).json()
    headers = bearer(signed_in["access_token"])

    version = api.get(url("/system/version"), headers=headers)
    me = api.get(url("/auth/me"), headers=headers)

    assert version.status_code == (403 if restricted else 200)
    assert signed_in["user"]["mfa_setup_required"] is restricted and me.json()["mfa_setup_required"] is restricted


def test_a_user_who_must_use_it_can_only_set_it_up_until_they_have(api: TestClient, clock: Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(security.REQUIRE_TOTP_VARIABLE, "admin")
    SqliteUserStore().create_user("boss", PASSWORD, "admin")
    signed_in = api.post(url("/auth/login"), json={"username": "boss", "password": PASSWORD})
    headers = bearer(signed_in.json()["access_token"])  # tokens are issued, or they could not set it up

    blocked = api.get(url("/settings"), headers=headers)
    users = api.get(url("/users"), headers=headers)
    secret = api.post(url("/auth/totp/setup"), headers=headers, json={"current_password": PASSWORD}).json()["secret"]
    api.post(url("/auth/totp/enable"), headers=headers, json={"code": clock.code(secret)})
    allowed = api.get(url("/settings"), headers=headers)

    assert blocked.status_code == users.status_code == 403
    assert blocked.json()["detail"]["code"] == "mfa_setup_required" and "/auth/totp/setup" in blocked.json()["detail"]["message"]
    assert allowed.status_code == 200  # the rule is about the account, so the same token works once it is set up
    assert api.get(url("/auth/me"), headers=headers).json()["mfa_setup_required"] is False


def test_turning_it_off_puts_a_user_who_must_use_it_back_to_setting_it_up(api: TestClient, clock: Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(security.REQUIRE_TOTP_VARIABLE, "operator")
    secret, _ = enrol(api, clock)  # an operator, who must use it
    tokens = finish(api, login(api)["mfa_token"], clock.code(secret)).json()

    assert server.main(["reset-totp", "asha"]) == 0

    again = api.post(url("/auth/login"), json={"username": "asha", "password": PASSWORD}).json()
    assert again["user"]["mfa_setup_required"] is True
    assert api.get(url("/system/version"), headers=bearer(again["access_token"])).status_code == 403
    assert api.get(url("/system/version"), headers=bearer(tokens["access_token"])).status_code == 403  # the old token too
