"""Bills held back in 03_Exceptions: list them, correct and release them, move them to the right client, or
discard them.

A bill lands here when it fails a hard check at intake (see ``intake.validate_row``). Nothing can be pushed
through: a bill is released to the review queue only when, after the operator's corrections, it passes the
same checks as a freshly processed bill. A bill that does not belong to the client is moved to the client it
does belong to, and one that is not a real invoice (or is a duplicate or was dropped in by mistake) is
discarded with a reason. Every action is logged in ``exception_actions.csv`` beside the held bills, and
discarding never deletes the archived original.
"""
from __future__ import annotations

import csv
import shutil
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pandas as pd

from gst_auto.core import exceptions_util
from gst_auto.models import Bill, HeldBill, MoveResult
from gst_auto.pipeline import bill_edit, bill_review, intake
from gst_auto.pipeline.bill_checks import GUESS_TAG, NOTE_SEPARATOR, review_notes

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

EXCEPTIONS_DIR = "03_Exceptions"
PROCESSED_DIR = "02_Processed"
ACTION_LOG = "exception_actions.csv"
ACTION_COLUMNS = [
    "acted_at", "operator", "action", "client_code", "record_hash", "new_hash", "invoice_no", "party",
    "total", "original_reason", "note",
]
DISCARDED_FILES_DIR = "discarded"
NAN_LIKE = {"nan", "nat", "none", "null"}

REASON_TEXT = {
    "AMBIGUOUS_SUPPLY_DIRECTION": "Could not tell whether this is a sale or a purchase",
    "MISSING_INVOICE_NO": "The invoice number is missing",
    "INVALID_DATE": "The invoice date is missing or unreadable",
    "ZERO_OR_NEGATIVE_TAXABLE": "The taxable value is zero or negative",
    "INVALID_GSTIN_FORMAT": "The party GSTIN is not in a valid format",
    "MATH_MISMATCH": "The total does not equal the taxable value plus taxes",
    "WRONG_CLIENT": "The bill is for a different business than this client",
}


def _clean(value: object) -> str:
    text = "" if value is None else str(value).strip()
    return "" if text.lower() in NAN_LIKE else text


def explain_reasons(reasons: str) -> str:
    """Plain-language version of the ``; ``-separated reason codes, keeping any figures in brackets."""
    parts: list[str] = []
    for token in (part.strip() for part in reasons.split(";") if part.strip()):
        code, _, detail = token.partition("(")
        text = REASON_TEXT.get(code, code)
        parts.append(f"{text} ({detail}" if detail else text)
    return "; ".join(parts)


# ---------- listing ----------
def list_exceptions(period: str) -> list[HeldBill]:
    """Every held bill for the period, with where it is held and why, in plain language."""
    held: list[HeldBill] = []
    for code, _, period_dir in bill_review.client_periods(period):
        path = period_dir / EXCEPTIONS_DIR / exceptions_util.INTAKE_EXCEPTIONS
        if not path.exists():
            continue
        for _, record in pd.read_csv(path, dtype=str, keep_default_na=False).iterrows():
            row = {str(key): _clean(value) for key, value in record.items()}
            reason = row.get("exception_reason", "")
            held.append(HeldBill(
                bill=Bill.from_row(row), exception_reason=reason, reason_text=explain_reasons(reason),
                client_code=code, period_dir=period_dir,
            ))
    return held


def list_failed_files(period: str) -> list[dict[str, str]]:
    """Files that could not be read at all, with the error and whether the failed copy is still there."""
    rows: list[dict[str, str]] = []
    for code, _, period_dir in bill_review.client_periods(period):
        exceptions_dir = period_dir / EXCEPTIONS_DIR
        path = exceptions_dir / exceptions_util.INTAKE_FAILURES
        if not path.exists():
            continue
        for _, record in pd.read_csv(path, dtype=str, keep_default_na=False).iterrows():
            row = {str(key): _clean(value) for key, value in record.items()}
            row.update(
                client_code=code,
                period_dir=str(period_dir),
                has_file="yes" if (exceptions_dir / f"FAILED_{row.get('source_file', '')}").exists() else "",
            )
            rows.append(row)
    return rows


def _row_count(path: Path) -> int:
    if not path.exists():
        return 0
    try:
        return len(pd.read_csv(path, dtype=str, keep_default_na=False))
    except pd.errors.EmptyDataError:
        return 0


