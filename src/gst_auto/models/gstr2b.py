"""Typed records for the GSTR-2B reconciliation."""
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Recon2bClient:
    """Where one client's purchase books stand against its GSTR-2B for a period."""

    client_code: str
    name: str
    gstin: str
    frequency: str
    status: str  # NO_BOOKS_OR_2B, MISSING_2B_FILE, RECONCILED_100% or REVIEW(n_items)
    books_itc: float  # tax on the purchase bills in the books
    gstr2b_itc: float  # tax the portal's GSTR-2B shows
    eligible_itc: float  # what the reconciliation treats as claimable; a working figure to check, not advice on what to claim
    held_itc: float  # books ITC that is not (yet) treated as claimable
    igst_claimable: float
    cgst_claimable: float
    sgst_claimable: float
    cess_claimable: float
    matched: int
    in_books_not_in_2b: int
    value_tax_mismatches: int
    in_2b_not_in_books: int


@dataclass(frozen=True, slots=True)
class Recon2bReport:
    period: str
    clients: list[Recon2bClient]
    vendor_followups: int  # vendor invoices that are missing from 2B or differ, to chase
