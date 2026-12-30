"""Shapes of requests and responses (what the API documents and checks), one place for all routers."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from gst_auto.models import Role


class Message(BaseModel):
    detail: str


class UserOut(BaseModel):
    username: str
    role: Role
    active: bool
    practice: str


class LoginIn(BaseModel):
    username: str = Field(max_length=100)
    password: str = Field(max_length=256)
    use_cookie: bool = Field(
        default=False,
        description="For a browser: keep the refresh token in an HttpOnly cookie instead of returning it in the body.",
    )


class TokenOut(BaseModel):
    access_token: str
    refresh_token: str | None = Field(default=None, description="Left out when it was set as a cookie.")
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    user: UserOut


class RefreshIn(BaseModel):
    refresh_token: str | None = Field(default=None, max_length=200, description="Left out when the cookie is used.")


class PasswordChangeIn(BaseModel):
    current_password: str = Field(max_length=256)
    new_password: str = Field(max_length=256)


class UserCreateIn(BaseModel):
    username: str
    password: str = Field(max_length=256)
    role: Role = "viewer"


class UserUpdateIn(BaseModel):
    role: Role | None = None
    active: bool | None = None
    new_password: str | None = Field(default=None, max_length=256)


# ---------- system ----------
class HealthOut(BaseModel):
    status: Literal["ok"] = "ok"


class VersionOut(BaseModel):
    version: str


class LogFileOut(BaseModel):
    id: str
    size_bytes: int
    modified: str


class LogTailOut(BaseModel):
    id: str
    lines: list[str]


# ---------- settings ----------
class SettingOut(BaseModel):
    key: str
    group: str
    kind: str
    value: object
    default: object
    is_default: bool
    minimum: float | None = None
    maximum: float | None = None


class SettingsUpdateIn(BaseModel):
    values: dict[str, object] = Field(min_length=1)


class SettingsResetIn(BaseModel):
    keys: list[str] = Field(min_length=1)


SecretName = Literal["GEMINI_API_KEY", "GMAIL_SENDER", "GMAIL_APP_PASSWORD", "PARTNER_ALERT_EMAILS", "PRACTICE_NAME"]
WRITE_ONLY_SECRETS: tuple[SecretName, ...] = ("GEMINI_API_KEY", "GMAIL_APP_PASSWORD")


class SecretsStatusOut(BaseModel):
    """Which of the settings kept in .env are filled in. The secrets themselves are never returned."""

    configured: dict[SecretName, bool]
    practice_name: str
    gmail_sender: str
    partner_alert_emails: str


class SecretsUpdateIn(BaseModel):
    """A value left out is not changed; an empty string clears it."""

    model_config = ConfigDict(extra="forbid")

    GEMINI_API_KEY: str | None = None
    GMAIL_SENDER: str | None = None
    GMAIL_APP_PASSWORD: str | None = None
    PARTNER_ALERT_EMAILS: str | None = None
    PRACTICE_NAME: str | None = None


# ---------- master data ----------
class ClientRecord(BaseModel):
    client_code: str
    legal_name: str
    gstin: str
    filing_frequency: str = ""
    client_email: str = ""
    client_whatsapp: str = ""
    turnover_band: str = ""


class VendorRecord(BaseModel):
    supplier_gstin: str
    supplier_name: str = ""
    supplier_email: str = ""


class SkippedRow(BaseModel):
    row: int
    reason: str


class ImportOut(BaseModel):
    dataset: str
    added: int
    updated: int
    unchanged: int
    skipped: list[SkippedRow]
    backup_made: bool


class DatasetInfo(BaseModel):
    name: str
    key: str
    columns: list[str]
    required: list[str]
    hints: dict[str, str]
