"""Queue canonical bills for operator approval before Tally export."""
from __future__ import annotations

import csv
import json
import logging
import sys
from datetime import datetime
from typing import TYPE_CHECKING, Any, cast

import pandas as pd

from gst_auto.core import app_settings, data_paths
from gst_auto.core.log_config import audit, setup_logging
from gst_auto.core.periods import financial_year
from gst_auto.core.workspace import CLIENTS_DIR
from gst_auto.models import ReviewCounts
from gst_auto.pipeline import note_origin
from gst_auto.pipeline.bill_checks import has_guess

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

BASE_DIR = CLIENTS_DIR
logger = logging.getLogger(__name__)
MASTER_CSV = data_paths.data_file("client_master.csv")
QUEUE_FILE = "bill_approval_queue.csv"
QUEUE_COLUMNS = ["approval_status", "queued_at", "operator", "decided_at", "rejection_reason"]


def queue_path(processed_dir: Path) -> Path:
    return processed_dir / QUEUE_FILE


def approved_bill_hashes(processed_dir: Path) -> set[str]:
    path = queue_path(processed_dir)
    if not path.exists():
        return set()
    df = pd.read_csv(path, dtype=str, keep_default_na=False)
    if "approval_status" not in df.columns or "record_hash" not in df.columns:
        return set()
    return set(df.loc[df["approval_status"] == "APPROVED", "record_hash"])


def _hash_column(path: Path, column: str) -> list[str]:
    if not path.exists():
        return []
    try:
        frame = pd.read_csv(path, dtype=str, keep_default_na=False)
    except pd.errors.EmptyDataError:
        return []
    return list(frame[column]) if column in frame.columns else []


def review_counts(period_dir: Path) -> ReviewCounts:
    """How many of a client's bills for the period wait for review, are approved or were rejected.

    Bills that were read but are not in the approval queue yet count as waiting. This only reads: it does not
    create or change the queue.
    """
    processed_dir = period_dir / "02_Processed"
    queue = queue_path(processed_dir)
    status = dict(zip(_hash_column(queue, "record_hash"), _hash_column(queue, "approval_status"), strict=False))
    known = set(_hash_column(processed_dir / "canonical_ready.csv", "record_hash")) | set(status)
    return ReviewCounts(
        waiting=sum(status.get(record_hash, "PENDING") == "PENDING" for record_hash in known),
        approved=sum(value == "APPROVED" for value in status.values()),
        rejected=sum(value == "REJECTED" for value in status.values()),
    )


class UnconfirmedGuessError(ValueError):
    """A bill whose GST rate or HSN/SAC was guessed from the item names cannot be approved until the operator checks it."""


def queued_bill_rows(period: str | None = None, status: str | None = "PENDING") -> list[dict[str, str]]:
    """The approval-queue rows of the period with client context: those with this approval status, or all of them when
    `status` is None."""
    period = period or app_settings.default_period()
    rows: list[dict[str, str]] = []
    for code, gstin, period_dir in _client_periods(period):
        path = queue_path(period_dir / "02_Processed")
        if not path.exists():
            continue
        queue = pd.read_csv(path, dtype=str, keep_default_na=False)
        chosen = queue if status is None else queue[queue["approval_status"] == status]
        for _, row in chosen.iterrows():
            item = cast("dict[str, str]", {column: str(value) for column, value in row.items()})
            item["client_code"] = code
            item["client_gstin"] = gstin
            item["period_dir"] = str(period_dir)
            rows.append(item)
    return rows


def pending_bill_rows(period: str | None = None) -> list[dict[str, str]]:
    """Return pending queue rows with client context for GUI/other callers."""
    return queued_bill_rows(period, "PENDING")


