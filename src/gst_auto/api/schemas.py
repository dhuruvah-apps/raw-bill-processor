"""Shapes of requests and responses (what the API documents and checks), one place for all routers."""
from datetime import date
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
    totp_enabled: bool = Field(default=False, description="Two-factor sign-in with an authenticator app is on.")
    email: str = Field(default="", description="What a sign-in through the identity provider (OpenID Connect) is matched on; empty if none.")
    password_login: bool = Field(default=True, description="False: no password was set, so this user can only sign in through the identity provider.")
    mfa_setup_required: bool = Field(
        default=False, description="This role must use two-factor sign-in and it is not set up: only /auth/me, /auth/totp/setup, /auth/totp/enable and /auth/change-password work until it is.",
    )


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


class MfaRequiredOut(BaseModel):
    """The answer to a right password when the user has two-factor sign-in on: no tokens yet."""

    mfa_required: Literal[True] = True
    mfa_token: str = Field(description="Send it with the 6-digit code (or a recovery code) to POST /auth/login/totp. Good for a few minutes.")
    expires_in: int


class LoginTotpIn(BaseModel):
    mfa_token: str = Field(max_length=2000)
    code: str = Field(max_length=40, description="The 6-digit code from the authenticator app, or an unused recovery code.")
    use_cookie: bool = Field(default=False, description="As for POST /auth/login.")


class TotpSetupIn(BaseModel):
    current_password: str = Field(max_length=256)


class TotpSetupOut(BaseModel):
    secret: str = Field(description="For typing into an authenticator app by hand.")
    otpauth_uri: str = Field(description="For a QR code; the app reads the secret from it.")


class TotpEnableIn(BaseModel):
    code: str = Field(max_length=10, description="A 6-digit code from the authenticator app that has the new secret.")


class TotpEnabledOut(BaseModel):
    recovery_codes: list[str] = Field(description="One-time codes for when the phone is lost. They are shown only now: keep them safe.")


class TotpDisableIn(BaseModel):
    current_password: str = Field(max_length=256)
    code: str = Field(max_length=40, description="A 6-digit code or an unused recovery code.")


class PasswordChangeIn(BaseModel):
    current_password: str = Field(max_length=256)
    new_password: str = Field(max_length=256)


class UserCreateIn(BaseModel):
    username: str
    password: str | None = Field(
        default=None, max_length=256, description="Left out for a user who will only sign in through the identity provider; then `email` is needed.",
    )
    role: Role = "viewer"
    email: str = Field(default="", max_length=254, description="The address the identity provider will vouch for; it is how the user is matched.")


class UserUpdateIn(BaseModel):
    role: Role | None = None
    active: bool | None = None
    new_password: str | None = Field(default=None, max_length=256)
    email: str | None = Field(default=None, max_length=254, description="A new address; an empty string clears it.")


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


# ---------- GSTR-1 ----------
UNSUPPORTED_SUPPLIES = (
    "This period has none of the supplies this tool cannot include: exports, SEZ supplies, nil-rated or exempt supplies, "
    "reverse charge, advances received, amendments, receipt, payment or refund vouchers, or delivery challans."
)


class SeriesGapOut(BaseModel):
    doc_num: int  # the document type of Table 13: 1 invoices, 4 debit notes, 5 credit notes
    series: str
    first: str
    last: str
    found: int
    missing: list[str]


class NoteQuestionOut(BaseModel):
    type: Literal["CRN", "DBN"]
    number: str


class BlockerOut(BaseModel):
    code: Literal["held_bills", "gst_errors", "notes_need_answer", "sales_file", "turnover_band_missing", "iff_file_missing"]
    detail: str


class Gstr1ClientOut(BaseModel):
    client_code: str
    name: str
    gstin: str
    frequency: str
    status: Literal["READY", "FROZEN", "CHANGED", "BLOCKED", "NO_SALES", "QUARTERLY"]
    can_freeze: bool  # READY or CHANGED
    blockers: list[BlockerOut]  # why a BLOCKED client cannot be frozen yet
    bills: int
    taxable: float
    igst: float
    cgst: float
    sgst: float
    cess: float
    tax: float
    held: int
    flagged: int
    waiting: int
    nil_return: bool
    version: int
    frozen_at: str
    json_file: str
    review_file: str
    gaps: list[SeriesGapOut]  # missing document numbers: freezing needs the operator to confirm they were cancelled
    earlier_dated: int
    unplaced_notes: list[NoteQuestionOut]
    turnover_band: str
    months: list[str]
    iff_missing: list[str]
    iff_excluded: int
    quantity_check: list[str]


class Gstr1OverviewOut(BaseModel):
    period: str
    fy: str
    counts: dict[str, int]
    clients: list[Gstr1ClientOut]


class FreezeIn(BaseModel):
    client_codes: list[str] = Field(min_length=1)
    confirm_no_unsupported_supplies: Literal[True] = Field(description=UNSUPPORTED_SUPPLIES)
    cancelled_numbers_confirmed_for: list[str] = Field(
        default_factory=list[str],
        description="Clients whose missing document numbers the operator confirmed were cancelled. A client with missing numbers that is not listed is not frozen.",
    )


