"""The description of one setting an operator can change (see ``core/app_settings``)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class Setting:
    """One value that can be changed in Settings: where it is shown, what kind of value it is, its default (today's
    value) and its limits."""

    key: str
    group: str  # reading, checks, timing, statutory or hints: the tab it is shown on
    kind: str  # int, float, text, numbers (a list of numbers), codes (a list of codes), pairs (name=number) or hints
    default: Any
    minimum: float | None = None
    maximum: float | None = None
