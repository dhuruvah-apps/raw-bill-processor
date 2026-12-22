"""Master data (clients, vendors): import from CSV/Excel files and generate fill-in templates.

Imports merge into the existing master file instead of replacing it: new records are added, matching
records are updated with the non-blank values from the file, and everything else is kept. The previous
file is backed up to data/backups before it changes.
"""
from __future__ import annotations

import csv
import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

import pandas as pd

from gst_auto.core import data_paths
from gst_auto.pipeline.setup_clients import GSTIN_REGEX, sanitize_code

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
FREQUENCIES = {"monthly": "Monthly", "quarterly": "Quarterly"}
EXCEL_SUFFIXES = {".xlsx", ".xlsm", ".xls"}
CSV_SUFFIXES = {".csv", ".txt"}


@dataclass(frozen=True)
class Dataset:
    name: str
    filename: str
    columns: tuple[str, ...]
    key: str
    required: tuple[str, ...]
    aliases: dict[str, str]
    hints: dict[str, str]
    clean: Callable[[dict[str, str]], dict[str, str]]
    defaults: dict[str, str] = field(default_factory=dict)

    @property
    def path(self) -> Path:
        return data_paths.data_file(self.filename)


def _normalise_header(header: object) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(header).strip().lower()).strip("_")


def _digits(value: str) -> str:
    # Excel stores long numbers as floats, so "919840099999.0" must not become "9198400999990".
    return re.sub(r"\D", "", re.sub(r"\.0+$", "", value.strip()))


def _clean_email(value: str) -> str:
    email = value.strip()
    if email and not EMAIL_REGEX.match(email):
        raise ValueError(f"invalid email '{email}'")
    return email


def _clean_gstin(value: str) -> str:
    gstin = value.strip().upper()
    if not GSTIN_REGEX.match(gstin):
        raise ValueError(f"invalid GSTIN '{gstin}'")
    return gstin


def _clean_client(row: dict[str, str]) -> dict[str, str]:
    code = sanitize_code(row.get("client_code", ""))
    name = row.get("legal_name", "").strip()
    if not code:
        raise ValueError("client_code is missing")
    if not name:
        raise ValueError("legal_name is missing")

    frequency = row.get("filing_frequency", "").strip()
    if frequency and frequency.lower() not in FREQUENCIES:
        raise ValueError(f"filing_frequency must be Monthly or Quarterly, not '{frequency}'")
    return {
        "client_code": code,
        "legal_name": name,
        "gstin": _clean_gstin(row.get("gstin", "")),
        "filing_frequency": FREQUENCIES.get(frequency.lower(), ""),
        "client_email": _clean_email(row.get("client_email", "")),
        "client_whatsapp": _digits(row.get("client_whatsapp", "")),
    }


def _clean_vendor(row: dict[str, str]) -> dict[str, str]:
    return {
        "supplier_gstin": _clean_gstin(row.get("supplier_gstin", "")),
        "supplier_name": row.get("supplier_name", "").strip(),
        "supplier_email": _clean_email(row.get("supplier_email", "")),
    }


CLIENTS = Dataset(
    name="clients",
    filename="client_master.csv",
    columns=("client_code", "legal_name", "gstin", "filing_frequency", "client_email", "client_whatsapp"),
    key="gstin",
    required=("client_code", "legal_name", "gstin"),
    aliases={
        "code": "client_code", "client_id": "client_code", "customer_code": "client_code",
        "name": "legal_name", "client_name": "legal_name", "company_name": "legal_name",
        "gst": "gstin", "gst_no": "gstin", "gst_number": "gstin", "gstin_no": "gstin",
        "gstin_number": "gstin",
        "frequency": "filing_frequency", "filing_freq": "filing_frequency",
        "return_frequency": "filing_frequency",
        "email": "client_email", "email_id": "client_email", "e_mail": "client_email",
        "whatsapp": "client_whatsapp", "whatsapp_no": "client_whatsapp",
        "whatsapp_number": "client_whatsapp", "mobile": "client_whatsapp",
        "mobile_no": "client_whatsapp", "phone": "client_whatsapp",
    },
    hints={
        "client_code": "Short unique code, letters/digits only. Example: C001",
        "legal_name": "Legal name of the business. Example: Kovai Engineering Pvt Ltd",
        "gstin": "15-character GSTIN. Example: 33AABCT1234D1Z1",
        "filing_frequency": "Monthly or Quarterly (blank = Monthly)",
        "client_email": "Optional. Used for reminders.",
        "client_whatsapp": "Optional. Digits with country code. Example: 919840099999",
    },
    clean=_clean_client,
    defaults={"filing_frequency": "Monthly"},
)

