"""Typed records for the compliance checks: the GST error check, client uploads, and the filing tracker."""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path


@dataclass(frozen=True)
class ClientHygiene:
    code: str
    name: str
    sales_ok: int
    purchases_ok: int
    flagged: int
    not_approved: int  # bills left out because the operator has not approved them yet (approved-only runs)
    status: str


@dataclass(frozen=True)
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


@dataclass(frozen=True)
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


@dataclass(frozen=True)
class UploadStatusReport:
    period: str
    clients: list[ClientUpload]
    reminders_file: Path | None  # the follow-up list for clients with no uploads, when there is one


@dataclass(frozen=True)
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


@dataclass(frozen=True)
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


@dataclass(frozen=True)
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


@dataclass(frozen=True)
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


@dataclass(frozen=True)
class ClientChoice:
    code: str
    name: str
    gstin: str


@dataclass(frozen=True)
class TrackerSnapshot:
    period: str
    fy: str
    filings: list[FilingRow]
    notices: list[NoticeRow]
    clients: list[ClientChoice]
    registers_folder: Path  # where the filing and notices registers are kept
