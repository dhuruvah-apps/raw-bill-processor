"""Rules for the HSN/SAC codes of GSTR-1 Table 12: the fewest digits for the client's turnover band, the codes that
must always have eight digits, the codes the GST portal knows, and whether sales to unregistered buyers may go
without a code.

- The eight-digit codes are listed in ``data/hsn_eight_digit_prefixes.csv`` (one prefix per row, in the first column).
  The file starts empty: the CA adds the prefixes, so no code change is needed.
- The portal's own lists are ``data/hsn_master.json`` (``HSN_CD``) and ``data/sac_master.json`` (``SAC_CD``), as
  downloaded from the GST portal. Without both files, codes are not checked against them.
"""
from __future__ import annotations

import csv
import json
import re
from typing import TYPE_CHECKING, cast

from gst_auto.core import data_paths, turnover
from gst_auto.models import HsnRules

if TYPE_CHECKING:
    from pathlib import Path

EIGHT_DIGIT_CSV = data_paths.data_file("hsn_eight_digit_prefixes.csv")
HSN_MASTER_JSON = data_paths.data_file("hsn_master.json")
SAC_MASTER_JSON = data_paths.data_file("sac_master.json")
EIGHT_DIGIT_HEADER = "prefix,note"
NO_HSN_RULES = HsnRules()  # no band, no lists: only the usual 4, 6 or 8 digits
_directories: dict[tuple[str, int, int, str, int, int], frozenset[str]] = {}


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


def _codes(path: Path, field: str) -> list[str]:
    entries = cast("list[object]", json.loads(path.read_text(encoding="utf-8-sig")))
    return [re.sub(r"\D", "", str(cast("dict[str, object]", entry).get(field, ""))) for entry in entries if isinstance(entry, dict)]


def load_known_codes(hsn_path: Path = HSN_MASTER_JSON, sac_path: Path = SAC_MASTER_JSON) -> frozenset[str] | None:
    """Every HSN and SAC code on the portal's lists, or None when either file is missing or cannot be read (the
    codes are then not checked). A parsed list is kept until the file changes."""
    if not (hsn_path.exists() and sac_path.exists()):
        return None
    hsn_stat, sac_stat = hsn_path.stat(), sac_path.stat()
    key = (str(hsn_path), hsn_stat.st_mtime_ns, hsn_stat.st_size, str(sac_path), sac_stat.st_mtime_ns, sac_stat.st_size)
    if key not in _directories:
        try:
            codes = frozenset(code for code in (*_codes(hsn_path, "HSN_CD"), *_codes(sac_path, "SAC_CD")) if code)
        except (OSError, ValueError):
            return None
        _directories.clear()
        _directories[key] = codes
    return _directories[key]


def rules_for_band(
    band: str, eight_digit_csv: Path = EIGHT_DIGIT_CSV, hsn_json: Path = HSN_MASTER_JSON, sac_json: Path = SAC_MASTER_JSON,
) -> HsnRules:
    """The HSN rules of a client with this turnover band (blank: not set)."""
    return HsnRules(
        min_digits=turnover.min_hsn_digits(band),
        eight_digit_prefixes=load_eight_digit_prefixes(eight_digit_csv),
        known_codes=load_known_codes(hsn_json, sac_json),
        b2c_optional=turnover.b2c_hsn_optional(band),
    )


def hsn_problem(hsn: str, rules: HsnRules) -> str:
    """Why a sales HSN/SAC code cannot go into Table 12, or "" when it can. `hsn` is digits only."""
    for prefix in rules.eight_digit_prefixes:
        if hsn.startswith(prefix) and len(hsn) < 8:
            return f"the HSN code {hsn} must have 8 digits (it starts with {prefix}, which is on the 8-digit list)"
    if rules.min_digits is not None and len(hsn) < rules.min_digits:
        return f"the HSN/SAC code {hsn} has {len(hsn)} digits, but this client's turnover needs at least {rules.min_digits}"
    if rules.known_codes is not None and hsn not in rules.known_codes:
        return f"the code {hsn} is not on the GST portal's HSN/SAC list"
    return ""


def may_have_no_hsn(rules: HsnRules, *, registered_buyer: bool) -> bool:
    """Whether a sale can be reported without an HSN/SAC code: to an unregistered buyer, for a client up to Rs 5 crore."""
    return rules.b2c_optional and not registered_buyer