def count_open_for(period_dir: Path) -> int:
    """Held bills and failed files waiting in one client's Exceptions folder."""
    folder = period_dir / EXCEPTIONS_DIR
    return _row_count(folder / exceptions_util.INTAKE_EXCEPTIONS) + _row_count(folder / exceptions_util.INTAKE_FAILURES)


def count_open(period: str) -> int:
    """How many held bills and failed files are waiting for the operator."""
    return len(list_exceptions(period)) + len(list_failed_files(period))


def _locate(period: str, client_code: str, record_hash: str) -> HeldBill:
    for held in list_exceptions(period):
        if held.client_code == client_code and held.record_hash == record_hash:
            return held
    raise ValueError("The held bill could not be found. It may already have been handled.")


def _log_action(
    period_dir: Path, operator: str, action: str, *, client_code: str, record_hash: str = "", new_hash: str = "",
    invoice_no: str = "", party: str = "", total: str = "", original_reason: str = "", note: str = "",
) -> None:
    exceptions_dir = period_dir / EXCEPTIONS_DIR
    exceptions_dir.mkdir(parents=True, exist_ok=True)
    log = exceptions_dir / ACTION_LOG
    is_new = not log.exists()
    entry = {
        "acted_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "operator": operator, "action": action,
        "client_code": client_code, "record_hash": record_hash, "new_hash": new_hash, "invoice_no": invoice_no,
        "party": party, "total": total, "original_reason": original_reason, "note": note,
    }
    with open(log, "a", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=ACTION_COLUMNS)
        if is_new:
            writer.writeheader()
        writer.writerow(entry)


def _log_bill(
    period_dir: Path, operator: str, action: str, bill: Bill, *, client_code: str, original_reason: str,
    new_hash: str = "", note: str = "",
) -> None:
    _log_action(
        period_dir, operator, action, client_code=client_code, record_hash=bill.record_hash, new_hash=new_hash,
        invoice_no=bill.invoice_no, party=bill.counterparty_name, total=bill.to_row()["grand_total"],
        original_reason=original_reason, note=note,
    )


# ---------- checking a corrected bill ----------
def _valid_date(value: str) -> bool:
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        return False
    return True


def _blocking_reasons(bill: Bill) -> str:
    """The reasons a freshly processed bill with these values would be held back (empty when it is fine)."""
    amounts = bill.amounts
    row: dict[str, object] = {
        **bill.to_row(),
        "taxable_value": amounts.taxable_value, "cgst": amounts.cgst, "sgst": amounts.sgst,
        "igst": amounts.igst, "cess": amounts.cess, "grand_total": amounts.grand_total,
        "invoice_date": bill.invoice_date if _valid_date(bill.invoice_date) else float("nan"),
    }
    return intake.validate_row(pd.Series(row))


def _canonical_hashes(canonical_file: Path) -> set[str]:
    if not canonical_file.exists():
        return set()
    return set(pd.read_csv(canonical_file, dtype=str, keep_default_na=False)["record_hash"])


def _processed_row(bill: Bill, note: str, *, checked: bool = False) -> pd.DataFrame:
    """A held bill in the shape of a processed bill, with `note` first among its review notes. A note that rates or
    codes were guessed from item names stays until the operator has checked them (`checked`)."""
    final = bill.to_row(intake.CANONICAL_COLUMNS)
    guessed = [] if checked else [n for n in bill.review_notes.split(NOTE_SEPARATOR) if n.startswith(GUESS_TAG)]
    final["review_notes"] = NOTE_SEPARATOR.join(part for part in (note, *guessed, review_notes(bill)) if part)
    return pd.DataFrame([final])


