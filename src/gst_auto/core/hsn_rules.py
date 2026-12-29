"""Rules for the HSN/SAC codes of GSTR-1 Table 12: the fewest digits for the client's turnover band, and the codes
that must always have eight digits.

The eight-digit codes are listed in ``data/hsn_eight_digit_prefixes.csv`` (one prefix per row, in the first column).
The file starts empty: the CA adds the prefixes, so no code change is needed.
"""
from __future__ import annotations

import csv
import re
from typing import TYPE_CHECKING

from gst_auto.core import data_paths

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

EIGHT_DIGIT_CSV = data_paths.data_file("hsn_eight_digit_prefixes.csv")
EIGHT_DIGIT_HEADER = "prefix,note"


def load_eight_digit_prefixes(path: Path = EIGHT_DIGIT_CSV) -> tuple[str, ...]:
    """The prefixes in the file, digits only, without repeats. A missing file or an empty one means none."""
    if not path.exists():
        return ()
    prefixes: dict[str, None] = {}
    with open(path, newline="", encoding="utf-8-sig") as handle:
        for row in csv.reader(handle):
            digits = re.sub(r"\D", "", row[0]) if row and not row[0].lstrip().startswith("#") else ""
            if digits:
                prefixes[digits] = None
    return tuple(prefixes)


def hsn_problem(hsn: str, min_digits: int | None, eight_digit_prefixes: Sequence[str] = ()) -> str:
    """Why a sales HSN/SAC code cannot go into Table 12, or "" when it can. `hsn` is digits only."""
    for prefix in eight_digit_prefixes:
        if hsn.startswith(prefix) and len(hsn) < 8:
            return f"the HSN code {hsn} must have 8 digits (it starts with {prefix}, which is on the 8-digit list)"
    if min_digits is not None and len(hsn) < min_digits:
        return f"the HSN/SAC code {hsn} has {len(hsn)} digits, but this client's turnover needs at least {min_digits}"
    return ""