def decide_bill(
    period: str,
    record_hash: str,
    status: str,
    operator: str,
    rejection_reason: str = "",
) -> bool:
    """Record an operator approval/rejection for one queued bill."""
    if status not in {"APPROVED", "REJECTED"}:
        raise ValueError("status must be APPROVED or REJECTED")

    for _, gstin, period_dir in _client_periods(period):
        path = queue_path(period_dir / "02_Processed")
        if not path.exists():
            continue
        queue = pd.read_csv(path, dtype=str, keep_default_na=False)
        matches = queue["record_hash"] == record_hash
        if not matches.any():
            continue

        if status == "APPROVED":
            decided = {str(column): str(value) for column, value in queue.loc[matches].iloc[0].items()}
            if has_guess(decided.get("review_notes", "")):
                raise UnconfirmedGuessError(
                    "The GST rate or HSN/SAC of this bill was guessed from the item names, not read from the bill. "
                    "Open Edit Bill, check them, tick the confirmation and save; then approve it."
                )
            # A note that cannot be placed in the GSTR-1 must be answered while the bill can still be edited
            note_origin.refuse_unplaced_note(decided, gstin, period_dir.parents[1])
        queue.loc[matches, "approval_status"] = status
        queue.loc[matches, "operator"] = operator
        queue.loc[matches, "decided_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        queue.loc[matches, "rejection_reason"] = rejection_reason if status == "REJECTED" else ""
        queue.to_csv(path, index=False)
        audit("bill decided", status=status, period=period, bill=record_hash[:12], operator=operator or "-")
        return True
    return False


def client_periods(period: str) -> list[tuple[str, str, Path]]:
    """``(client_code, client_gstin, period_dir)`` for every client in the master data."""
    return _client_periods(period)


def _client_periods(period: str) -> list[tuple[str, str, Path]]:
    if not MASTER_CSV.exists():
        raise FileNotFoundError(f"Missing {MASTER_CSV}. Ensure client_master.csv exists.")

    fy = financial_year(period)
    with open(MASTER_CSV, encoding="utf-8-sig") as f:
        clients = list(csv.DictReader(f))

    periods: list[tuple[str, str, Path]] = []
    for client in clients:
        code = client.get("client_code", "").strip()
        gstin = client.get("gstin", "").strip().upper()
        if code and gstin:
            periods.append((code, gstin, BASE_DIR / f"{code}_{gstin}" / fy / period))
    return periods


def queue_processed_bills(period: str | None = None) -> list[Path]:
    """Create/update per-client approval queues from canonical bills."""
    period = period or app_settings.default_period()
    queued_paths: list[Path] = []
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    for code, gstin, period_dir in _client_periods(period):
        processed_dir = period_dir / "02_Processed"
        canonical_path = processed_dir / "canonical_ready.csv"
        if not canonical_path.exists():
            continue

        canonical = pd.read_csv(canonical_path, dtype=str, keep_default_na=False)
        if canonical.empty:
            continue

        path = queue_path(processed_dir)
        existing = pd.read_csv(path, dtype=str, keep_default_na=False) if path.exists() else pd.DataFrame()
        existing_by_hash = (
            existing.set_index("record_hash").to_dict(orient="index")
            if "record_hash" in existing.columns
            else {}
        )

        queue = canonical.copy()
        for column in QUEUE_COLUMNS:
            queue[column] = ""
        queue["approval_status"] = "PENDING"
        queue["queued_at"] = now

        for index, row in queue.iterrows():
            metadata = existing_by_hash.get(str(row["record_hash"]))
            if metadata:
                for column in QUEUE_COLUMNS:
                    queue.at[index, column] = metadata.get(column, "")
                queue.at[index, "approval_status"] = metadata.get("approval_status", "PENDING") or "PENDING"
                queue.at[index, "queued_at"] = metadata.get("queued_at", now) or now

        queue.to_csv(path, index=False)
        queued_paths.append(path)
        pending = int((queue["approval_status"] == "PENDING").sum())
        logger.info("[Bill Review] %s_%s | %s | %s pending", code, gstin, period, pending)

    if not queued_paths:
        logger.info("No processed bills found for period %s.", period)
    return queued_paths


def _log_bill(row: pd.Series[Any]) -> None:
    fields = [
        ("Invoice", "invoice_no"),
        ("Date", "invoice_date"),
        ("Direction", "supply_direction"),
        ("Party", "counterparty_name"),
        ("Party GSTIN", "counterparty_gstin"),
        ("State", "pos_state_code"),
        ("HSN/SAC", "hsn_sac"),
        ("Taxable", "taxable_value"),
        ("CGST", "cgst"),
        ("SGST", "sgst"),
        ("IGST", "igst"),
        ("CESS", "cess"),
        ("Grand Total", "grand_total"),
    ]
    lines = ["-" * 72, *(f"{label:<14}: {row.get(column, '')}" for label, column in fields), "Items:"]
    try:
        loaded: object = json.loads(row.get("items_json", ""))
    except (json.JSONDecodeError, TypeError):
        loaded = []
    items = cast("list[object]", loaded) if isinstance(loaded, list) else []
    for item in items:
        if isinstance(item, dict):
            detail = cast("dict[str, Any]", item)
            lines.append(
                "  - "
                f"{detail.get('item_description', '')} | "
                f"qty={detail.get('quantity', '')} | "
                f"rate={detail.get('rate', '')} | "
                f"taxable={detail.get('taxable_value', '')} | "
                f"GST={detail.get('tax_rate', '')}%"
            )
    logger.info("\n".join(lines))


def review_pending_bills(
    period: str | None = None,
    operator: str = "",
    input_fn: Callable[[str], str] = input,
) -> int:
    """Interactively approve or reject pending bills."""
    period = period or app_settings.default_period()
    reviewed = 0
    if not operator:
        operator = input_fn("Operator name: ").strip() or "operator"

    for code, gstin, period_dir in _client_periods(period):
        path = queue_path(period_dir / "02_Processed")
        if not path.exists():
            continue

        queue = pd.read_csv(path, dtype=str, keep_default_na=False)
        pending = queue[queue["approval_status"] == "PENDING"]
        if pending.empty:
            continue

        logger.info("=== %s_%s | %s | %s pending ===", code, gstin, period, len(pending))
        for index, row in pending.iterrows():
            _log_bill(row)
            choice = input_fn("Approve [A], Reject [R], or Skip [S]: ").strip().upper()
            if choice == "S":
                continue
            if choice not in {"A", "R"}:
                logger.warning("Use A, R or S.")
                continue

            queue.at[index, "approval_status"] = "APPROVED" if choice == "A" else "REJECTED"
            queue.at[index, "operator"] = operator
            queue.at[index, "decided_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            queue.at[index, "rejection_reason"] = (
                input_fn("Rejection reason: ").strip() if choice == "R" else ""
            )
            queue.to_csv(path, index=False)
            reviewed += 1
            logger.info("[%s] %s", "APPROVED" if choice == "A" else "REJECTED", row["invoice_no"])

    if reviewed == 0:
        logger.info("No pending bills were reviewed.")
    return reviewed


def list_pending_bills(period: str | None = None) -> int:
    period = period or app_settings.default_period()
    pending_count = 0
    for code, gstin, period_dir in _client_periods(period):
        path = queue_path(period_dir / "02_Processed")
        if not path.exists():
            continue
        queue = pd.read_csv(path, dtype=str, keep_default_na=False)
        pending = queue[queue["approval_status"] == "PENDING"]
        if pending.empty:
            continue
        logger.info("=== %s_%s | %s | %s pending ===", code, gstin, period, len(pending))
        for _, row in pending.iterrows():
            _log_bill(row)
        pending_count += len(pending)
    if pending_count == 0:
        logger.info("No pending bills.")
    return pending_count


def main(argv: list[str] | None = None) -> int:
    setup_logging()
    args = list(sys.argv[1:] if argv is None else argv)
    period = args[0] if args and not args[0].startswith("--") else None
    if "--queue" in args:
        queue_processed_bills(period)
    if "--list" in args:
        list_pending_bills(period)
        return 0

    operator = ""
    if "--operator" in args:
        index = args.index("--operator")
        if index + 1 < len(args):
            operator = args[index + 1]
    review_pending_bills(period, operator=operator)
    return 0


if __name__ == "__main__":
    sys.exit(main())
