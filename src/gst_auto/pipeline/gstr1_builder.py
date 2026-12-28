import csv
import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Collection
from datetime import datetime
from pathlib import Path
from typing import Any, TypedDict

import pandas as pd

from gst_auto.core import data_paths, periods
from gst_auto.core.periods import financial_year
from gst_auto.core.workspace import CLIENTS_DIR
from gst_auto.models import Gstr1Client, Gstr1Overview
from gst_auto.pipeline import bill_review, exception_review, hygiene

BASE_DIR = CLIENTS_DIR
MASTER_CSV = data_paths.data_file("client_master.csv")
B2CL_THRESHOLD = 100000.0  # ₹1,00,000 threshold for Inter-State B2CL

STANDARD_RATES = [0.0, 0.25, 3.0, 5.0, 12.0, 18.0, 28.0, 40.0]

EMPTY_SALES_COLUMNS = [
    "record_hash", "client_gstin", "return_period", "supply_direction",
    "voucher_type", "invoice_no", "invoice_date", "counterparty_gstin",
    "pos_state_code", "hsn_sac", "taxable_value", "cgst", "sgst",
    "igst", "cess", "grand_total", "source_file"
]


class ItemDet(TypedDict):
    rt: float
    txval: float
    iamt: float
    camt: float
    samt: float
    csamt: float


class ItemDetail(TypedDict):
    num: int
    itm_det: ItemDet


class B2BInvoice(TypedDict):
    inum: str
    idt: str
    val: float
    pos: str
    rchrg: str
    inv_typ: str
    itms: list[ItemDetail]


class B2BEntry(TypedDict):
    ctin: str
    inv: list[B2BInvoice]


class B2CLInvoice(TypedDict):
    inum: str
    idt: str
    val: float
    itms: list[ItemDetail]


class B2CLEntry(TypedDict):
    pos: str
    inv: list[B2CLInvoice]


class B2CSRow(TypedDict):
    sply_ty: str
    pos: str
    typ: str
    rt: float
    txval: float
    iamt: float
    camt: float
    samt: float
    csamt: float


class CdnrNote(TypedDict):
    nt_num: str
    nt_dt: str
    ntty: str
    val: float
    pos: str
    rchrg: str
    inv_typ: str
    itms: list[ItemDetail]


class CdnrEntry(TypedDict):
    ctin: str
    nt: list[CdnrNote]


class CdnurRow(TypedDict):
    typ: str
    nt_num: str
    nt_dt: str
    ntty: str
    val: float
    pos: str
    itms: list[ItemDetail]


class HsnRow(TypedDict):
    num: int
    hsn_sc: str
    uqc: str
    qty: int
    rt: float
    txval: float
    iamt: float
    camt: float
    samt: float
    csamt: float


DocRange = TypedDict("DocRange", {"num": int, "from": str, "to": str, "totnum": int, "cancel": int, "net_issue": int})


class DocDetail(TypedDict):
    doc_num: int
    docs: list[DocRange]


class HsnSection(TypedDict):
    data: list[HsnRow]


class DocIssueSection(TypedDict):
    doc_det: list[DocDetail]


class Gstr1Payload(TypedDict):
    gstin: str
    fp: str
    version: str
    hash: str
    b2b: list[B2BEntry]
    b2cl: list[B2CLEntry]
    b2cs: list[B2CSRow]
    cdnr: list[CdnrEntry]
    cdnur: list[CdnurRow]
    hsn: HsnSection
    doc_issue: DocIssueSection


class Gstr1Totals(TypedDict):
    nil_return: bool
    nil_source: str
    b2b_invoices: int
    b2cl_invoices: int
    b2cs_buckets: int
    cdnr_notes: int
    hsn_rows: int
    net_taxable: float
    net_igst: float
    net_cgst: float
    net_sgst: float
    net_cess: float


def _new_tax_bucket() -> dict[str, float]:
    return {"txval": 0.0, "iamt": 0.0, "camt": 0.0, "samt": 0.0, "csamt": 0.0}

