"""The REST API: sign-in, roles, system, settings and master data."""
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient

from gst_auto.api import security, server
from gst_auto.api.app import API_PREFIX, create_app
from gst_auto.api.ratelimit import login_limiter
from gst_auto.api.users import MAX_FAILED_LOGINS, SqliteUserStore
from gst_auto.core import app_settings, log_config
from gst_auto.models import Role
from gst_auto.pipeline import setup_clients
from tests.sample_clients import Workspace

PASSWORD = "correct horse battery"
GSTIN_A = "33AABCT1234D1Z1"
GSTIN_B = "27AAPFU0939F1ZV"


@pytest.fixture(autouse=True)
def fresh_limiter() -> Iterator[None]:
    login_limiter.reset()
    yield
    login_limiter.reset()


@pytest.fixture
def api(workspace: Workspace) -> TestClient:
    workspace.bind(setup_clients)
    return TestClient(create_app())


@pytest.fixture
def store(api: TestClient, workspace: Workspace) -> SqliteUserStore:
    return SqliteUserStore()


def sign_in(api: TestClient, store: SqliteUserStore, role: Role, name: str | None = None) -> dict[str, str]:
    """Make a user of the role and return the headers of a signed-in request."""
    username = name or f"{role}-user"
    store.create_user(username, PASSWORD, role)
    reply = api.post(f"{API_PREFIX}/auth/login", json={"username": username, "password": PASSWORD})
    assert reply.status_code == 200, reply.text
    return {"Authorization": f"Bearer {reply.json()['access_token']}"}


def url(path: str) -> str:
    return f"{API_PREFIX}{path}"


def client_body(code: str = "C100", gstin: str = GSTIN_A) -> dict[str, str]:
    return {"client_code": code, "legal_name": "Kovai Engineering", "gstin": gstin, "filing_frequency": "Monthly"}


# ---------- system ----------
def test_health_is_public_and_says_nothing_else_and_responses_carry_security_headers(api: TestClient) -> None:
    reply = api.get(url("/system/health"))

    assert reply.status_code == 200 and reply.json() == {"status": "ok"}
    assert reply.headers["x-content-type-options"] == "nosniff"
    assert reply.headers["cache-control"] == "no-store"
    assert api.get("/docs").status_code == 404  # the interactive docs are off unless GST_AUTO_API_DOCS=1


@pytest.mark.parametrize("path", ["/system/version", "/settings", "/master-data", "/master-data/clients", "/auth/me", "/users"])
def test_everything_but_health_and_login_needs_a_token(api: TestClient, path: str) -> None:
    reply = api.get(url(path))

    assert reply.status_code == 401
    assert reply.headers["www-authenticate"] == "Bearer"


# ---------- signing in ----------
def test_login_returns_tokens_and_the_user_and_me_works(api: TestClient, store: SqliteUserStore) -> None:
    store.create_user("Asha", PASSWORD, "operator")

    reply = api.post(url("/auth/login"), json={"username": " asha ", "password": PASSWORD})

    body = reply.json()
    assert reply.status_code == 200 and body["token_type"] == "bearer" and body["expires_in"] == 900
    assert body["user"] == {
        "username": "asha", "role": "operator", "active": True, "practice": "default", "totp_enabled": False, "mfa_setup_required": False,
        "email": "", "password_login": True,
    }
    me = api.get(url("/auth/me"), headers={"Authorization": f"Bearer {body['access_token']}"})
    assert me.json()["username"] == "asha"


def test_a_wrong_password_and_an_unknown_user_get_the_same_answer(api: TestClient, store: SqliteUserStore) -> None:
    store.create_user("asha", PASSWORD, "viewer")

    wrong = api.post(url("/auth/login"), json={"username": "asha", "password": "not the password"})
    unknown = api.post(url("/auth/login"), json={"username": "nobody", "password": "not the password"})

    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()


