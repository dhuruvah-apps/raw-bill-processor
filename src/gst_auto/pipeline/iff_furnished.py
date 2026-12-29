"""Invoices and notes a quarterly (QRMP) client furnished through the IFF in the first two months of a quarter.

The IFF (invoice furnishing facility) lets a quarterly filer report B2B invoices and credit or debit notes to
registered buyers in months 1 and 2. They must not be reported a second time in the quarter's GSTR-1. This app does
not prepare an IFF: the operator imports the JSON file that was filed on the portal, and the quarterly return then
leaves those documents out of Tables 4 to 9 (they stay in Tables 12 and 13, which cover the whole quarter).

An imported file is copied into the client's ``10_IFF_Furnished`` folder for its month, so it travels with the
client's other records.
"""
from __future__ import annotations

import json
import re
import shutil
from typing import TYPE_CHECKING, cast

from gst_auto.models import IffFile

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

IFF_DIR = "10_IFF_Furnished"


def _key(number: object) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(number).upper())


def _objects(value: object) -> list[dict[str, object]]:
    """The JSON objects in a list (anything else in it, or a missing list, gives nothing)."""
    if not isinstance(value, list):
        return []
    return [cast("dict[str, object]", item) for item in cast("list[object]", value) if isinstance(item, dict)]


def _gstin(party: dict[str, object]) -> str:
    return str(party.get("ctin", "")).strip().upper()


def read_iff(path: Path) -> IffFile:
    """What an IFF file holds. Raises ValueError when it is not JSON or has no invoices or notes in it."""
    try:
        loaded: object = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path.name} is not a readable JSON file: {exc}") from exc
    if not isinstance(loaded, dict):
        raise ValueError(f"{path.name} is not an IFF file: it has no b2b or cdnr tables.")
    data = cast("dict[str, object]", loaded)

    documents: set[tuple[str, str]] = set()
    invoices = notes = 0
    for party in _objects(data.get("b2b")):
        for invoice in _objects(party.get("inv")):
            documents.add((_gstin(party), _key(invoice.get("inum", ""))))
            invoices += 1
    for party in _objects(data.get("cdnr")):
        for note in _objects(party.get("nt")):
            documents.add((_gstin(party), _key(note.get("nt_num", ""))))
            notes += 1
    if not documents:
        raise ValueError(f"{path.name} holds no invoices or notes (no b2b or cdnr entries). Is it the IFF file?")

    fp = re.sub(r"\D", "", str(data.get("fp", "")))
    period = f"{fp[:2]}-{fp[2:]}" if len(fp) == 6 else ""
    return IffFile(str(data.get("gstin", "")).strip().upper(), period, frozenset(documents), invoices, notes)


def import_iff(source: Path, client_gstin: str, month_dirs: Sequence[tuple[str, Path]]) -> tuple[str, IffFile]:
    """Copy an IFF file into the folder of the month it was filed for. Returns that month and what the file holds.

    `month_dirs` are the months of the quarter (period, folder). Only the first two can have an IFF. The file must
    say which month it is for and whose it is, and both must fit; otherwise ValueError says what is wrong.
    """
    iff = read_iff(source)
    iff_months = [period for period, _ in month_dirs[:2]]
    if not iff.period:
        raise ValueError(f"{source.name} does not say which month it was filed for (no fp).")
    if iff.period not in iff_months:
        raise ValueError(
            f"{source.name} is for {iff.period}, but this quarter's IFF months are {' and '.join(iff_months)}."
        )
    if iff.gstin and iff.gstin != client_gstin.upper():
        raise ValueError(f"{source.name} is for GSTIN {iff.gstin}, not this client's {client_gstin}.")

    folder = dict(month_dirs)[iff.period] / IFF_DIR
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, folder / f"IFF_{iff.period.replace('-', '')}.json")
    return iff.period, iff


def iff_files(month_dirs: Sequence[tuple[str, Path]]) -> list[Path]:
    """The imported IFF files of the months, in order."""
    return [path for _, folder in month_dirs for path in sorted((folder / IFF_DIR).glob("IFF_*.json"))]


def imported_months(month_dirs: Sequence[tuple[str, Path]]) -> list[str]:
    """The months that have a readable imported IFF file."""
    months: list[str] = []
    for period, folder in month_dirs:
        for path in sorted((folder / IFF_DIR).glob("IFF_*.json")):
            try:
                read_iff(path)
            except ValueError:
                continue
            months.append(period)
            break
    return months


def furnished_documents(month_dirs: Sequence[tuple[str, Path]]) -> frozenset[tuple[str, str]]:
    """Every ``(buyer's GSTIN, document number)`` in the imported files. A file that has become unreadable counts for
    nothing here; the months it covers show as missing when the filing tracker says an IFF was filed."""
    found: set[tuple[str, str]] = set()
    for path in iff_files(month_dirs):
        try:
            found |= read_iff(path).documents
        except ValueError:
            continue
    return frozenset(found)