def snap_gst_rate(taxable: float, cgst: float, sgst: float, igst: float) -> float:
    if taxable <= 0:
        return 0.0
    raw_rate = ((cgst + sgst + igst) / taxable) * 100.0
    closest = min(STANDARD_RATES, key=lambda r: abs(r - raw_rate))
    return closest if abs(closest - raw_rate) <= 0.5 else round(raw_rate, 2)

def format_gstn_date(iso_date: str) -> str:
    """Converts YYYY-MM-DD to DD-MM-YYYY required by GSTN GSTR-1 JSON."""
    dt = datetime.strptime(str(iso_date).strip(), "%Y-%m-%d")
    return dt.strftime("%d-%m-%Y")

def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()

def build_gstr1_payload(client_gstin: str, period: str, df: pd.DataFrame, nil_source: str = "") -> tuple[Gstr1Payload, Gstr1Totals]:
    fp = period.replace("-", "")  # MMYYYY format for GSTN JSON
    client_state = client_gstin[:2]

    b2b_map: defaultdict[str, defaultdict[tuple[str, str, float, str], list[ItemDetail]]] = defaultdict(lambda: defaultdict(list))
    b2cl_map: defaultdict[str, defaultdict[tuple[str, str, float], list[ItemDetail]]] = defaultdict(lambda: defaultdict(list))
    b2cs_map: defaultdict[tuple[str, str, float], dict[str, float]] = defaultdict(_new_tax_bucket)
    cdnr_map: defaultdict[str, defaultdict[tuple[str, str, str, float, str], list[ItemDetail]]] = defaultdict(lambda: defaultdict(list))
    cdnur_list: list[CdnurRow] = []
    hsn_map: defaultdict[tuple[str, float], dict[str, float]] = defaultdict(_new_tax_bucket)
    doc_tracker: defaultdict[str, list[str]] = defaultdict(list)

    for _, r in df.iterrows():
        vtype = str(r["voucher_type"]).strip().upper()
        inv_no = str(r["invoice_no"]).strip()
        inv_dt_gstn = format_gstn_date(r["invoice_date"])
        cp_gstin = str(r.get("counterparty_gstin", "")).strip().upper()
        if cp_gstin == "NAN":
            cp_gstin = ""
        pos = str(r["pos_state_code"]).strip().zfill(2)
        hsn = re.sub(r"\D", "", str(r["hsn_sac"]).strip())

        txval = round(float(r["taxable_value"]), 2)
        camt = round(float(r["cgst"]), 2)
        samt = round(float(r["sgst"]), 2)
        iamt = round(float(r["igst"]), 2)
        csamt = round(float(r["cess"]), 2)
        val = round(float(r["grand_total"]) if float(r["grand_total"]) > 0 else (txval + camt + samt + iamt + csamt), 2)
        rt = snap_gst_rate(txval, camt, samt, iamt)

        is_inter = pos != client_state
        sply_ty = "INTER" if is_inter else "INTRA"
        sign = -1.0 if vtype == "CRN" else 1.0

        doc_tracker[vtype].append(inv_no)

        hsn_key = (hsn, rt)
        hsn_map[hsn_key]["txval"] += sign * txval
        hsn_map[hsn_key]["iamt"] += sign * iamt
        hsn_map[hsn_key]["camt"] += sign * camt
        hsn_map[hsn_key]["samt"] += sign * samt
        hsn_map[hsn_key]["csamt"] += sign * csamt

        item_detail: ItemDetail = {
            "num": 1,
            "itm_det": {
                "rt": rt,
                "txval": txval,
                "iamt": iamt,
                "camt": camt,
                "samt": samt,
                "csamt": csamt,
            },
        }

        if cp_gstin:
            if vtype == "INV":
                b2b_map[cp_gstin][(inv_no, inv_dt_gstn, val, pos)].append(item_detail)
            elif vtype in {"CRN", "DBN"}:
                ntty = "C" if vtype == "CRN" else "D"
                cdnr_map[cp_gstin][(inv_no, inv_dt_gstn, ntty, val, pos)].append(item_detail)
        else:
            if vtype == "INV":
                if is_inter and val > B2CL_THRESHOLD:
                    b2cl_map[pos][(inv_no, inv_dt_gstn, val)].append(item_detail)
                else:
                    b2cs_key = (sply_ty, pos, rt)
                    b2cs_map[b2cs_key]["txval"] += txval
                    b2cs_map[b2cs_key]["iamt"] += iamt
                    b2cs_map[b2cs_key]["camt"] += camt
                    b2cs_map[b2cs_key]["samt"] += samt
                    b2cs_map[b2cs_key]["csamt"] += csamt
            elif vtype in {"CRN", "DBN"}:
                if is_inter and val > B2CL_THRESHOLD:
                    ntty = "C" if vtype == "CRN" else "D"
                    cdnur_list.append({
                        "typ": "B2CL",
                        "nt_num": inv_no,
                        "nt_dt": inv_dt_gstn,
                        "ntty": ntty,
                        "val": val,
                        "pos": pos,
                        "itms": [item_detail],
                    })
                else:
                    b2cs_key = (sply_ty, pos, rt)
                    b2cs_map[b2cs_key]["txval"] += sign * txval
                    b2cs_map[b2cs_key]["iamt"] += sign * iamt
                    b2cs_map[b2cs_key]["camt"] += sign * camt
                    b2cs_map[b2cs_key]["samt"] += sign * samt
                    b2cs_map[b2cs_key]["csamt"] += sign * csamt

    b2b_json: list[B2BEntry] = []
    for ctin, invs in sorted(b2b_map.items()):
        inv_entries: list[B2BInvoice] = []
        for (inum, idt, val, pos), items in invs.items():
            for idx, itm in enumerate(items, start=1):
                itm["num"] = idx
            inv_entries.append({
                "inum": inum,
                "idt": idt,
                "val": round(val, 2),
                "pos": pos,
                "rchrg": "N",
                "inv_typ": "R",
                "itms": items,
            })
        b2b_json.append({"ctin": ctin, "inv": inv_entries})

    b2cl_json: list[B2CLEntry] = []
    for pos, cl_invs in sorted(b2cl_map.items()):
        cl_entries: list[B2CLInvoice] = []
        for (inum, idt, val), items in cl_invs.items():
            for idx, itm in enumerate(items, start=1):
                itm["num"] = idx
            cl_entries.append({"inum": inum, "idt": idt, "val": round(val, 2), "itms": items})
        b2cl_json.append({"pos": pos, "inv": cl_entries})

    b2cs_json: list[B2CSRow] = []
    for (sply_ty, pos, rt), agg in sorted(b2cs_map.items()):
        b2cs_json.append({
            "sply_ty": sply_ty,
            "pos": pos,
            "typ": "OE",
            "rt": rt,
            "txval": round(agg["txval"], 2),
            "iamt": round(agg["iamt"], 2),
            "camt": round(agg["camt"], 2),
            "samt": round(agg["samt"], 2),
            "csamt": round(agg["csamt"], 2),
        })

    cdnr_json: list[CdnrEntry] = []
    for ctin, notes in sorted(cdnr_map.items()):
        nt_entries: list[CdnrNote] = []
        for (nt_num, nt_dt, ntty, val, pos), items in notes.items():
            for idx, itm in enumerate(items, start=1):
                itm["num"] = idx
            nt_entries.append({
                "nt_num": nt_num,
                "nt_dt": nt_dt,
                "ntty": ntty,
                "val": round(val, 2),
                "pos": pos,
                "rchrg": "N",
                "inv_typ": "R",
                "itms": items,
            })
        cdnr_json.append({"ctin": ctin, "nt": nt_entries})

    hsn_data: list[HsnRow] = []
    for idx, ((hsn_code, rt), agg) in enumerate(sorted(hsn_map.items()), start=1):
        hsn_data.append({
            "num": idx,
            "hsn_sc": hsn_code,
            "uqc": "OTH",
            "qty": 0,
            "rt": rt,
            "txval": round(agg["txval"], 2),
            "iamt": round(agg["iamt"], 2),
            "camt": round(agg["camt"], 2),
            "samt": round(agg["samt"], 2),
            "csamt": round(agg["csamt"], 2),
        })

    doc_det: list[DocDetail] = []
    doc_num_map = {"INV": 1, "DBN": 4, "CRN": 5}
    for vtype, serials in sorted(doc_tracker.items()):
        sorted_s = sorted(serials)
        doc_det.append({
            "doc_num": doc_num_map.get(vtype, 1),
            "docs": [{
                "num": 1,
                "from": sorted_s[0],
                "to": sorted_s[-1],
                "totnum": len(sorted_s),
                "cancel": 0,
                "net_issue": len(sorted_s),
            }],
        })

    payload: Gstr1Payload = {
        "gstin": client_gstin,
        "fp": fp,
        "version": "GST3.1.6",
        "hash": "hash",
        "b2b": b2b_json,
        "b2cl": b2cl_json,
        "b2cs": b2cs_json,
        "cdnr": cdnr_json,
        "cdnur": cdnur_list,
        "hsn": {"data": hsn_data},
        "doc_issue": {"doc_det": doc_det},
    }

    is_nil = df.empty
    totals: Gstr1Totals = {
        "nil_return": is_nil,
        "nil_source": nil_source if is_nil else "",
        "b2b_invoices": sum(len(x["inv"]) for x in b2b_json),
        "b2cl_invoices": sum(len(x["inv"]) for x in b2cl_json),
        "b2cs_buckets": len(b2cs_json),
        "cdnr_notes": sum(len(x["nt"]) for x in cdnr_json),
        "hsn_rows": len(hsn_data),
        "net_taxable": round(sum(x["txval"] for x in hsn_data), 2),
        "net_igst": round(sum(x["iamt"] for x in hsn_data), 2),
        "net_cgst": round(sum(x["camt"] for x in hsn_data), 2),
        "net_sgst": round(sum(x["samt"] for x in hsn_data), 2),
        "net_cess": round(sum(x["csamt"] for x in hsn_data), 2),
    }
    return payload, totals