def test_five_wrong_passwords_lock_the_account_even_for_the_right_one(api: TestClient, store: SqliteUserStore) -> None:
    store.create_user("asha", PASSWORD, "viewer")
    for _ in range(MAX_FAILED_LOGINS):
        assert api.post(url("/auth/login"), json={"username": "asha", "password": "wrong password!"}).status_code == 401
        login_limiter.reset()  # the address limit is tested on its own

    locked = api.post(url("/auth/login"), json={"username": "asha", "password": PASSWORD})

    assert locked.status_code == 423


def test_one_address_cannot_try_endlessly(api: TestClient) -> None:
    codes = [api.post(url("/auth/login"), json={"username": f"user{i}", "password": "x"}).status_code for i in range(12)]

    assert codes[:10] == [401] * 10 and codes[10:] == [429, 429]


def test_a_new_password_must_be_long_enough_and_not_contain_the_username(store: SqliteUserStore) -> None:
    with pytest.raises(ValueError, match="at least 12"):
        store.create_user("asha", "short", "viewer")
    with pytest.raises(ValueError, match="username"):
        store.create_user("asha", "my asha password", "viewer")


# ---------- tokens ----------
def test_a_refresh_token_works_once_and_reusing_it_signs_the_user_out_everywhere(api: TestClient, store: SqliteUserStore) -> None:
    store.create_user("asha", PASSWORD, "operator")
    first = api.post(url("/auth/login"), json={"username": "asha", "password": PASSWORD}).json()

    second = api.post(url("/auth/refresh"), json={"refresh_token": first["refresh_token"]})
    reused = api.post(url("/auth/refresh"), json={"refresh_token": first["refresh_token"]})
    newest = api.post(url("/auth/refresh"), json={"refresh_token": second.json()["refresh_token"]})

    assert second.status_code == 200 and second.json()["refresh_token"] != first["refresh_token"]
    assert reused.status_code == 401
    assert newest.status_code == 401  # the reuse revoked everything the user had


def test_logout_ends_the_refresh_token(api: TestClient, store: SqliteUserStore) -> None:
    store.create_user("asha", PASSWORD, "viewer")
    tokens = api.post(url("/auth/login"), json={"username": "asha", "password": PASSWORD}).json()

    api.post(url("/auth/logout"), json={"refresh_token": tokens["refresh_token"]})

    assert api.post(url("/auth/refresh"), json={"refresh_token": tokens["refresh_token"]}).status_code == 401


