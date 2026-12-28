"""Return periods (``MM-YYYY``) and the financial year they belong to."""
from __future__ import annotations

import re

PERIOD_PATTERN = re.compile(r"^(0[1-9]|1[0-2])-(20\d{2})$")


def is_period(value: str) -> bool:
    """True for a return period written as MM-YYYY, such as ``11-2026``."""
    return PERIOD_PATTERN.match(value) is not None


def financial_year(period: str) -> str:
    """The financial year (April to March) of a period: ``11-2026`` and ``03-2027`` are both ``2026-27``."""
    month, year = (int(part) for part in period.split("-", 1))
    if month >= 4:
        return f"{year}-{str(year + 1)[-2:]}"
    return f"{year - 1}-{str(year)[-2:]}"