def write_review_excel(xlsx_path: Path, sales_df: pd.DataFrame, payload: Gstr1Payload, totals: Gstr1Totals) -> None:
    with pd.ExcelWriter(xlsx_path, engine="openpyxl") as writer:
        pd.DataFrame([totals]).to_excel(writer, sheet_name="Executive_Summary", index=False)
        if not sales_df.empty:
            sales_df.to_excel(writer, sheet_name="All_Sales_Vouchers", index=False)
        if payload["b2cs"]:
            pd.DataFrame(payload["b2cs"]).to_excel(writer, sheet_name="Table7_B2CS", index=False)
        if payload["hsn"]["data"]:
            pd.DataFrame(payload["hsn"]["data"]).to_excel(writer, sheet_name="Table12_HSN", index=False)

# ---------- preparing the returns for the screen ----------
READY = "READY"  # the approved sales can be frozen as this period's GSTR-1
FROZEN = "FROZEN"  # a snapshot is frozen and the sales have not changed since
CHANGED = "CHANGED"  # the sales changed after the snapshot was frozen: freeze a new version
BLOCKED = "BLOCKED"  # held bills, GST errors or an unreadable sales file come first
NO_SALES = "NO_SALES"  # no approved sales: only a nil return is possible, and only on the operator's say-so
QUARTERLY = "QUARTERLY"  # a quarterly filer files one GSTR-1 for three months, which is not supported yet
STATUS_ORDER = (BLOCKED, CHANGED, NO_SALES, READY, QUARTERLY, FROZEN)  # what needs the operator first

