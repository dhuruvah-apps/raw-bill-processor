"""Return periods (``MM-YYYY``) and the financial year they belong to."""
from __future__ import annotations

import re

PERIOD_PATTERN = re.compile(r"^(0[1-9]|1[0-2])-(20\d{2})$")


def is_period(value: str) -> bool:
    """True for a return period written as MM-YYYY, such as ``11-2026``."""
    return PERIOD_PATTERN.match(value) is not None


def is_quarterly(frequency: str) -> bool:
    """True for a quarterly filer (the QRMP scheme). The master data says "Quarterly"; older entries say "QRMP"."""
    return frequency.strip().upper() in {"QRMP", "QUARTERLY"}


def fy_periods(fy: str) -> list[str]:
    """The twelve return periods (April to March) of a financial year such as ``2026-27``."""
    start = int(fy[:4])
    return [f"{month:02d}-{start}" for month in range(4, 13)] + [f"{month:02d}-{start + 1}" for month in (1, 2, 3)]


def financial_year(period: str) -> str:
    """The financial year (April to March) of a period: ``11-2026`` and ``03-2027`` are both ``2026-27``."""
    month, year = (int(part) for part in period.split("-", 1))
    if month >= 4:
        return f"{year}-{str(year + 1)[-2:]}"
    return f"{year - 1}-{str(year)[-2:]}"
