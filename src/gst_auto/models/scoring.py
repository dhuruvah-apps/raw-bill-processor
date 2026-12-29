"""Typed records for scoring the bill extraction against correct answers (see ``devtools/score_extraction``)."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class ExpectedBill:
    """What a bill should read as. Fields left blank in the answer sheet are not scored."""

    file: str
    invoice_no: str
    values: dict[str, str] = field(default_factory=dict[str, str])


@dataclass(frozen=True, slots=True)
class FieldResult:
    name: str
    expected: str
    got: str
    correct: bool


@dataclass(frozen=True, slots=True)
class BillScore:
    file: str
    invoice_no: str  # the expected one
    found: bool  # the extraction produced a bill to compare with
    error: str = ""  # why the file could not be read, when it could not
    fields: list[FieldResult] = field(default_factory=list[FieldResult])

    @property
    def all_correct(self) -> bool:
        """True when the bill needs no correction from the operator."""
        return self.found and all(result.correct for result in self.fields)


@dataclass(frozen=True, slots=True)
class ScoreReport:
    files: int
    bills: list[BillScore]
    unexpected: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])  # (file, invoice no) read but not in the answers