SNAPSHOT_DIR = "04_GSTR1_Snapshot"
MANIFEST_FILE = "snapshot_manifest.json"
SALES_FILE = "sales_hygiene_passed.csv"
SALES_DTYPES = {"pos_state_code": str, "hsn_sac": str, "counterparty_gstin": str}
NO_SALES_HASH = hashlib.sha256(b"no sales").hexdigest()  # the fingerprint of "no sales", whatever the file holds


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
    try:
        _, totals = build_gstr1_payload(gstin, period, sales)
    except (ValueError, KeyError) as exc:  # a sales file that was edited by hand or is not the usual one
        problem = f"{type(exc).__name__}: {exc}"
    held = exception_review.count_open_for(period_dir)
    flagged = _csv_rows(period_dir / "03_Exceptions" / "hygiene_exceptions.csv")

    if periods.is_quarterly(frequency):
        status = QUARTERLY
    elif latest is not None and latest.get("source_csv_sha256") == _source_hash(sales_csv, sales):
        status = FROZEN
    elif held or flagged or problem:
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
        review_file=_review_file(json_file),
    )


def gstr1_overview(period: str) -> Gstr1Overview:
    """Where each client's GSTR-1 stands for the period. Only reads; the clients needing attention come first."""
    if not periods.is_period(period):
        raise ValueError(f"'{period}' is not a period: use MM-YYYY, for example 11-2026.")
    states = [state for row in _read_master() if (state := _client_state(row, period)) is not None]
    states.sort(key=lambda state: (STATUS_ORDER.index(state.status), state.code))
    return Gstr1Overview(period, financial_year(period), states)