# ---------- fix and release ----------
def release_exception(
    period: str,
    client_code: str,
    record_hash: str,
    changes: dict[str, str],
    operator: str = "",
    items: Sequence[Mapping[str, str]] | None = None,
) -> str:
    """Correct a held bill and release it to the review queue. Returns its record hash.

    `changes` and `items` work as in ``bill_edit.update_bill``, and the direction (SALES or PURCHASE) can be
    set too. The bill must then pass every check a fresh bill would, otherwise ValueError lists what is still
    wrong and nothing changes. A bill that is for a different client cannot be released: move or discard it.
    """
    held = _locate(period, client_code, record_hash)
    changes, checked = bill_edit.split_confirmation(changes)
    period_dir = held.period_dir
    canonical_file = period_dir / PROCESSED_DIR / "canonical_ready.csv"
    taken = _canonical_hashes(canonical_file)

    prepared = bill_edit.prepare_edit(
        held.bill, changes, items, taken_hashes=taken, editable=bill_edit.EXCEPTION_FIELDS
    )
    updated = prepared.updated if prepared else held.bill
    if updated.record_hash in taken:
        raise ValueError("This invoice is already in the processed bills for the period. Discard the held copy.")

    reasons = _blocking_reasons(updated)
    if reasons:
        raise ValueError(
            "The bill still cannot be released:\n" + "\n".join(f"- {line}" for line in explain_reasons(reasons).split("; "))
        )

    note = f"[RELEASED] Was held back ({held.reason_text}). Corrected and released by {operator or 'an operator'}."
    canonical_file.parent.mkdir(parents=True, exist_ok=True)
    intake.append_deduplicated_csv(canonical_file, _processed_row(updated, note, checked=checked))
    exceptions_util.drop_intake_exception(period_dir / EXCEPTIONS_DIR, record_hash)
    _log_bill(
        period_dir, operator, "RELEASED", held.bill, client_code=client_code, original_reason=held.exception_reason,
        new_hash=updated.record_hash,
        note="Changed: " + (", ".join(sorted(prepared.cleaned)) if prepared else "nothing"),
    )
    return updated.record_hash


# ---------- discard ----------
def discard_exception(period: str, client_code: str, record_hash: str, reason: str, operator: str = "") -> None:
    """Remove a held bill that is not a real invoice, is a duplicate, or was dropped in by mistake.

    The reason is logged and the archived original stays where it is. The bill never becomes processed data.
    """
    reason = reason.strip()
    if not reason:
        raise ValueError("Enter a reason for discarding the bill.")
    held = _locate(period, client_code, record_hash)
    exceptions_util.drop_intake_exception(held.period_dir / EXCEPTIONS_DIR, record_hash)
    _log_bill(
        held.period_dir, operator, "DISCARDED", held.bill, client_code=client_code,
        original_reason=held.exception_reason, note=reason,
    )


# ---------- move to another client ----------
def move_targets(period: str) -> list[tuple[str, str]]:
    """``(client_code, gstin)`` of every client the bill could be moved to."""
    return [(code, gstin) for code, gstin, _ in bill_review.client_periods(period)]


def suggest_target(period: str, held: HeldBill) -> str | None:
    """The client whose GSTIN is printed on the bill (as seller or buyer), if it is another client."""
    printed = {held.bill.seller_gstin.upper(), held.bill.buyer_gstin.upper()} - {""}
    for code, gstin in move_targets(period):
        if code != held.client_code and gstin in printed:
            return code
    return None


def _unique_name(directory: Path, name: str, taken_from: str) -> str:
    if not (directory / name).exists():
        return name
    stem, dot, suffix = name.rpartition(".")
    return f"{stem or name}_from_{taken_from}{dot}{suffix}" if dot else f"{name}_from_{taken_from}"


def _still_referenced(period_dir: Path, source_file: str) -> bool:
    """Is another bill of this client still using the archived original (a file can hold several bills)?"""
    for path in (
        period_dir / PROCESSED_DIR / "canonical_ready.csv",
        period_dir / EXCEPTIONS_DIR / exceptions_util.INTAKE_EXCEPTIONS,
    ):
        if not path.exists():
            continue
        frame = pd.read_csv(path, dtype=str, keep_default_na=False)
        if "source_file" in frame.columns and (frame["source_file"] == source_file).any():
            return True
    return False