def test_forged_expired_and_wrong_kind_tokens_are_refused(api: TestClient, store: SqliteUserStore) -> None:
    user = store.create_user("asha", PASSWORD, "admin")
    now = datetime.now(UTC)
    claims = {"iss": security.ISSUER, "typ": "access", "sub": str(user.id), "iat": now, "exp": now + timedelta(minutes=5)}
    forged = jwt.encode(claims, "x" * 40, algorithm="HS256")
    expired = jwt.encode({**claims, "exp": now - timedelta(minutes=1)}, security.signing_secret(), algorithm="HS256")
    refresh_kind = jwt.encode({**claims, "typ": "refresh"}, security.signing_secret(), algorithm="HS256")
    unsigned = jwt.encode(claims, "", algorithm="none")

    for token in (forged, expired, refresh_kind, unsigned, "not a token"):
        assert api.get(url("/auth/me"), headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_disabling_a_user_or_changing_their_role_takes_effect_on_their_current_token(api: TestClient, store: SqliteUserStore) -> None:
    admin = sign_in(api, store, "admin")
    operator = sign_in(api, store, "operator")
    assert api.post(url("/master-data/clients"), json=client_body(), headers=operator).status_code == 201

    api.patch(url("/users/operator-user"), json={"role": "viewer"}, headers=admin)
    assert api.post(url("/master-data/clients"), json=client_body("C101", GSTIN_B), headers=operator).status_code == 403

    api.patch(url("/users/operator-user"), json={"active": False}, headers=admin)
    assert api.get(url("/auth/me"), headers=operator).status_code == 401


def test_changing_your_own_password_needs_the_current_one_and_signs_you_out(api: TestClient, store: SqliteUserStore) -> None:
    store.create_user("asha", PASSWORD, "viewer")
    tokens = api.post(url("/auth/login"), json={"username": "asha", "password": PASSWORD}).json()
    headers = {"Authorization": f"Bearer {tokens['access_token']}"}

    wrong = api.post(url("/auth/change-password"), json={"current_password": "nope nope nope", "new_password": "another long password"}, headers=headers)
    done = api.post(url("/auth/change-password"), json={"current_password": PASSWORD, "new_password": "another long password"}, headers=headers)

    assert wrong.status_code == 403 and done.status_code == 200
    assert api.post(url("/auth/refresh"), json={"refresh_token": tokens["refresh_token"]}).status_code == 401
    assert api.post(url("/auth/login"), json={"username": "asha", "password": "another long password"}).status_code == 200


# ---------- users ----------
def test_only_an_admin_manages_users_and_the_last_admin_stays(api: TestClient, store: SqliteUserStore) -> None:
    admin = sign_in(api, store, "admin")
    operator = sign_in(api, store, "operator")

    assert api.get(url("/users"), headers=operator).status_code == 403
    created = api.post(url("/users"), json={"username": "new.user", "password": "a good long password", "role": "viewer"}, headers=admin)
    duplicate = api.post(url("/users"), json={"username": "new.user", "password": "a good long password"}, headers=admin)
    demote = api.patch(url("/users/admin-user"), json={"role": "operator"}, headers=admin)
    disable = api.patch(url("/users/admin-user"), json={"active": False}, headers=admin)

    assert created.status_code == 201 and created.json()["role"] == "viewer"
    assert duplicate.status_code == 422 and "already taken" in duplicate.json()["detail"]
    assert demote.status_code == disable.status_code == 422 and "at least one active admin" in demote.json()["detail"]


# ---------- settings ----------
def test_settings_show_value_default_and_whether_it_is_changed_and_a_viewer_can_read_them(api: TestClient, store: SqliteUserStore) -> None:
    viewer = sign_in(api, store, "viewer")

    rows = {row["key"]: row for row in api.get(url("/settings"), headers=viewer).json()}

    assert len(rows) == len(app_settings.SETTINGS)
    assert rows["late_fee_daily"]["value"] == rows["late_fee_daily"]["default"] == 50.0
    assert rows["late_fee_daily"]["is_default"] is True and rows["late_fee_daily"]["group"] == "statutory"


def test_only_an_admin_changes_settings_and_a_bad_value_saves_nothing_and_names_the_setting(api: TestClient, store: SqliteUserStore) -> None:
    admin = sign_in(api, store, "admin")
    operator = sign_in(api, store, "operator")

    assert api.put(url("/settings"), json={"values": {"late_fee_daily": 75}}, headers=operator).status_code == 403
    bad = api.put(url("/settings"), json={"values": {"late_fee_daily": 75, "due_day_gstr3b": 40}}, headers=admin)
    unknown = api.put(url("/settings"), json={"values": {"no_such_setting": 1}}, headers=admin)
    good = api.put(url("/settings"), json={"values": {"late_fee_daily": 75}}, headers=admin)

    assert bad.status_code == 422 and bad.json()["detail"]["setting"] == "due_day_gstr3b"
    assert unknown.status_code == 422 and "no_such_setting" in unknown.json()["detail"]
    assert good.json()[0]["value"] == 75.0 and app_settings.number("late_fee_daily") == 75.0

    reset = api.post(url("/settings/reset"), json={"keys": ["late_fee_daily"]}, headers=admin)
    assert reset.json()[0]["is_default"] is True and app_settings.number("late_fee_daily") == 50.0


def test_secrets_can_be_set_but_never_read_back(
    api: TestClient, store: SqliteUserStore, monkeypatch: pytest.MonkeyPatch, workspace: Workspace
) -> None:
    from gst_auto.api.routers import settings as router
    from gst_auto.core import secrets

    env_file = workspace.root / ".env"
    monkeypatch.setattr(router, "save_settings", lambda values: secrets.save_settings(values, env_file))
    for name in ("GEMINI_API_KEY", "GMAIL_APP_PASSWORD", "GMAIL_SENDER", "PRACTICE_NAME", "PARTNER_ALERT_EMAILS"):
        monkeypatch.setenv(name, "")  # empty means not set here, and the test's own change is undone afterwards
    admin = sign_in(api, store, "admin")

    reply = api.put(url("/settings/secrets"), json={"GEMINI_API_KEY": "AIza-secret-key-value", "PRACTICE_NAME": "Dhuruvah"}, headers=admin)
    extra = api.put(url("/settings/secrets"), json={"PHASE_TOKEN": "x"}, headers=admin)

    assert reply.status_code == 200
    assert reply.json()["configured"]["GEMINI_API_KEY"] is True and reply.json()["practice_name"] == "Dhuruvah"
    assert "AIza-secret-key-value" not in reply.text and "AIza-secret-key-value" not in api.get(url("/settings/secrets"), headers=admin).text
    assert "GEMINI_API_KEY=AIza-secret-key-value" in env_file.read_text(encoding="utf-8")
    assert extra.status_code == 422  # only the known names are accepted


# ---------- master data ----------
def test_creating_a_client_makes_its_folders_and_the_record_can_be_read_changed_and_deleted(
    api: TestClient, store: SqliteUserStore, workspace: Workspace
) -> None:
    operator = sign_in(api, store, "operator")

    created = api.post(url("/master-data/clients"), json=client_body(), headers=operator)
    again = api.post(url("/master-data/clients"), json=client_body("C101"), headers=operator)
    read = api.get(url(f"/master-data/clients/{GSTIN_A.lower()}"), headers=operator)
    changed = api.put(url(f"/master-data/clients/{GSTIN_A}"), json={**client_body(), "client_email": "a@example.com"}, headers=operator)
    renamed_key = api.put(url(f"/master-data/clients/{GSTIN_A}"), json=client_body(gstin=GSTIN_B), headers=operator)
    listed = api.get(url("/master-data/clients"), headers=operator).json()

    assert created.status_code == 201 and created.json()["gstin"] == GSTIN_A
    assert (workspace.clients / f"C100_{GSTIN_A}").is_dir()
    assert again.status_code == 409
    assert read.json()["client_code"] == "C100"
    assert changed.json()["client_email"] == "a@example.com"
    assert renamed_key.status_code == 422 and "cannot be changed" in renamed_key.json()["detail"]
    assert [row["client_email"] for row in listed] == ["a@example.com"]

    assert api.delete(url(f"/master-data/clients/{GSTIN_A}"), headers=operator).status_code == 204
    assert api.get(url(f"/master-data/clients/{GSTIN_A}"), headers=operator).status_code == 404
    assert api.delete(url(f"/master-data/clients/{GSTIN_A}"), headers=operator).status_code == 404


def test_a_viewer_reads_master_data_but_cannot_change_it(api: TestClient, store: SqliteUserStore) -> None:
    viewer = sign_in(api, store, "viewer")

    assert api.get(url("/master-data/clients"), headers=viewer).status_code == 200
    assert api.post(url("/master-data/clients"), json=client_body(), headers=viewer).status_code == 403
    assert api.delete(url(f"/master-data/clients/{GSTIN_A}"), headers=viewer).status_code == 403


def test_an_invalid_client_is_refused_with_the_reason(api: TestClient, store: SqliteUserStore) -> None:
    operator = sign_in(api, store, "operator")

    reply = api.post(url("/master-data/clients"), json=client_body(gstin="NOT-A-GSTIN"), headers=operator)
    missing = api.post(url("/master-data/clients"), json={"client_code": "C1"}, headers=operator)

    assert reply.status_code == 422 and "GSTIN" in reply.json()["detail"]
    assert missing.status_code == 422  # a field the request has to carry


def test_vendors_have_the_same_operations(api: TestClient, store: SqliteUserStore) -> None:
    operator = sign_in(api, store, "operator")

    created = api.post(url("/master-data/vendors"), json={"supplier_gstin": GSTIN_B, "supplier_name": "Steel Co"}, headers=operator)
    listed = api.get(url("/master-data/vendors"), headers=operator).json()

    assert created.status_code == 201 and listed == [{"supplier_gstin": GSTIN_B, "supplier_name": "Steel Co", "supplier_email": ""}]
    assert api.delete(url(f"/master-data/vendors/{GSTIN_B}"), headers=operator).status_code == 204


def test_importing_a_file_reports_what_was_added_and_why_rows_were_skipped(
    api: TestClient, store: SqliteUserStore, workspace: Workspace
) -> None:
    operator = sign_in(api, store, "operator")
    content = f"client_code,legal_name,gstin\nC1,One Ltd,{GSTIN_A}\nC2,Bad Ltd,NOPE\n".encode()

    reply = api.post(url("/master-data/clients/import"), files={"file": ("clients.csv", content, "text/csv")}, headers=operator)

    body = reply.json()
    assert reply.status_code == 200 and (body["added"], body["updated"]) == (1, 0)
    assert body["skipped"] == [{"row": 3, "reason": body["skipped"][0]["reason"]}] and "GSTIN" in body["skipped"][0]["reason"]
    assert (workspace.clients / f"C1_{GSTIN_A}").is_dir()


def test_uploads_of_the_wrong_type_or_too_big_are_refused(
    api: TestClient, store: SqliteUserStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gst_auto.api.routers import master_data as router

    operator = sign_in(api, store, "operator")
    wrong = api.post(url("/master-data/clients/import"), files={"file": ("virus.exe", b"x", "application/octet-stream")}, headers=operator)
    monkeypatch.setattr(router, "MAX_UPLOAD_BYTES", 10)
    big = api.post(url("/master-data/clients/import"), files={"file": ("big.csv", b"x" * 100, "text/csv")}, headers=operator)

    assert wrong.status_code == 422 and big.status_code == 413


def test_the_template_downloads_as_csv_with_the_columns(api: TestClient, store: SqliteUserStore) -> None:
    viewer = sign_in(api, store, "viewer")

    reply = api.get(url("/master-data/clients/template?format=csv"), headers=viewer)

    assert reply.status_code == 200 and reply.headers["content-type"].startswith("text/csv")
    assert reply.text.lstrip("\ufeff").startswith("client_code,legal_name,gstin")
    assert 'filename="clients_template.csv"' in reply.headers["content-disposition"]
    assert api.get(url("/master-data/clients/template?format=exe"), headers=viewer).status_code == 422


# ---------- logs ----------
def test_logs_are_for_admins_and_a_name_cannot_point_outside_the_folder(
    api: TestClient, store: SqliteUserStore, workspace: Workspace, tmp_path: Path
) -> None:
    folder = log_config.log_root() / "api"
    folder.mkdir(parents=True)
    (folder / "api_2026-12-30.log").write_text("one\ntwo\nthree\n", encoding="utf-8")
    (tmp_path / "secret.log").write_text("not a log of ours", encoding="utf-8")
    admin = sign_in(api, store, "admin")
    operator = sign_in(api, store, "operator")

    listed = api.get(url("/system/logs"), headers=admin).json()
    tail = api.get(url("/system/logs/api/api_2026-12-30.log?lines=2"), headers=admin).json()
    escape = api.get(url("/system/logs/../../secret.log"), headers=admin)

    assert [item["id"] for item in listed] == ["api/api_2026-12-30.log"]
    assert tail["lines"] == ["two", "three"]
    assert escape.status_code == 404
    assert api.get(url("/system/logs"), headers=operator).status_code == 403


def test_the_openapi_description_lists_the_groups(api: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GST_AUTO_API_DOCS", "1")
    documented = TestClient(create_app())

    paths = json.loads(documented.get("/openapi.json").text)["paths"]

    assert {path.split("/")[3] for path in paths} >= {"system", "auth", "users", "settings", "master-data"}


def test_the_command_line_writes_the_openapi_description_without_a_server(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    target = tmp_path / "openapi.json"

    assert server.main(["openapi", "--out", str(target)]) == 0
    assert server.main(["openapi"]) == 0

    written = json.loads(target.read_text(encoding="utf-8"))
    assert "/api/v1/auth/login" in written["paths"] and written["info"]["title"] == "Raw Bill Processor API"
    assert json.loads(capsys.readouterr().out.split("Wrote", 1)[1].split("\n", 1)[1]) == written  # the same text on the screen
