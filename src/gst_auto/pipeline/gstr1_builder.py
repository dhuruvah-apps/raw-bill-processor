"""Preparing each client's GSTR-1 for a period: where it stands, and freezing it as a hashed snapshot.

The sales come from the GST error check (``sales_hygiene_passed.csv``, approved bills only). Freezing writes the JSON
(see ``gstr1_payload``), an Excel copy for review and a manifest holding a fingerprint of the sales it was built from,
so that a later change is noticed. Earlier versions are kept.
"""
from __future__ import annotations

import csv
import hashlib
import json
from datetime import datetime
from typing import TYPE_CHECKING, Any

import pandas as pd

from gst_auto.core import data_paths, hsn_rules, periods, turnover
from gst_auto.core.hsn_rules import EIGHT_DIGIT_CSV
from gst_auto.core.periods import financial_year
from gst_auto.core.workspace import CLIENTS_DIR
from gst_auto.models import Gstr1Client, Gstr1Overview
from gst_auto.pipeline import bill_review, exception_review, hygiene, note_origin
from gst_auto.pipeline.gstr1_payload import (
    SalesDataError,
    UnplacedNoteError,
    build_gstr1_payload,
    earlier_dated,
    read_documents,
    series_ranges,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping
    from pathlib import Path

    from gst_auto.models import SeriesRange
    from gst_auto.pipeline.gstr1_payload import Gstr1Payload, Gstr1Totals

BASE_DIR = CLIENTS_DIR
MASTER_CSV = data_paths.data_file("client_master.csv")

READY = "READY"  # the approved sales can be frozen as this period's GSTR-1
FROZEN = "FROZEN"  # a snapshot is frozen and the sales have not changed since
CHANGED = "CHANGED"  # the sales changed after the snapshot was frozen: freeze a new version
BLOCKED = "BLOCKED"  # held bills, GST errors or bills that cannot be reported come first
NO_SALES = "NO_SALES"  # no approved sales: only a nil return is possible, and only on the operator's say-so
QUARTERLY = "QUARTERLY"  # a quarterly filer files one GSTR-1 for three months, which is not supported yet
STATUS_ORDER = (BLOCKED, CHANGED, NO_SALES, READY, QUARTERLY, FROZEN)  # what needs the operator first

SNAPSHOT_DIR = "04_GSTR1_Snapshot"
MANIFEST_FILE = "snapshot_manifest.json"
SALES_FILE = "sales_hygiene_passed.csv"
SALES_DTYPES = {"pos_state_code": str, "hsn_sac": str, "counterparty_gstin": str}
NO_SALES_HASH = hashlib.sha256(b"no sales").hexdigest()  # the fingerprint of "no sales", whatever the file holds
EMPTY_SALES_COLUMNS = [
    "record_hash", "client_gstin", "return_period", "supply_direction",
    "voucher_type", "invoice_no", "invoice_date", "counterparty_gstin",
    "pos_state_code", "hsn_sac", "taxable_value", "cgst", "sgst",
    "igst", "cess", "grand_total", "source_file",
]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()


def write_review_excel(xlsx_path: Path, sales_df: pd.DataFrame, payload: Gstr1Payload, totals: Gstr1Totals) -> None:
    """The Excel copy that is frozen with the JSON, for reading the return without opening the JSON."""
    with pd.ExcelWriter(xlsx_path, engine="openpyxl") as writer:
        pd.DataFrame([totals]).to_excel(writer, sheet_name="Executive_Summary", index=False)
        if not sales_df.empty:
            sales_df.to_excel(writer, sheet_name="All_Sales_Vouchers", index=False)
        if payload["b2cs"]:
            pd.DataFrame(payload["b2cs"]).to_excel(writer, sheet_name="Table7_B2CS", index=False)
        hsn = payload["hsn"]
        for rows, sheet in ((hsn.get("hsn_b2b", []), "Table12_HSN_B2B"), (hsn.get("hsn_b2c", []), "Table12_HSN_B2C")):
            if rows:
                pd.DataFrame(rows).to_excel(writer, sheet_name=sheet, index=False)
        documents: list[dict[str, Any]] = [
            {"doc_num": detail["doc_num"], **doc} for detail in payload["doc_issue"]["doc_det"] for doc in detail["docs"]
        ]
        if documents:
            pd.DataFrame(documents).to_excel(writer, sheet_name="Table13_Documents", index=False)


def _read_master() -> list[dict[str, str]]:
    if not MASTER_CSV.exists():
        raise FileNotFoundError(f"Missing {MASTER_CSV}. Add your clients under Master Data first.")
    with open(MASTER_CSV, encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def _sales_frame(sales_csv: Path) -> pd.DataFrame:
    """The approved sales of the period; no rows when there is no file."""
    if not sales_csv.exists():
        return pd.DataFrame(columns=EMPTY_SALES_COLUMNS)
    try:
        return pd.read_csv(sales_csv, dtype=SALES_DTYPES)
    except pd.errors.EmptyDataError:
        return pd.DataFrame(columns=EMPTY_SALES_COLUMNS)


def _source_hash(sales_csv: Path, sales: pd.DataFrame) -> str:
    """The fingerprint of the sales a snapshot is built from. "No sales" has one fingerprint, whether the file is
    missing or holds only its header."""
    return sha256_file(sales_csv) if not sales.empty else NO_SALES_HASH


def _snapshots(snap_dir: Path) -> list[dict[str, Any]]:
    path = snap_dir / MANIFEST_FILE
    if not path.exists():
        return []
    manifest = json.loads(path.read_text(encoding="utf-8"))
    return list(manifest.get("snapshots", []))


def _csv_rows(path: Path) -> int:
    if not path.exists():
        return 0
    try:
        return len(pd.read_csv(path, dtype=str, keep_default_na=False))
    except pd.errors.EmptyDataError:
        return 0


def _review_file(json_file: str) -> str:
    """The name of the Excel copy that is frozen with a JSON file."""
    return json_file.replace("GSTR1_", "GSTR1_Review_", 1).removesuffix(".json") + ".xlsx" if json_file else ""


def _client_state(row: dict[str, str], period: str) -> Gstr1Client | None:
    code = row.get("client_code", "").strip().upper()
    gstin = row.get("gstin", "").strip().upper()
    if not code or not gstin:
        return None
    frequency = row.get("filing_frequency", "").strip() or "Monthly"
    period_dir = BASE_DIR / f"{code}_{gstin}" / financial_year(period) / period
    snap_dir = period_dir / SNAPSHOT_DIR
    sales_csv = period_dir / "02_Processed" / SALES_FILE
    snapshots = _snapshots(snap_dir)
    latest = snapshots[-1] if snapshots else None

    sales = _sales_frame(sales_csv)
    problem = ""
    totals: Gstr1Totals | None = None
    gaps: tuple[SeriesRange, ...] = ()
    earlier = 0
    unplaced: tuple[tuple[str, str], ...] = ()
    band = turnover.stored_band(row.get("turnover_band", ""))
    min_digits = turnover.min_hsn_digits(band)
    eight_digit = hsn_rules.load_eight_digit_prefixes(EIGHT_DIGIT_CSV)
    try:
        _, totals = build_gstr1_payload(
            gstin, period, sales, originals=lambda: note_origin.client_originals(period_dir.parents[1], gstin),
            min_hsn_digits=min_digits, eight_digit_prefixes=eight_digit,
        )
        docs = read_documents(sales, gstin, period, min_hsn_digits=min_digits, eight_digit_prefixes=eight_digit)
        gaps = tuple(series for series in series_ranges(docs) if series.missing)
        earlier = earlier_dated(docs, period)
    except UnplacedNoteError as exc:  # notes to unregistered buyers that the operator has to answer
        problem = str(exc)
        unplaced = tuple(exc.notes)
    except SalesDataError as exc:  # bills that cannot go into a GSTR-1 as they are
        problem = str(exc)
    except (ValueError, KeyError) as exc:  # a sales file that was edited by hand or is not the usual one
        problem = f"{type(exc).__name__}: {exc}"
    held = exception_review.count_open_for(period_dir)
    flagged = _csv_rows(period_dir / "03_Exceptions" / "hygiene_exceptions.csv")

    band_missing = not band and not sales.empty  # sales cannot be frozen until the HSN rule of the client is known
    if periods.is_quarterly(frequency):
        status = QUARTERLY
    elif latest is not None and latest.get("source_csv_sha256") == _source_hash(sales_csv, sales):
        status = FROZEN
    elif held or flagged or problem or band_missing:
        status = BLOCKED
    elif sales.empty:
        status = NO_SALES
    else:
        status = CHANGED if latest is not None else READY

    json_file = str(latest.get("gstr1_json_file", "")) if latest else ""
    return Gstr1Client(
        code=code, name=row.get("legal_name", "").strip(), gstin=gstin, frequency=frequency, status=status,
        problem=problem, bills=len(sales), taxable=totals["net_taxable"] if totals else 0.0,
        igst=totals["net_igst"] if totals else 0.0, cgst=totals["net_cgst"] if totals else 0.0,
        sgst=totals["net_sgst"] if totals else 0.0, cess=totals["net_cess"] if totals else 0.0,
        held=held, flagged=flagged, waiting=bill_review.review_counts(period_dir).waiting,
        nil_return=bool(totals["nil_return"]) if totals else False, version=int(latest["version"]) if latest else 0,
        frozen_at=str(latest.get("frozen_at", "")) if latest else "", folder=snap_dir, json_file=json_file,
        review_file=_review_file(json_file), gaps=gaps, earlier_dated=earlier, unplaced_notes=unplaced,
        turnover_band=band, band_missing=band_missing,
    )


def gstr1_overview(period: str) -> Gstr1Overview:
    """Where each client's GSTR-1 stands for the period. Only reads; the clients needing attention come first."""
    if not periods.is_period(period):
        raise ValueError(f"'{period}' is not a period: use MM-YYYY, for example 11-2026.")
    states = [state for row in _read_master() if (state := _client_state(row, period)) is not None]
    states.sort(key=lambda state: (STATUS_ORDER.index(state.status), state.code))
    return Gstr1Overview(period, financial_year(period), states)


def _freeze(state: Gstr1Client, period: str, operator: str, *, nil: bool, gaps_confirmed: bool) -> None:
    """Write the JSON and the review workbook for the client and record them as the next snapshot version."""
    snap_dir = state.folder
    snap_dir.mkdir(parents=True, exist_ok=True)
    sales_csv = snap_dir.parent / "02_Processed" / SALES_FILE
    sales = pd.DataFrame(columns=EMPTY_SALES_COLUMNS) if nil else _sales_frame(sales_csv)
    nil_source = "NIL_CONFIRMED_BY_OPERATOR" if nil else ""

    snapshots = _snapshots(snap_dir)
    version = len(snapshots) + 1
    payload, totals = build_gstr1_payload(
        state.gstin, period, sales, nil_source=nil_source, gaps_cancelled=gaps_confirmed,
        originals=lambda: note_origin.client_originals(snap_dir.parents[2], state.gstin),
        min_hsn_digits=turnover.min_hsn_digits(state.turnover_band),
        eight_digit_prefixes=hsn_rules.load_eight_digit_prefixes(EIGHT_DIGIT_CSV),
    )
    suffix = "_NIL" if totals["nil_return"] else ""
    stem = f"{state.gstin}_{period.replace('-', '')}{suffix}_v{version}"
    json_file = f"GSTR1_{stem}.json"
    json_path = snap_dir / json_file
    json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    write_review_excel(snap_dir / f"GSTR1_Review_{stem}.xlsx", sales, payload, totals)

    snapshots.append({
        "version": version,
        "frozen_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source_csv_sha256": _source_hash(sales_csv, sales),
        "gstr1_json_file": json_file,
        "gstr1_json_sha256": sha256_file(json_path),
        "totals": totals,
        "operator": operator,
        "confirmed_standard_supplies_only": True,  # the operator confirmed there are no supplies this tool cannot handle
        "missing_numbers_confirmed_cancelled": [
            {"doc_num": gap.doc_num, "series": gap.series, "first": gap.first, "last": gap.last, "missing": list(gap.missing)}
            for gap in state.gaps
        ] if gaps_confirmed else [],
    })
    manifest = {"client_gstin": state.gstin, "period": period, "snapshots": snapshots}
    (snap_dir / MANIFEST_FILE).write_text(json.dumps(manifest, indent=2), encoding="utf-8")


def prepare_gstr1(
    period: str,
    *,
    freeze_codes: Collection[str] = (),
    nil_codes: Collection[str] = (),
    gaps_confirmed: Collection[str] = (),
    operator: str = "",
    confirmed: bool = False,
) -> Gstr1Overview:
    """Check the approved bills for GST errors, then freeze GSTR-1 for the chosen clients.

    `freeze_codes` are clients whose approved sales are ready (or changed since an earlier freeze); `nil_codes` are
    clients with no approved sales whose nil return the operator has decided to create. Clients whose state does
    not allow it (held bills, GST errors, bills that cannot be reported, a quarterly filer) are left alone and say why
    in the result. `confirmed` must be true: the operator confirms that the period has none of the supplies this tool
    cannot handle (exports, SEZ, nil-rated or exempt, reverse charge, advances, amendments). `gaps_confirmed` are the
    clients whose missing document numbers the operator confirmed were cancelled; a client with missing numbers that is
    not in it is not frozen.
    """
    if not periods.is_period(period):
        raise ValueError(f"'{period}' is not a period: use MM-YYYY, for example 11-2026.")
    freeze = {code.strip().upper() for code in freeze_codes}
    nil = {code.strip().upper() for code in nil_codes}
    cancelled = {code.strip().upper() for code in gaps_confirmed}
    if (freeze or nil) and not confirmed:
        raise ValueError(
            "Confirm first that the period has none of: exports, SEZ supplies, nil-rated or exempt supplies, "
            "reverse charge, advances or amendments. This tool cannot include them."
        )
    hygiene.run_hygiene_for_period(period, approved_only=True)  # makes the sales file from the approved bills only
    for state in gstr1_overview(period).clients:
        if state.code in freeze and state.status in {READY, CHANGED}:
            if not state.gaps or state.code in cancelled:
                _freeze(state, period, operator, nil=False, gaps_confirmed=bool(state.gaps))
        elif state.code in nil and state.status == NO_SALES:
            _freeze(state, period, operator, nil=True, gaps_confirmed=False)
    return gstr1_overview(period)


def answer_notes(period: str, client_code: str, answers: Mapping[tuple[str, str], str]) -> Gstr1Overview:
    """Record the operator's answers about a client's notes to unregistered buyers, then check the bills again.

    `answers` maps ``(document type, number)`` to ``"Y"`` (the invoice the note corrects was above Rs 1,00,000 and to
    another state, a B2CL invoice) or ``"N"``. This is for notes that were approved before they could be answered.
    """
    if not periods.is_period(period):
        raise ValueError(f"'{period}' is not a period: use MM-YYYY, for example 11-2026.")
    if any(answer not in {"Y", "N"} for answer in answers.values()):
        raise ValueError("Each answer must be Y or N.")
    code = client_code.strip().upper()
    for row in _read_master():
        gstin = row.get("gstin", "").strip().upper()
        if row.get("client_code", "").strip().upper() == code and gstin:
            note_origin.record_answers(BASE_DIR / f"{code}_{gstin}" / financial_year(period) / period, answers)
    hygiene.run_hygiene_for_period(period, approved_only=True)
    return gstr1_overview(period)