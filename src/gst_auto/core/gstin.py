"""GSTIN helpers shared by the bill review path and the GST return pipeline: check character and repair."""
from __future__ import annotations

import itertools
import re

MOD36_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
GSTIN_REGEX = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1}$")
VALID_STATE_CODES = {
    "01", "02", "03", "04", "05", "06", "07", "08", "09", "10",
    "11", "12", "13", "14", "15", "16", "17", "18", "19", "20",
    "21", "22", "23", "24", "25", "26", "27", "28", "29", "30",
    "31", "32", "33", "34", "35", "36", "37", "38", "97", "99",
}
VALID_GST_RATES = [0.0, 0.1, 0.25, 1.0, 1.5, 3.0, 5.0, 6.0, 7.5, 12.0, 18.0, 28.0, 40.0]

# Characters that OCR and handwriting commonly confuse with each other.
LOOK_ALIKES = {
    "0": "O", "O": "0", "1": "I", "I": "1", "8": "B", "B": "8",
    "5": "S", "S": "5", "2": "Z", "Z": "2", "6": "G", "G": "6",
}
MAX_SWAPS = 2


def verify_gstin_checksum(gstin: str) -> bool:
    """True when `gstin` has the right shape and its last (check) character matches the first 14."""
    gstin = gstin.strip().upper()
    if len(gstin) != 15 or not GSTIN_REGEX.match(gstin):
        return False
    total = 0
    for idx in range(14):
        value = MOD36_CHARS.index(gstin[idx])
        factor = 2 if idx % 2 != 0 else 1
        quotient, remainder = divmod(value * factor, 36)
        total += quotient + remainder
    return MOD36_CHARS[(36 - (total % 36)) % 36] == gstin[14]


def repair_gstin(gstin: str) -> tuple[str, str]:
    """Try to fix a misread GSTIN by swapping look-alike characters (O/0, I/1, B/8, S/5, Z/2, G/6).

    Returns ``(gstin, note)``. The GSTIN is changed only when exactly one swap (or, failing that, one pair of
    swaps) produces a GSTIN with a valid shape and check character; several equally good fixes mean it is
    left alone rather than guessed. `note` describes a change and is empty otherwise.
    """
    cleaned = re.sub(r"[\s.\-]", "", gstin.upper())
    if len(cleaned) != 15 or verify_gstin_checksum(cleaned):
        return cleaned, ""

    positions = [index for index, char in enumerate(cleaned) if char in LOOK_ALIKES]
    for swaps in range(1, MAX_SWAPS + 1):
        fixes: set[str] = set()
        for chosen in itertools.combinations(positions, swaps):
            candidate = list(cleaned)
            for index in chosen:
                candidate[index] = LOOK_ALIKES[candidate[index]]
            text = "".join(candidate)
            if verify_gstin_checksum(text) and text[:2] in VALID_STATE_CODES:
                fixes.add(text)
        if len(fixes) == 1:
            fixed = fixes.pop()
            return fixed, (
                f"[FIXED] GSTIN {cleaned} failed the check-character test and was corrected to {fixed} "
                "(look-alike characters). Please verify it against the bill."
            )
        if fixes:
            break
    return cleaned, ""