class NilIn(BaseModel):
    client_codes: list[str] = Field(min_length=1)
    confirm_no_unsupported_supplies: Literal[True] = Field(description=UNSUPPORTED_SUPPLIES)
    confirm_no_sales: Literal[True] = Field(description="The client had no sales at all in the period, so a nil return is right.")


class SkippedClientOut(BaseModel):
    client_code: str
    reason: str


class FreezeOut(BaseModel):
    frozen: list[str]
    skipped: list[SkippedClientOut]
    overview: Gstr1OverviewOut


class NoteAnswerIn(BaseModel):
    type: Literal["CRN", "DBN"]
    number: str = Field(max_length=100)
    against_b2cl: bool = Field(description="The invoice this note corrects was above Rs 1,00,000 and to another state (a B2CL invoice).")


class NoteAnswersIn(BaseModel):
    answers: list[NoteAnswerIn] = Field(min_length=1)


# ---------- compliance ----------
class ClientHygieneOut(BaseModel):
    client_code: str
    name: str
    sales_ok: int
    purchases_ok: int
    flagged: int
    not_approved: int  # approved-only run: bills left out because they are not approved yet
    status: str


class HygieneReportOut(BaseModel):
    period: str
    checked: int
    flagged: int
    not_approved: int
    clients: list[ClientHygieneOut]
    has_errors_list: bool  # the flagged bills can be read at GET /compliance/gst-errors


class FlaggedBillOut(BaseModel):
    client_code: str
    legal_name: str
    supply_direction: str
    voucher_type: str
    invoice_no: str
    invoice_date: str
    counterparty_gstin: str
    counterparty_name: str
    taxable_value: str
    grand_total: str
    errors: list[str]


class ClientUploadOut(BaseModel):
    client_code: str
    name: str
    gstin: str
    frequency: str
    files: int
    clean: int
    exceptions: int
    status: str
    email: str
    needs_reminder: bool  # nothing uploaded for the period


class UploadStatusOut(BaseModel):
    period: str
    clients: list[ClientUploadOut]
    counts: dict[str, int]


class ClientOverviewOut(BaseModel):
    client_code: str
    name: str
    gstin: str
    frequency: str
    upload: str
    waiting: int
    approved: int
    rejected: int
    held: int
    gstr1: str
    gstr3b: str
    open_notices: int
    priority: Literal["URGENT", "ATTENTION", "ON_TRACK", "DONE"]
    action: str  # what to do next, as a code: REPLY_NOTICE, FILE_OVERDUE, CHASE_CLIENT, FIX_EXCEPTIONS, REVIEW_BILLS, FILE_RETURNS, WATCH_NOTICE, NOTHING
    action_count: int  # the number the action refers to (held bills, bills to review, urgent notices)


class PracticeOverviewOut(BaseModel):
    period: str
    fy: str
    counts: dict[str, int]  # clients by priority
    gstr1_filed: int
    gstr3b_filed: int
    clients: list[ClientOverviewOut]


# ---------- filing tracker and notices ----------
class FilingOut(BaseModel):
    client_code: str
    name: str
    gstin: str
    period: str
    return_type: str  # GSTR1, GSTR3B, IFF or PMT06
    due_date: str
    status: str  # PENDING, OVERDUE, FILED_ON_TIME, FILED_LATE, OPTIONAL, PAY_IF_DUE ...
    arn: str
    filed_date: str
    late_fee: float


class NoticeOut(BaseModel):
    ref_id: str
    client_code: str
    name: str
    gstin: str
    form_type: str
    reply_due: str
    days_remaining: int
    status: str  # REPLIED_CLOSED, OVERDUE(3d), URGENT_(2d_left), OPEN(20d_left)
    is_open: bool
    demand: float
    reply_arn: str
    remarks: str


class ClientRefOut(BaseModel):
    client_code: str
    name: str
    gstin: str


class TrackerOut(BaseModel):
    period: str
    fy: str
    filings: list[FilingOut]
    notices: list[NoticeOut]
    clients: list[ClientRefOut]


class ArnIn(BaseModel):
    gstin: str = Field(min_length=15, max_length=15)
    period: str = Field(pattern=r"^(0[1-9]|1[0-2])-20\d{2}$", description="MM-YYYY")
    return_type: Literal["GSTR1", "GSTR3B", "IFF", "PMT06"]
    arn: str = Field(max_length=40, description="The acknowledgement number from the GST portal: letters and digits only.")
    filed_date: date = Field(description="The day it was filed; it cannot be in the future.")


class NoticeIn(BaseModel):
    gstin: str = Field(min_length=15, max_length=15, description="Must belong to a client in the master data.")
    form_type: str = Field(min_length=1, max_length=20, description="For example ASMT-10, DRC-01, DRC-01A; the reply deadline follows it.")
    ref_id: str = Field(min_length=1, max_length=60, description="The reference number on the notice.")
    issue_date: date = Field(description="It cannot be in the future.")
    due_date: date | None = Field(default=None, description="Left out: the standard reply time for the form (Settings).")
    demand: float = Field(default=0, ge=0, allow_inf_nan=False, description="Rupees.")
    section: str = Field(default="", max_length=100)
    remarks: str = Field(default="", max_length=500)
    replace_existing: bool = Field(default=False, description="Needed to overwrite a notice that has the same reference.")


