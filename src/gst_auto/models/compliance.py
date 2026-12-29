"""Typed records for the compliance checks: the GST error check, client uploads, and the filing tracker."""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

    from gst_auto.models.gstr1 import SeriesRange


@dataclass(frozen=True, slots=True)
class ClientHygiene:
    code: str
    name: str
    sales_ok: int
    purchases_ok: int
    flagged: int
    not_approved: int  # bills left out because the operator has not approved them yet (approved-only runs)
    status: str


@dataclass(frozen=True, slots=True)
class HygieneReport:
    period: str
    clients: list[ClientHygiene]
    exceptions_report: Path | None  # the consolidated list of flagged bills, when there are any

    @property
    def flagged(self) -> int:
        return sum(client.flagged for client in self.clients)

    @property
    def not_approved(self) -> int:
        return sum(client.not_approved for client in self.clients)

    @property
    def checked(self) -> int:
        return sum(client.sales_ok + client.purchases_ok + client.flagged for client in self.clients)


@dataclass(frozen=True, slots=True)
class ClientUpload:
    code: str
    name: str
    gstin: str
    frequency: str
    files: int  # files received: waiting, archived or failed
    clean: int  # bills read without problems
    exceptions: int  # held bills and failed files
    status: str
    email: str


@dataclass(frozen=True, slots=True)
class UploadStatusReport:
    period: str
    clients: list[ClientUpload]
    reminders_file: Path | None  # the follow-up list for clients with no uploads, when there is one


@dataclass(frozen=True, slots=True)
class NoticeAlert:
    """An open notice that has reached an SLA threshold and has not been emailed about at that level yet."""

    tier: str  # OVERDUE, CRITICAL_48H or URGENT_7D
    days_left: int
    ref_id: str
    client_code: str
    legal_name: str
    gstin: str
    form_type: str
    section: str
    reply_due: str
    demand: float
    remarks: str


@dataclass(frozen=True, slots=True)
class FilingRow:
    """One return of one client for the period, as the filing register records it."""

    client_code: str
    legal_name: str
    gstin: str
    period: str
    return_type: str  # GSTR1 or GSTR3B
    due_date: str
    status: str  # PENDING, OVERDUE, FILED_ON_TIME, FILED_LATE, ...
    arn: str
    filed_date: str
    late_fee: float


@dataclass(frozen=True, slots=True)
class NoticeRow:
    ref_id: str
    client_code: str
    legal_name: str
    gstin: str
    form_type: str
    reply_due: str
    days_remaining: int
    status: str  # REPLIED_CLOSED, OVERDUE(3d), URGENT_(2d_left), OPEN(20d_left)
    demand: float
    reply_arn: str
    remarks: str

    @property
    def is_open(self) -> bool:
        return self.status != "REPLIED_CLOSED"


@dataclass(frozen=True, slots=True)
class NewNotice:
    """A notice as entered by the operator, before it is added to the register."""

    gstin: str
    form_type: str
    ref_id: str
    issue_date: str
    due_date: str  # empty: use the standard deadline for the form
    demand: float
    section: str
    remarks: str


@dataclass(frozen=True, slots=True)
class ClientChoice:
    code: str
    name: str
    gstin: str


@dataclass(frozen=True, slots=True)
class TrackerSnapshot:
    period: str
    fy: str
    filings: list[FilingRow]
    notices: list[NoticeRow]
    clients: list[ClientChoice]
    registers_folder: Path  # where the filing and notices registers are kept


@dataclass(frozen=True, slots=True)
class ReviewCounts:
    """Where a client's bills for a period stand in the operator's review."""

    waiting: int  # read from the bills, not yet approved or rejected
    approved: int
    rejected: int


@dataclass(frozen=True, slots=True)
class ClientOverview:
    """One client's row in the practice overview: where the period stands and what to do next."""

    code: str
    name: str
    gstin: str
    frequency: str
    upload: str  # PENDING_UPLOAD, IN_QUEUE, NEEDS_REVIEW, READY or FOLDER_MISSING
    review: ReviewCounts
    held: int  # held bills and unreadable files waiting in Exceptions
    gstr1: str  # filing status from the register, or "" when no GSTR-1 falls due in the period
    gstr3b: str  # the same for GSTR-3B
    open_notices: int
    priority: str  # URGENT, ATTENTION, ON_TRACK or DONE
    action: str  # what to do next, as a code the screen words in plain language
    action_count: int  # the number the wording needs: held bills, bills to review, urgent notices
    folder: Path  # the client's folder for the period


@dataclass(frozen=True, slots=True)
class PracticeOverview:
    period: str
    fy: str
    clients: list[ClientOverview]

    def count(self, priority: str) -> int:
        return sum(client.priority == priority for client in self.clients)

    @property
    def gstr1_filed(self) -> int:
        return sum(client.gstr1.startswith("FILED") for client in self.clients)

    @property
    def gstr3b_filed(self) -> int:
        return sum(client.gstr3b.startswith("FILED") for client in self.clients)


@dataclass(frozen=True, slots=True)
class Gstr1Client:
    """One client's GSTR-1 for a period: whether it can be prepared, and what the frozen snapshot holds."""

    code: str
    name: str
    gstin: str
    frequency: str
    status: str  # READY, FROZEN, CHANGED, BLOCKED, NO_SALES or QUARTERLY
    problem: str  # when the sales file cannot be read: the reason, as found
    bills: int  # sales bills in the file
    taxable: float
    igst: float
    cgst: float
    sgst: float
    cess: float
    held: int  # held bills and failed files in Exceptions
    flagged: int  # approved bills with GST errors
    waiting: int  # bills not approved or rejected yet (sales and purchases)
    nil_return: bool
    version: int  # the frozen version, 0 while nothing is frozen
    frozen_at: str
    folder: Path  # the client's snapshot folder
    json_file: str  # the frozen JSON file name, or ""
    review_file: str  # the Excel copy for review, or ""
    gaps: tuple[SeriesRange, ...] = ()  # document series with numbers missing from the data (Table 13)
    earlier_dated: int = 0  # documents dated before the period; they are reported in this period
    unplaced_notes: tuple[tuple[str, str], ...] = ()  # ``(type, number)`` of notes that need an answer (Table 9B)
    turnover_band: str = ""  # from master data; sets the fewest HSN digits. Blank: not set
    band_missing: bool = False  # the client has sales but no turnover band, so they cannot be frozen yet
    months: tuple[str, ...] = ()  # the periods this return covers: three for a quarterly filer in a quarter-end month
    iff_missing: tuple[str, ...] = ()  # months whose IFF is recorded as filed but whose IFF file is not imported
    iff_excluded: int = 0  # invoices and notes left out of Tables 4 to 9 because they were furnished through the IFF
    quantity_check: tuple[str, ...] = ()  # B2B invoices above Rs 50,000 whose quantity or unit was filled in: to look at first

    @property
    def tax(self) -> float:
        return round(self.igst + self.cgst + self.sgst + self.cess, 2)


@dataclass(frozen=True, slots=True)
class Gstr1Overview:
    period: str
    fy: str
    clients: list[Gstr1Client]

    def count(self, status: str) -> int:
        return sum(client.status == status for client in self.clients)