def _freeze(state: Gstr1Client, period: str, operator: str, *, nil: bool) -> None:
    """Write the JSON and the review workbook for the client and record them as the next snapshot version."""
    snap_dir = state.folder
    snap_dir.mkdir(parents=True, exist_ok=True)
    sales_csv = snap_dir.parent / "02_Processed" / SALES_FILE
    sales = pd.DataFrame(columns=EMPTY_SALES_COLUMNS) if nil else _sales_frame(sales_csv)
    nil_source = "NIL_CONFIRMED_BY_OPERATOR" if nil else ""

    snapshots = _snapshots(snap_dir)
    version = len(snapshots) + 1
    payload, totals = build_gstr1_payload(state.gstin, period, sales, nil_source=nil_source)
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
    })
    manifest = {"client_gstin": state.gstin, "period": period, "snapshots": snapshots}
    (snap_dir / MANIFEST_FILE).write_text(json.dumps(manifest, indent=2), encoding="utf-8")


def prepare_gstr1(
    period: str,
    *,
    freeze_codes: Collection[str] = (),
    nil_codes: Collection[str] = (),
    operator: str = "",
    confirmed: bool = False,
) -> Gstr1Overview:
    """Check the approved bills for GST errors, then freeze GSTR-1 for the chosen clients.

    `freeze_codes` are clients whose approved sales are ready (or changed since an earlier freeze); `nil_codes` are
    clients with no approved sales whose nil return the operator has decided to create. Clients whose state does
    not allow it (held bills, GST errors, a quarterly filer) are left alone and say why in the result.
    `confirmed` must be true: the operator confirms that the period has none of the supplies this tool cannot
    handle (exports, SEZ, nil-rated or exempt, reverse charge, advances, amendments).
    """
    if not periods.is_period(period):
        raise ValueError(f"'{period}' is not a period: use MM-YYYY, for example 11-2026.")
    freeze = {code.strip().upper() for code in freeze_codes}
    nil = {code.strip().upper() for code in nil_codes}
    if (freeze or nil) and not confirmed:
        raise ValueError(
            "Confirm first that the period has none of: exports, SEZ supplies, nil-rated or exempt supplies, "
            "reverse charge, advances or amendments. This tool cannot include them."
        )
    hygiene.run_hygiene_for_period(period, approved_only=True)  # makes the sales file from the approved bills only
    for state in gstr1_overview(period).clients:
        if state.code in freeze and state.status in {READY, CHANGED}:
            _freeze(state, period, operator, nil=False)
        elif state.code in nil and state.status == NO_SALES:
            _freeze(state, period, operator, nil=True)
    return gstr1_overview(period)
