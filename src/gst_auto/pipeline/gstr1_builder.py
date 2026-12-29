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

from gst_auto.core import data_paths, periods, turnover
from gst_auto.core.hsn_rules import EIGHT_DIGIT_CSV, HSN_MASTER_JSON, SAC_MASTER_JSON, rules_for_band
from gst_auto.core.log_config import audit
from gst_auto.core.periods import financial_year
from gst_auto.core.workspace import CLIENTS_DIR
from gst_auto.models import Gstr1Client, Gstr1Overview
from gst_auto.pipeline import bill_review, exception_review, filing_tracker_and_audit, hygiene, iff_furnished, note_origin
from gst_auto.pipeline.gstr1_payload import (
    SalesDataError,
    UnplacedNoteError,
    build_gstr1_payload,
    earlier_dated,
    quantity_check,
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
QUARTERLY = "QUARTERLY"  # a quarterly filer in the first two months of a quarter: the return is prepared in the last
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


def _month_dirs(code: str, gstin: str, period: str, frequency: str) -> list[tuple[str, Path]]:
    """The months a client's GSTR-1 for `period` covers, each with its folder: the period itself, or for a quarterly
    filer in a quarter-end month the quarter's three months."""
    months = periods.quarter_months(period) if periods.is_quarterly(frequency) and periods.is_quarter_end(period) else [period]
    root = BASE_DIR / f"{code}_{gstin}"
    return [(month, root / financial_year(month) / month) for month in months]


def _combined_sales(month_dirs: list[tuple[str, Path]]) -> pd.DataFrame:
    """The approved sales of all the months together."""
    frames = [_sales_frame(folder / "02_Processed" / SALES_FILE) for _, folder in month_dirs]
    if len(frames) == 1:
        return frames[0]
    filled = [frame for frame in frames if not frame.empty]
    return pd.concat(filled, ignore_index=True) if filled else pd.DataFrame(columns=EMPTY_SALES_COLUMNS)


def _sources_hash(month_dirs: list[tuple[str, Path]], sales: pd.DataFrame) -> str:
    """The fingerprint of what a snapshot is built from: the sales file of a month, or for a quarter the sales files of
    its three months and the imported IFF files, so that importing an IFF file later shows the snapshot as changed."""
    if sales.empty:
        return NO_SALES_HASH
    files = [folder / "02_Processed" / SALES_FILE for _, folder in month_dirs]
    if len(files) == 1:
        return sha256_file(files[0])
    parts = [sha256_file(path) if not _sales_frame(path).empty else NO_SALES_HASH for path in files]
    parts += [sha256_file(path) for path in iff_furnished.iff_files(month_dirs)]
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


def _client_state(row: dict[str, str], period: str) -> Gstr1Client | None:
    code = row.get("client_code", "").strip().upper()
    gstin = row.get("gstin", "").strip().upper()
    if not code or not gstin:
        return None
    frequency = row.get("filing_frequency", "").strip() or "Monthly"
    quarterly = periods.is_quarterly(frequency)
    month_dirs = _month_dirs(code, gstin, period, frequency)
    period_dir = month_dirs[-1][1]
    snap_dir = period_dir / SNAPSHOT_DIR
    name = row.get("legal_name", "").strip()
    if quarterly and not periods.is_quarter_end(period):  # months 1 and 2: the return is prepared in the last month
        return Gstr1Client(
            code=code, name=name, gstin=gstin, frequency=frequency, status=QUARTERLY, problem="",
            bills=len(_sales_frame(period_dir / "02_Processed" / SALES_FILE)), taxable=0.0, igst=0.0, cgst=0.0, sgst=0.0,
            cess=0.0, held=0, flagged=0, waiting=0, nil_return=False, version=0, frozen_at="", folder=snap_dir,
            json_file="", review_file="", turnover_band=turnover.stored_band(row.get("turnover_band", "")),
        )
    snapshots = _snapshots(snap_dir)
    latest = snapshots[-1] if snapshots else None

    sales = _combined_sales(month_dirs)
    problem = ""
    totals: Gstr1Totals | None = None
    gaps: tuple[SeriesRange, ...] = ()
    earlier = 0
    to_check: tuple[str, ...] = ()
    unplaced: tuple[tuple[str, str], ...] = ()
    band = turnover.stored_band(row.get("turnover_band", ""))
    rules = rules_for_band(band, EIGHT_DIGIT_CSV, HSN_MASTER_JSON, SAC_MASTER_JSON)
    furnished: frozenset[tuple[str, str]] = frozenset()
    iff_missing: tuple[str, ...] = ()
    if quarterly:  # invoices already furnished through the IFF are not reported a second time
        months = [month for month, _ in month_dirs]
        recorded = filing_tracker_and_audit.iff_recorded_months(gstin, months)
        imported = iff_furnished.imported_months(month_dirs)
        iff_missing = tuple(month for month in recorded if month not in imported)
        furnished = iff_furnished.furnished_documents(month_dirs)
    try:
        _, totals = build_gstr1_payload(
            gstin, period, sales, originals=lambda: note_origin.client_originals(period_dir.parents[1], gstin),
            rules=rules, furnished=furnished,
        )
        docs = read_documents(sales, gstin, period, rules=rules)
        gaps = tuple(series for series in series_ranges(docs) if series.missing)
        earlier = earlier_dated(docs, month_dirs[0][0])
        to_check = tuple(quantity_check(docs))
    except UnplacedNoteError as exc:  # notes to unregistered buyers that the operator has to answer
        problem = str(exc)
        unplaced = tuple(exc.notes)
    except SalesDataError as exc:  # bills that cannot go into a GSTR-1 as they are
        problem = str(exc)
    except (ValueError, KeyError) as exc:  # a sales file that was edited by hand or is not the usual one
        problem = f"{type(exc).__name__}: {exc}"
    held = sum(exception_review.count_open_for(folder) for _, folder in month_dirs)
    flagged = sum(_csv_rows(folder / "03_Exceptions" / "hygiene_exceptions.csv") for _, folder in month_dirs)

    band_missing = not band and not sales.empty  # sales cannot be frozen until the HSN rule of the client is known
    if latest is not None and latest.get("source_csv_sha256") == _sources_hash(month_dirs, sales):
        status = FROZEN
    elif held or flagged or problem or band_missing or iff_missing:
        status = BLOCKED
    elif sales.empty:
        status = NO_SALES
    else:
        status = CHANGED if latest is not None else READY

    json_file = str(latest.get("gstr1_json_file", "")) if latest else ""
    return Gstr1Client(
        code=code, name=name, gstin=gstin, frequency=frequency, status=status,
        problem=problem, bills=len(sales), taxable=totals["net_taxable"] if totals else 0.0,
        igst=totals["net_igst"] if totals else 0.0, cgst=totals["net_cgst"] if totals else 0.0,
        sgst=totals["net_sgst"] if totals else 0.0, cess=totals["net_cess"] if totals else 0.0,
        held=held, flagged=flagged, waiting=sum(bill_review.review_counts(folder).waiting for _, folder in month_dirs),
        nil_return=bool(totals["nil_return"]) if totals else False, version=int(latest["version"]) if latest else 0,
        frozen_at=str(latest.get("frozen_at", "")) if latest else "", folder=snap_dir, json_file=json_file,
        review_file=_review_file(json_file), gaps=gaps, earlier_dated=earlier, unplaced_notes=unplaced,
        turnover_band=band, band_missing=band_missing, months=tuple(month for month, _ in month_dirs) if quarterly else (),
        iff_missing=iff_missing, iff_excluded=totals["iff_excluded"] if totals else 0, quantity_check=to_check,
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
    month_dirs = _month_dirs(state.code, state.gstin, period, state.frequency)
    sales = pd.DataFrame(columns=EMPTY_SALES_COLUMNS) if nil else _combined_sales(month_dirs)
    nil_source = "NIL_CONFIRMED_BY_OPERATOR" if nil else ""
    quarterly = periods.is_quarterly(state.frequency)
    furnished = iff_furnished.furnished_documents(month_dirs) if quarterly and not nil else frozenset[tuple[str, str]]()

    snapshots = _snapshots(snap_dir)
    version = len(snapshots) + 1
    payload, totals = build_gstr1_payload(
        state.gstin, period, sales, nil_source=nil_source, gaps_cancelled=gaps_confirmed,
        originals=lambda: note_origin.client_originals(snap_dir.parents[2], state.gstin),
        rules=rules_for_band(state.turnover_band, EIGHT_DIGIT_CSV, HSN_MASTER_JSON, SAC_MASTER_JSON), furnished=furnished,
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
        "source_csv_sha256": _sources_hash(month_dirs, sales),
        "gstr1_json_file": json_file,
        "gstr1_json_sha256": sha256_file(json_path),
        "totals": totals,
        "operator": operator,
        "months": [month for month, _ in month_dirs],
        "iff_files": [path.name for path in iff_furnished.iff_files(month_dirs)] if quarterly and not nil else [],
        "confirmed_standard_supplies_only": True,  # the operator confirmed there are no supplies this tool cannot handle
        "missing_numbers_confirmed_cancelled": [
            {"doc_num": gap.doc_num, "series": gap.series, "first": gap.first, "last": gap.last, "missing": list(gap.missing)}
            for gap in state.gaps
        ] if gaps_confirmed else [],
    })
    manifest = {"client_gstin": state.gstin, "period": period, "snapshots": snapshots}
    (snap_dir / MANIFEST_FILE).write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    audit("gstr1 frozen", client=state.code, period=period, version=version, nil=nil, file=json_file, operator=operator or "-")


def _check_quarters(period: str) -> None:
    """Quarterly filers are prepared in a quarter-end month from three months of sales: check the earlier two months
    too, so that their approved bills are in the sales files."""
    if periods.is_quarter_end(period) and any(periods.is_quarterly(row.get("filing_frequency", "")) for row in _read_master()):
        for earlier in periods.quarter_months(period)[:-1]:
            hygiene.run_hygiene_for_period(earlier, approved_only=True)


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
    _check_quarters(period)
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
            frequency = row.get("filing_frequency", "").strip() or "Monthly"
            for _, folder in _month_dirs(code, gstin, period, frequency):  # a note may be in any month of the quarter
                note_origin.record_answers(folder, answers)
    audit("gstr1 note answers", client=code, period=period, answers=len(answers))
    hygiene.run_hygiene_for_period(period, approved_only=True)
    _check_quarters(period)
    return gstr1_overview(period)


def import_iff(period: str, client_code: str, source: Path) -> Gstr1Overview:
    """Import the IFF file a quarterly client filed in month 1 or 2, so that its invoices and notes are left out of the
    quarter's GSTR-1 (they were furnished already). Raises ValueError when the file does not fit the client or quarter."""
    if not periods.is_period(period):
        raise ValueError(f"'{period}' is not a period: use MM-YYYY, for example 11-2026.")
    code = client_code.strip().upper()
    for row in _read_master():
        gstin = row.get("gstin", "").strip().upper()
        if row.get("client_code", "").strip().upper() != code or not gstin:
            continue
        frequency = row.get("filing_frequency", "").strip() or "Monthly"
        if not periods.is_quarterly(frequency):
            raise ValueError(f"{code} is not a quarterly filer, so it has no IFF.")
        if not periods.is_quarter_end(period):
            raise ValueError("Import the IFF file while preparing the last month of the quarter (March, June, September or December).")
        iff_furnished.import_iff(source, gstin, _month_dirs(code, gstin, period, frequency))
        audit("iff imported", client=code, period=period, file=source.name)
        return gstr1_overview(period)
    raise ValueError(f"Client {code} was not found in the master data.")