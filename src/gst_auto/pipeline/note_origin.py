"""Credit and debit notes to unregistered buyers: is the invoice a note corrects a B2CL invoice?

Table 9B reports such a note under CDNUR only when its invoice was B2CL (to another state, above Rs 1,00,000), and
otherwise it adjusts the B2CS figures. The answer comes from the invoice number on the note, looked up in the
client's own bills of every period, or from the operator. A note that cannot be placed either way must not be
approved: it would block the client's GSTR-1 later, when the bill can no longer be edited.
"""
from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

import pandas as pd

from gst_auto.models import as_number, as_text
from gst_auto.pipeline.gstr1_payload import (
    SalesDataError,
    UnplacedNoteError,
    b2cl_threshold,
    invoice_key,
    note_routes,
    read_documents,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

NOTE_TYPES = {"CRN", "DBN"}


def client_originals(client_root: Path, client_gstin: str) -> dict[str, bool]:
    """Every sales invoice in the client's bills (all periods): its number, and whether it was a B2CL invoice.

    Only the few columns that decide it are read, and a bill that is broken in some other way still counts. A
    number that was used twice with different outcomes is left out, since it cannot say what a note refers to.
    """
    client_state = client_gstin[:2]
    seen: defaultdict[str, set[bool]] = defaultdict(set)
    for path in sorted(client_root.glob("*/*/02_Processed/canonical_ready.csv")):
        try:
            frame = pd.read_csv(path, dtype=str, keep_default_na=False)
        except (pd.errors.EmptyDataError, OSError):
            continue
        for row in frame.to_dict("records"):
            if as_text(row.get("supply_direction")) != "SALES" or (as_text(row.get("voucher_type")) or "INV") != "INV":
                continue
            value = as_number(row.get("grand_total"))
            if value <= 0:
                value = sum(as_number(row.get(name)) for name in ("taxable_value", "cgst", "sgst", "igst", "cess"))
            inter_state = as_text(row.get("pos_state_code")).zfill(2) != client_state
            unregistered = not as_text(row.get("counterparty_gstin"))
            seen[invoice_key(as_text(row.get("invoice_no")))].add(unregistered and inter_state and value > b2cl_threshold())
    return {key: next(iter(outcomes)) for key, outcomes in seen.items() if key and len(outcomes) == 1}


def refuse_unplaced_note(row: Mapping[str, object], client_gstin: str, client_root: Path) -> None:
    """Raise ValueError when `row` is a note to an unregistered buyer that cannot be placed in Table 9B yet.

    Anything else about the bill is not judged here, so a bill with another fault is left to the other checks.
    """
    voucher_type = as_text(row.get("voucher_type")).upper() or "INV"
    if voucher_type not in NOTE_TYPES or as_text(row.get("supply_direction")) != "SALES":
        return
    try:
        docs = read_documents(pd.DataFrame([dict(row)]), client_gstin)
    except SalesDataError:
        return  # some other fault: the other checks report it
    try:
        note_routes(docs, lambda: client_originals(client_root, client_gstin))
    except UnplacedNoteError as exc:
        raise ValueError(f"{exc}. Edit the bill and answer it, then approve it.") from exc


def record_answers(period_dir: Path, answers: Mapping[tuple[str, str], str]) -> int:
    """Write the operator's answer (``"Y"`` or ``"N"``) on notes of one period, by ``(document type, number)``.

    This is for notes that were approved before the question existed or were never answered: an approved bill
    cannot be edited, so the answer is the only thing that may be added to it. It goes into the processed bills and
    the approval queue, and the next GST error check carries it into the sales file. Returns how many notes changed.
    """
    changed = 0
    for name in ("canonical_ready.csv", "bill_approval_queue.csv"):
        path = period_dir / "02_Processed" / name
        if not path.exists():
            continue
        frame = pd.read_csv(path, dtype=str, keep_default_na=False)
        if "invoice_no" not in frame.columns:
            continue
        if "against_b2cl" not in frame.columns:
            frame["against_b2cl"] = ""
        kinds = frame["voucher_type"].replace("", "INV") if "voucher_type" in frame.columns else pd.Series("INV", index=frame.index)
        sales = frame["supply_direction"] == "SALES" if "supply_direction" in frame.columns else pd.Series(True, index=frame.index)
        count = 0
        for (voucher_type, number), answer in answers.items():
            hit = (frame["invoice_no"] == number) & (kinds == voucher_type) & sales
            frame.loc[hit, "against_b2cl"] = answer
            count += int(hit.sum())
        frame.to_csv(path, index=False)
        changed = max(changed, count)
    return changed
