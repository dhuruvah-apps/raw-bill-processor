"""A client's turnover band (the previous financial year's turnover of the whole PAN), kept in master data.

The band decides how many digits the HSN/SAC codes in GSTR-1 Table 12 need at least. It is also what the
late-fee caps will depend on. It is entered by the operator: this app does not know a client's turnover.
"""
from __future__ import annotations

import re

from gst_auto.core import app_settings

UP_TO_1_5 = "Up to 1.5 crore"
FROM_1_5_TO_5 = "1.5 to 5 crore"
ABOVE_5 = "Above 5 crore"
BANDS = (UP_TO_1_5, FROM_1_5_TO_5, ABOVE_5)

_FORMS = {  # what people type, with spaces, punctuation and "crore" removed
    "upto15": UP_TO_1_5, "15to5": FROM_1_5_TO_5, "155": FROM_1_5_TO_5, "above5": ABOVE_5, "over5": ABOVE_5,
}


def clean_band(value: str) -> str:
    """The band as stored, from what was typed or imported ("up to 1.5 cr", "above 5 crore"). Blank stays blank.
    Raises ValueError for anything else."""
    text = value.strip()
    if not text:
        return ""
    form = re.sub(r"[^a-z0-9]", "", re.sub(r"crores?|cr|rs|inr", "", text.lower().replace(".", "")))
    for known, band in _FORMS.items():
        if form == known:
            return band
    if text in BANDS:
        return text
    raise ValueError(f"turnover_band must be one of: {', '.join(BANDS)} (or blank), not '{text}'")


def stored_band(value: str) -> str:
    """The band in a master file, or blank when the file holds something that is not a band (treated as not set)."""
    try:
        return clean_band(value)
    except ValueError:
        return ""


def min_hsn_digits(band: str) -> int | None:
    """The fewest digits an HSN/SAC code in Table 12 may have for this band, or None when no band is set."""
    band = band.strip()
    if band not in BANDS:
        return None
    return app_settings.integer("hsn_digits_above_5cr" if band == ABOVE_5 else "hsn_digits_up_to_5cr")


def b2c_hsn_optional(band: str) -> bool:
    """Whether sales to unregistered buyers may go into GSTR-1 without an HSN/SAC code (up to Rs 5 crore)."""
    return band.strip() in (UP_TO_1_5, FROM_1_5_TO_5)


LATE_FEE_CAP_KEYS = {UP_TO_1_5: "late_fee_cap_up_to_1_5", FROM_1_5_TO_5: "late_fee_cap_1_5_to_5", ABOVE_5: "late_fee_cap_above_5"}


def late_fee_cap(band: str, *, is_nil: bool) -> float:
    """The most a late fee can come to: a flat cap for a nil return, else by turnover band. While no band is set, the
    cap that applied before the band was stored is used."""
    if is_nil:
        return app_settings.number("late_fee_cap_nil")
    return app_settings.number(LATE_FEE_CAP_KEYS.get(band.strip(), "late_fee_cap_unset"))
