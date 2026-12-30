"""Typed records for the reminder emails and for bills fetched from Gmail."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class ReminderTarget:
    code: str
    name: str
    gstin: str
    email: str
    action: str  # SEND, NO_EMAIL or ALREADY_SENT


@dataclass(frozen=True, slots=True)
class ReminderResult:
    sent: int
    skipped: int
    failed: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])  # (client, why the email could not be sent)


@dataclass(frozen=True, slots=True)
class VendorReminderTarget:
    """One vendor who would be emailed about the invoices a client booked that GSTR-2B does not show or shows differently."""

    client_code: str
    client_name: str
    client_gstin: str
    supplier_gstin: str
    supplier_name: str
    supplier_email: str
    invoices: int
    itc_at_risk: float
    action: str  # SEND, NO_EMAIL or ALREADY_SENT


@dataclass(frozen=True, slots=True)
class UnmatchedEmail:
    sender: str
    subject: str
    attachments: int


@dataclass(frozen=True, slots=True)
class FetchResult:
    saved_files: int
    clients: list[str]  # codes of the clients whose uploads folder received files
    approvals: int  # GSTR-3B approval replies recorded
    unmatched: list[UnmatchedEmail] = field(default_factory=list[UnmatchedEmail])  # bills from senders that match no client
