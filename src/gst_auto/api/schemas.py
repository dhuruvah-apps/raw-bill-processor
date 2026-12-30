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


# ---------- jobs ----------
class JobOut(BaseModel):
    id: str
    kind: str
    status: Literal["queued", "running", "succeeded", "failed"]
    submitted_by: str
    submitted_at: str
    started_at: str
    finished_at: str
    result: dict[str, object]
    error: str
    messages: list[str]


# ---------- bills ----------
ApprovalStatus = Literal["PENDING", "APPROVED", "REJECTED"]


class LineItemOut(BaseModel):
    item_description: str
    hsn_sac: str
    quantity: float
    unit: str
    rate: float
    taxable_value: float
    tax_rate: float
    cgst: float
    sgst: float
    igst: float
    cess: float


class BillOut(BaseModel):
    record_hash: str
    client_code: str
    client_gstin: str
    period: str
    approval_status: ApprovalStatus
    queued_at: str
    operator: str
    decided_at: str
    rejection_reason: str
    supply_direction: str
    voucher_type: str
    invoice_no: str
    invoice_date: str
    counterparty_gstin: str
    counterparty_name: str
    pos_state_code: str
    hsn_sac: str
    taxable_value: float
    cgst: float
    sgst: float
    igst: float
    cess: float
    grand_total: float
    items: list[LineItemOut]
    source_file: str
    review_notes: list[str]
    needs_confirmation: bool  # a rate or HSN/SAC was guessed: edit the bill with confirm_guess before approving
    original_invoice_no: str
    original_invoice_date: str
    against_b2cl: str


class BillPage(BaseModel):
    total: int
    items: list[BillOut]


class ClientBillCounts(BaseModel):
    client_code: str
    client_gstin: str
    waiting: int
    approved: int
    rejected: int


class BillChangesIn(BaseModel):
    """The details of a bill that may be corrected. A field left out is not changed."""

    model_config = ConfigDict(extra="forbid")

    counterparty_gstin: str | None = None
    counterparty_name: str | None = None
    invoice_no: str | None = None
    invoice_date: str | None = None
    original_invoice_no: str | None = None
    original_invoice_date: str | None = None
    against_b2cl: str | None = None
    hsn_sac: str | None = None
    pos_state_code: str | None = None
    taxable_value: str | None = None
    cgst: str | None = None
    sgst: str | None = None
    igst: str | None = None
    cess: str | None = None
    grand_total: str | None = None


class LineItemIn(BaseModel):
    item_description: str
    hsn_sac: str = ""
    quantity: str = "0"
    unit: str = ""
    rate: str = "0"
    taxable_value: str = "0"
    tax_rate: str = "0"


class BillEditIn(BaseModel):
    changes: BillChangesIn = Field(default_factory=BillChangesIn)
    items: list[LineItemIn] | None = Field(default=None, description="The complete new list of line items, or leave out to keep them.")
    confirm_guess: bool = Field(default=False, description="The operator checked the rates and codes the tool guessed.")


class DecisionIn(BaseModel):
    status: Literal["APPROVED", "REJECTED"]
    reason: str = Field(default="", max_length=500)


# ---------- exceptions ----------
class HeldBillOut(BaseModel):
    client_code: str
    record_hash: str
    reason_codes: list[str]
    reason_text: str
    supply_direction: str
    voucher_type: str
    invoice_no: str
    invoice_date: str
    counterparty_gstin: str
    counterparty_name: str
    seller_gstin: str
    buyer_gstin: str
    seller_name: str
    buyer_name: str
    pos_state_code: str
    hsn_sac: str
    taxable_value: float
    cgst: float
    sgst: float
    igst: float
    cess: float
    grand_total: float
    items: list[LineItemOut]
    source_file: str
    suggested_target: str | None  # the client whose GSTIN is printed on the bill, when it is another client


class FailedFileOut(BaseModel):
    client_code: str
    source_file: str
    error: str
    has_file: bool  # the failed copy is still in the Exceptions folder


class ExceptionCounts(BaseModel):
    held_bills: int
    failed_files: int
    total: int


class MoveTarget(BaseModel):
    client_code: str
    gstin: str


class ReleaseChangesIn(BillChangesIn):
    """What a held bill may have corrected: the same details as a pending bill, and whether it is a sale or a purchase."""

    supply_direction: Literal["SALES", "PURCHASE"] | None = None


class ReleaseIn(BaseModel):
    changes: ReleaseChangesIn = Field(default_factory=ReleaseChangesIn)
    items: list[LineItemIn] | None = None
    confirm_guess: bool = False


class MoveIn(BaseModel):
    target_code: str = Field(max_length=40)


class MoveOut(BaseModel):
    record_hash: str
    target_code: str
    released: bool  # True: in the target client's review queue. False: held there for another reason, listed in `reasons`
    reasons: list[str]


class ReleaseOut(BaseModel):
    record_hash: str


class DiscardIn(BaseModel):
    reason: str = Field(min_length=1, max_length=500)


class DiscardFileIn(DiscardIn):
    source_file: str = Field(max_length=300)