def move_exception(period: str, client_code: str, record_hash: str, target_code: str, operator: str = "") -> MoveResult:
    """Move a bill that was dropped into the wrong client's folder to the client it belongs to.

    The target must be a client whose GSTIN is printed on the bill. The bill is classified again for that
    client (sale or purchase, and the other party), checked as a fresh bill, and either goes to its review
    queue or, if it fails a check, is held in the target client's exceptions. The archived original follows it.
    """
    if target_code == client_code:
        raise ValueError("Choose a different client to move the bill to.")
    held = _locate(period, client_code, record_hash)
    period_dir, row = held.period_dir, held.bill
    targets = {code: (gstin, directory) for code, gstin, directory in bill_review.client_periods(period)}
    if target_code not in targets:
        raise ValueError("That client was not found in the master data.")
    target_gstin, target_dir = targets[target_code]

    seller, buyer = row.seller_gstin.upper(), row.buyer_gstin.upper()
    if not (seller or buyer):
        raise ValueError(
            "This bill does not record the GSTINs printed on it, so it cannot be moved automatically. "
            "Correct and release it, or discard it."
        )
    if target_gstin not in {seller, buyer}:
        raise ValueError(
            f"Neither GSTIN on the bill ({seller or '-'} / {buyer or '-'}) is {target_code}'s ({target_gstin}), "
            "so it does not belong to that client."
        )

    direction, counterparty = intake.classify_direction_and_counterparty(
        pd.Series({"client_gstin": target_gstin, "seller_gstin": seller, "buyer_gstin": buyer}), ""
    )
    party_name = row.buyer_name if direction == "SALES" else row.seller_name
    moved = replace(
        row,
        client_gstin=target_gstin,
        supply_direction=direction,
        counterparty_gstin=counterparty,
        counterparty_name=party_name or row.counterparty_name,
        record_hash=intake.make_hash(target_gstin, direction, counterparty, row.invoice_no, row.return_period),
    )

    target_processed = target_dir / PROCESSED_DIR
    target_exceptions = target_dir / EXCEPTIONS_DIR
    target_canonical = target_processed / "canonical_ready.csv"
    held_path = target_exceptions / exceptions_util.INTAKE_EXCEPTIONS
    held_hashes = set(cast("pd.Series[str]", pd.read_csv(held_path, dtype=str, keep_default_na=False)["record_hash"])) if held_path.exists() else set[str]()
    if moved.record_hash in _canonical_hashes(target_canonical) | held_hashes:
        raise ValueError(f"{target_code} already has this invoice. Discard the held copy instead.")

    source_file = row.source_file
    original = period_dir / PROCESSED_DIR / "raw_archive" / source_file
    if source_file and original.exists():
        archive = target_processed / "raw_archive"
        archive.mkdir(parents=True, exist_ok=True)
        moved = replace(moved, source_file=_unique_name(archive, source_file, client_code))
        shutil.copy2(original, archive / moved.source_file)

    reasons = _blocking_reasons(moved)
    if reasons:
        target_exceptions.mkdir(parents=True, exist_ok=True)
        columns = [*intake.CANONICAL_COLUMNS, *intake.EXCEPTION_EXTRA_COLUMNS]
        held_frame = pd.DataFrame([{**moved.to_row(columns), "exception_reason": reasons}])
        intake.append_deduplicated_csv(held_path, held_frame)
    else:
        note = (
            f"[MOVED] Moved here from client {client_code} (it was held back: {held.reason_text}). "
            "Check the place of supply and the tax split."
        )
        target_processed.mkdir(parents=True, exist_ok=True)
        intake.append_deduplicated_csv(target_canonical, _processed_row(moved, note))

    exceptions_util.drop_intake_exception(period_dir / EXCEPTIONS_DIR, record_hash)
    if source_file and original.exists() and not _still_referenced(period_dir, source_file):
        original.unlink()
    _log_bill(
        period_dir, operator, "MOVED", row, client_code=client_code, original_reason=held.exception_reason,
        new_hash=moved.record_hash, note=f"To {target_code}",
    )
    _log_bill(
        target_dir, operator, "RECEIVED", moved, client_code=target_code, original_reason=held.exception_reason,
        note=f"From {client_code}",
    )
    return MoveResult(
        record_hash=moved.record_hash, target_code=target_code, released=not reasons,
        reasons=explain_reasons(reasons).split("; ") if reasons else [],
    )


# ---------- files that failed to read ----------
def discard_failed_file(period: str, client_code: str, source_file: str, reason: str, operator: str = "") -> None:
    """Set aside a file that could not be read and is not wanted. It is moved to ``discarded``, not deleted."""
    reason = reason.strip()
    if not reason:
        raise ValueError("Enter a reason for discarding the file.")
    match = next(
        (r for r in list_failed_files(period) if r["client_code"] == client_code and r["source_file"] == source_file),
        None,
    )
    if match is None:
        raise ValueError("The failed file could not be found. It may already have been handled.")

    period_dir = Path(match["period_dir"])
    exceptions_dir = period_dir / EXCEPTIONS_DIR
    failed_copy = exceptions_dir / f"FAILED_{source_file}"
    if failed_copy.exists():
        discarded = exceptions_dir / DISCARDED_FILES_DIR
        discarded.mkdir(parents=True, exist_ok=True)
        shutil.move(str(failed_copy), str(discarded / _unique_name(discarded, source_file, "again")))
    exceptions_util.clear_intake_failure(exceptions_dir, source_file)
    _log_action(
        period_dir, operator, "DISCARDED_FILE", client_code=client_code, invoice_no=source_file,
        original_reason=match.get("error", ""), note=reason,
    )