class NoticeReplyIn(BaseModel):
    ref_id: str = Field(min_length=1, max_length=60)
    arn: str = Field(max_length=40)
    replied_date: date = Field(description="It cannot be in the future.")


class NoticeAlertOut(BaseModel):
    tier: Literal["OVERDUE", "CRITICAL_48H", "URGENT_7D"]
    days_left: int
    ref_id: str
    client_code: str
    name: str
    gstin: str
    form_type: str
    section: str
    reply_due: str
    demand: float
    remarks: str


class NoticeAlertsOut(BaseModel):
    recipients: list[str]
    alerts: list[NoticeAlertOut]


class SendAlertsIn(BaseModel):
    confirm: Literal[True] = Field(description="Must be true: the email goes to the practice partners.")


class AlertsSentOut(BaseModel):
    sent: int  # notices the email reported; 0 when there was nothing new to report
    recipients: list[str]


# ---------- notifications ----------
class ReminderTargetOut(BaseModel):
    client_code: str
    name: str
    gstin: str
    email: str
    action: Literal["SEND", "NO_EMAIL", "ALREADY_SENT"]


class ReminderPlanOut(BaseModel):
    period: str
    to_send: int
    no_email: int
    already_sent: int
    targets: list[ReminderTargetOut]


class SendRemindersIn(BaseModel):
    confirm: Literal[True] = Field(description="Must be true: the emails go to the clients.")


class FetchGmailIn(BaseModel):
    include_read: bool = Field(default=False, description="Also look at emails already marked as read. Emails already fetched are never saved twice.")


class VendorReminderTargetOut(BaseModel):
    client_code: str
    client_name: str
    client_gstin: str
    supplier_gstin: str
    supplier_name: str
    supplier_email: str
    invoices: int
    itc_at_risk: float
    action: Literal["SEND", "NO_EMAIL", "ALREADY_SENT"]


class VendorReminderPlanOut(BaseModel):
    period: str
    to_send: int
    no_email: int
    already_sent: int
    targets: list[VendorReminderTargetOut]


class SendVendorRemindersIn(BaseModel):
    confirm: Literal[True] = Field(description="Must be true: the emails go to the clients' vendors.")
    cc_client: bool = Field(default=False, description="Copy each client on the email to its vendor.")


# ---------- GSTR-2B ----------
Recon2bStatus = Literal[
    "EXACT_MATCH", "FUZZY_TOLERANCE_MATCH", "VALUE_OR_TAX_MISMATCH", "INELIGIBLE_IN_2B", "IN_BOOKS_NOT_IN_2B", "IN_2B_NOT_IN_BOOKS",
]


class Recon2bClientOut(BaseModel):
    client_code: str
    name: str
    gstin: str
    frequency: str
    status: str  # NO_BOOKS_OR_2B, MISSING_2B_FILE, RECONCILED_100% or REVIEW(n_items)
    books_itc: float
    gstr2b_itc: float
    eligible_itc: float = Field(description="What the reconciliation treats as claimable: a working figure to check, not advice on what to claim.")
    held_itc: float
    igst_claimable: float
    cgst_claimable: float
    sgst_claimable: float
    cess_claimable: float
    matched: int
    in_books_not_in_2b: int
    value_tax_mismatches: int
    in_2b_not_in_books: int


class Recon2bTotalsOut(BaseModel):
    books_itc: float
    gstr2b_itc: float
    eligible_itc: float
    held_itc: float


class Recon2bReportOut(BaseModel):
    period: str
    reconciled: bool = Field(description="False when the reconciliation has not been run for the period.")
    totals: Recon2bTotalsOut
    vendor_followups: int = Field(description="Vendor invoices that are missing from GSTR-2B or differ, to chase.")
    clients: list[Recon2bClientOut]


class Recon2bRowOut(BaseModel):
    supplier_gstin: str
    supplier_name: str
    invoice_no: str
    invoice_date: str
    status: Recon2bStatus
    ims_action: str = Field(description="What the reconciliation suggests doing in the portal's IMS, as a code; a suggestion for a person to check.")
    taxable_books: float
    taxable_2b: float
    tax_books: float
    tax_2b: float
    tax_difference: float = Field(description="Tax in the books minus tax in GSTR-2B.")
    claimable_itc: float
    igst_claimable: float
    cgst_claimable: float
    sgst_claimable: float
    cess_claimable: float


class Recon2bPage(BaseModel):
    total: int
    items: list[Recon2bRowOut]


class Gstr2bFileOut(BaseModel):
    name: str
    size_bytes: int


# ---------- exports ----------
class TallyFileOut(BaseModel):
    client_code: str
    name: str
    file_name: str
    vouchers: int


class TallyExportOut(BaseModel):
    period: str
    files: list[TallyFileOut]
    held_left_out: int  # held bills and failed files that were not exported; 0 unless leave_out_held was sent