VENDORS = Dataset(
    name="vendors",
    filename="vendor_master.csv",
    columns=("supplier_gstin", "supplier_name", "supplier_email"),
    key="supplier_gstin",
    required=("supplier_gstin",),
    aliases={
        "gstin": "supplier_gstin", "gst": "supplier_gstin", "gst_no": "supplier_gstin",
        "gst_number": "supplier_gstin", "vendor_gstin": "supplier_gstin",
        "name": "supplier_name", "vendor_name": "supplier_name", "party_name": "supplier_name",
        "email": "supplier_email", "vendor_email": "supplier_email", "e_mail": "supplier_email",
    },
    hints={
        "supplier_gstin": "15-character GSTIN of the supplier. Example: 33AABCT1234D1Z1",
        "supplier_name": "Name of the supplier",
        "supplier_email": "Optional. Used for vendor reminders.",
    },
    clean=_clean_vendor,
)

DATASETS = {dataset.name: dataset for dataset in (CLIENTS, VENDORS)}


@dataclass
class ImportResult:
    dataset: str
    added: int = 0
    updated: int = 0
    unchanged: int = 0
    skipped: list[tuple[int, str]] = field(default_factory=list)
    backup: Path | None = None

    @property
    def changed(self) -> bool:
        return bool(self.added or self.updated)


def _read_csv_rows(path: Path) -> list[dict[str, str]]:
    # Excel on Windows saves "CSV" as cp1252, not UTF-8.
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            with open(path, newline="", encoding=encoding) as handle:
                return [dict(row) for row in csv.DictReader(handle)]
        except UnicodeDecodeError:
            continue
    raise ValueError(f"{path.name} is not a readable text file.")


def _read_rows(path: Path) -> list[dict[str, str]]:
    suffix = path.suffix.lower()
    if suffix in CSV_SUFFIXES:
        return _read_csv_rows(path)
    if suffix in EXCEL_SUFFIXES:
        frame = pd.read_excel(path, dtype=str, keep_default_na=False)
        return [{str(k): str(v) for k, v in row.items()} for row in frame.to_dict("records")]
    raise ValueError(f"Unsupported file type '{path.suffix}'. Use .xlsx, .xls or .csv.")


def read_import_file(dataset: Dataset, path: Path) -> list[dict[str, str]]:
    """Read a CSV/Excel file into rows keyed by the dataset's column names (unknown columns dropped)."""
    raw_rows = _read_rows(path)
    if not raw_rows:
        return []
    headers = {raw: _normalise_header(raw) for raw in raw_rows[0]}
    mapping = {
        raw: dataset.aliases.get(normal, normal)
        for raw, normal in headers.items()
        if dataset.aliases.get(normal, normal) in dataset.columns
    }
    missing = [column for column in dataset.required if column not in mapping.values()]
    if missing:
        raise ValueError(f"Missing required column(s): {', '.join(missing)}")

    rows: list[dict[str, str]] = []
    for raw_row in raw_rows:
        row = {mapping[raw]: str(value or "").strip() for raw, value in raw_row.items() if raw in mapping}
        if any(row.values()):
            rows.append(row)
    return rows


