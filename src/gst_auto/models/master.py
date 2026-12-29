"""Typed records for the master data sets (clients, vendors) and for importing into them."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from gst_auto.core import data_paths

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


@dataclass(frozen=True, slots=True)
class Dataset:
    name: str
    filename: str
    columns: tuple[str, ...]
    key: str
    required: tuple[str, ...]
    aliases: dict[str, str]
    hints: dict[str, str]
    clean: Callable[[dict[str, str]], dict[str, str]]
    defaults: dict[str, str] = field(default_factory=dict[str, str])

    @property
    def path(self) -> Path:
        return data_paths.data_file(self.filename)


@dataclass(frozen=True, slots=True)
class ImportResult:
    dataset: str
    added: int = 0
    updated: int = 0
    unchanged: int = 0
    skipped: tuple[tuple[int, str], ...] = ()  # (row number, why the row was left out)
    backup: Path | None = None

    @property
    def changed(self) -> bool:
        return bool(self.added or self.updated)
