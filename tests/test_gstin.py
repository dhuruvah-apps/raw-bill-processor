"""Tests for the shared GSTIN helpers."""
from __future__ import annotations

import pytest

from gst_auto.core.gstin import repair_gstin, verify_gstin_checksum

VALID = "27AAPFU0939F1ZV"


def test_valid_gstin_is_left_alone() -> None:
    assert verify_gstin_checksum(VALID)
    assert repair_gstin(VALID) == (VALID, "")


def test_case_and_stray_spaces_are_cleaned_without_a_note() -> None:
    assert repair_gstin("27aapfu0939f1zv ") == (VALID, "")
    assert repair_gstin("27AAPFU 0939-F1ZV") == (VALID, "")


@pytest.mark.parametrize("misread", ["27AAPFUO939F1ZV", "27AAPFU0939FIZV"])  # O for 0, I for 1
def test_look_alike_misreads_are_fixed_with_a_note(misread: str) -> None:
    fixed, note = repair_gstin(misread)

    assert fixed == VALID
    assert note.startswith("[FIXED]")
    assert misread in note
    assert VALID in note


@pytest.mark.parametrize("bad", ["27AAPFU0939F1ZX", "27AAPFU0939F1Z", "", "NOTAGSTIN"])
def test_unfixable_values_are_returned_unchanged(bad: str) -> None:
    assert repair_gstin(bad) == (bad, "")
