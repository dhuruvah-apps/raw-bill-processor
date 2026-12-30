"""Typed records for the accounting-software exports."""
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class TallyFile:
    """One client's Tally voucher-import file for a period."""

    client_code: str
    name: str
    path: Path
    vouchers: int