def _load_existing(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    if not path.exists():
        return [], []
    with open(path, newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        return list(reader.fieldnames or []), [
            {k: (v or "") for k, v in row.items() if k is not None} for row in reader
        ]


def _backup(path: Path) -> Path:
    backup_dir = path.parent / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    target = backup_dir / f"{path.stem}_{datetime.now():%Y%m%d_%H%M%S}{path.suffix}"
    shutil.copy2(path, target)
    return target


def import_master(dataset: Dataset, source: Path) -> ImportResult:
    """Merge the records in `source` into the dataset's master file and report what happened."""
    imported = read_import_file(dataset, source)
    target = dataset.path
    existing_fields, existing = _load_existing(target)
    by_key = {row.get(dataset.key, "").strip().upper(): row for row in existing if row.get(dataset.key)}
    code_owner = {
        row.get("client_code", "").upper(): key for key, row in by_key.items() if row.get("client_code")
    }

    result = ImportResult(dataset=dataset.name)
    seen_rows: dict[str, int] = {}
    for row_number, row in enumerate(imported, start=2):
        try:
            cleaned = dataset.clean(row)
        except ValueError as exc:
            result.skipped.append((row_number, str(exc)))
            continue

        key = cleaned[dataset.key]
        if key in seen_rows:
            result.skipped.append((row_number, f"duplicate of row {seen_rows[key]} ({key})"))
            continue
        seen_rows[key] = row_number

        code = cleaned.get("client_code", "")
        if code and code_owner.get(code, key) != key:
            result.skipped.append((row_number, f"client_code {code} is already used by {code_owner[code]}"))
            continue

        record = by_key.get(key)
        if record is None:
            record = {**dataset.defaults, **{k: v for k, v in cleaned.items() if v}}
            by_key[key] = record
            existing.append(record)
            result.added += 1
        else:
            updates = {k: v for k, v in cleaned.items() if v and record.get(k, "") != v}
            if updates:
                record.update(updates)
                result.updated += 1
            else:
                result.unchanged += 1
        if code:
            code_owner[code] = key

    if result.changed:
        result.backup = _save_all(dataset, existing_fields, existing)
    return result


def _save_all(dataset: Dataset, existing_fields: list[str], rows: list[dict[str, str]]) -> Path | None:
    """Back up the current master file (if any), then rewrite it with `rows`. Returns the backup path."""
    target = dataset.path
    backup = _backup(target) if target.exists() else None
    fieldnames = list(dataset.columns) + [f for f in existing_fields if f not in dataset.columns]
    with open(target, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore", restval="")
        writer.writeheader()
        writer.writerows(rows)
    return backup


def list_records(dataset: Dataset) -> list[dict[str, str]]:
    """All records in the master file, restricted to the dataset's columns."""
    _, rows = _load_existing(dataset.path)
    return [{column: row.get(column, "") for column in dataset.columns} for row in rows]


def save_record(dataset: Dataset, record: dict[str, str], original_key: str | None = None) -> dict[str, str]:
    """Add a record (original_key is None) or replace the record whose key is `original_key`.

    The record is validated like an imported row. The key (GSTIN) and, for clients, the client code name
    folders and reports, so they cannot be changed on an existing record: delete it and add a new one.
    Returns the cleaned record that was stored.
    """
    cleaned = dataset.clean(record)
    key = cleaned[dataset.key]
    fields, rows = _load_existing(dataset.path)
    by_key = {row.get(dataset.key, "").strip().upper(): row for row in rows if row.get(dataset.key)}
    current = by_key.get(original_key) if original_key is not None else None
    if original_key is not None and current is None:
        raise ValueError(f"{original_key} no longer exists")

    code = cleaned.get("client_code", "")
    for other_key, other in by_key.items():
        if code and other.get("client_code", "").upper() == code and other_key != (original_key or key):
            raise ValueError(f"client_code {code} is already used by {other_key}")

    if current is None:
        if key in by_key:
            raise ValueError(f"{key} already exists")
        stored = {**dataset.defaults, **{k: v for k, v in cleaned.items() if v}}
        rows.append(stored)
    else:
        if key != original_key:
            raise ValueError(f"{dataset.key} cannot be changed. Delete the record and add a new one.")
        if code and current.get("client_code", "").upper() != code:
            raise ValueError("client_code cannot be changed. Delete the record and add a new one.")
        stored = {**dataset.defaults, **{k: v for k, v in cleaned.items() if v}}
        current.update({column: stored.get(column, "") for column in dataset.columns})
        stored = current

    _save_all(dataset, fields, rows)
    return {column: stored.get(column, "") for column in dataset.columns}


def delete_record(dataset: Dataset, key: str) -> None:
    """Remove one record from the master file (a backup is kept). Client folders and bills are untouched."""
    fields, rows = _load_existing(dataset.path)
    remaining = [row for row in rows if row.get(dataset.key, "").strip().upper() != key.strip().upper()]
    if len(remaining) == len(rows):
        raise ValueError(f"{key} no longer exists")
    _save_all(dataset, fields, remaining)


def write_template(dataset: Dataset, destination: Path) -> Path:
    """Write an empty master-data file (.xlsx or .csv) with the right columns, ready to fill in."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    suffix = destination.suffix.lower()
    if suffix in CSV_SUFFIXES:
        destination.write_text(",".join(dataset.columns) + "\n", encoding="utf-8-sig")
    elif suffix in EXCEL_SUFFIXES - {".xls"}:
        _write_excel_template(dataset, destination)
    else:
        raise ValueError(f"Unsupported template type '{destination.suffix}'. Use .xlsx or .csv.")
    return destination


def _write_excel_template(dataset: Dataset, destination: Path) -> None:
    from openpyxl import Workbook
    from openpyxl.comments import Comment
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    workbook = Workbook()
    sheet = workbook.active
    if sheet is None:
        raise RuntimeError("Could not create the template worksheet.")
    sheet.title = dataset.name.capitalize()
    sheet.append(list(dataset.columns))
    for index, column in enumerate(dataset.columns, start=1):
        cell = sheet.cell(row=1, column=index)
        cell.font = Font(bold=True)
        cell.comment = Comment(dataset.hints.get(column, ""), "Raw Bill Processor")
        letter = get_column_letter(index)
        sheet.column_dimensions[letter].width = max(18, len(column) + 4)
        sheet.column_dimensions[letter].number_format = "@"  # keep GSTIN/phone numbers as text
    workbook.save(destination)
