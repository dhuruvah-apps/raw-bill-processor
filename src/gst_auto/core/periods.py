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


QUARTER_END_MONTHS = (3, 6, 9, 12)


def is_quarter_end(period: str) -> bool:
    """True for the last month of a quarter (March, June, September, December): where a quarterly return is filed."""
    return int(period.split("-", 1)[0]) in QUARTER_END_MONTHS


def quarter_months(period: str) -> list[str]:
    """The three periods of the quarter that ends with `period`, earliest first: ``12-2026`` gives
    ``["10-2026", "11-2026", "12-2026"]``. Raises ValueError when `period` is not a quarter-end month."""
    month, year = (int(part) for part in period.split("-", 1))
    if month not in QUARTER_END_MONTHS:
        raise ValueError(f"{period} is not the last month of a quarter.")
    return [f"{m:02d}-{year}" for m in range(month - 2, month + 1)]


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
