import csv
import hashlib
import json
import re
import sys
from collections import defaultdict
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any, TypedDict

import pandas as pd

from gst_auto.core import data_paths, report_paths
from gst_auto.core.exceptions_util import clear_stage_issue, record_stage_issue
from gst_auto.core.log_config import setup_logging
from gst_auto.core.workspace import CLIENTS_DIR

BASE_DIR = CLIENTS_DIR
MASTER_CSV = data_paths.data_file("client_master.csv")
FINANCIAL_YEAR = "2026-27"
DEFAULT_PERIOD = "11-2026"
B2CL_THRESHOLD = 100000.0  # ₹1,00,000 threshold for Inter-State B2CL
GSTR1_ISSUE = "gstr1_issue"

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


class ConsolidatedRow(TypedDict):
    client_code: str
    legal_name: str
    gstin: str
    filing_frequency: str
    period: str
    status: str
    nil_return: bool
    b2b_invoices: int
    b2cl_invoices: int
    b2cs_buckets: int
    cdnr_notes: int
    net_taxable: float
    igst: float
    cgst: float
    sgst: float
    cess: float
    total_tax_liability: float
    snapshot_json_file: str
    snapshot_sha256: str


class TerminalRow(TypedDict):
    Code: str
    Client: str
    Taxable: float
    Total_Tax: float
    Status: str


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

def make_consolidated_row(
    code: str,
    name: str,
    gstin: str,
    freq: str,
    period: str,
    status: str,
    totals: Mapping[str, Any] | None = None,
    json_file: str = "",
    json_sha256: str = "",
) -> ConsolidatedRow:
    t: Mapping[str, Any] = totals or {}
    igst = round(float(t.get("net_igst", 0.0)), 2)
    cgst = round(float(t.get("net_cgst", 0.0)), 2)
    sgst = round(float(t.get("net_sgst", 0.0)), 2)
    cess = round(float(t.get("net_cess", 0.0)), 2)
    return {
        "client_code": code,
        "legal_name": name,
        "gstin": gstin,
        "filing_frequency": freq,
        "period": period,
        "status": status,
        "nil_return": bool(t.get("nil_return", False)),
        "b2b_invoices": int(t.get("b2b_invoices", 0)),
        "b2cl_invoices": int(t.get("b2cl_invoices", 0)),
        "b2cs_buckets": int(t.get("b2cs_buckets", 0)),
        "cdnr_notes": int(t.get("cdnr_notes", 0)),
        "net_taxable": round(float(t.get("net_taxable", 0.0)), 2),
        "igst": igst,
        "cgst": cgst,
        "sgst": sgst,
        "cess": cess,
        "total_tax_liability": round(igst + cgst + sgst + cess, 2),
        "snapshot_json_file": json_file,
        "snapshot_sha256": json_sha256,
    }

def build_all_gstr1(
    period: str = DEFAULT_PERIOD,
    force_unreviewed: bool = False,
    refreeze: bool = False,
    create_nil_for_missing: bool = False,
) -> None:
    if not MASTER_CSV.exists():
        raise FileNotFoundError(f"Missing {MASTER_CSV}. Ensure client_master.csv exists.")

    fp = period.replace("-", "")
    terminal_rows: list[TerminalRow] = []
    consolidated_rows: list[ConsolidatedRow] = []

    with open(MASTER_CSV, encoding="utf-8-sig") as f:
        clients = list(csv.DictReader(f))

    for client in clients:
        code = client.get("client_code", "").strip().upper()
        name = client.get("legal_name", "").strip()
        gstin = client.get("gstin", "").strip().upper()
        freq = client.get("filing_frequency", "Monthly").strip()

        period_dir = BASE_DIR / f"{code}_{gstin}" / FINANCIAL_YEAR / period
        proc_dir = period_dir / "02_Processed"
        exc_dir = period_dir / "03_Exceptions"
        snap_dir = period_dir / "04_GSTR1_Snapshot"

        sales_csv = proc_dir / "sales_hygiene_passed.csv"
        blocking_files = [n for n in ("intake_exceptions.csv", "hygiene_exceptions.csv") if (exc_dir / n).exists()]
        has_exceptions = bool(blocking_files)

        if has_exceptions and not force_unreviewed:
            status = "BLOCKED_EXCEPTIONS"
            record_stage_issue(exc_dir, GSTR1_ISSUE, status, {"unresolved_exception_files": blocking_files})
            terminal_rows.append({"Code": code, "Client": name[:20], "Taxable": 0.0, "Total_Tax": 0.0, "Status": status})
            consolidated_rows.append(make_consolidated_row(code, name, gstin, freq, period, status))
            continue

        nil_source = ""
        if not sales_csv.exists():
            if not create_nil_for_missing:
                status = "NO_SALES_CSV"
                record_stage_issue(exc_dir, GSTR1_ISSUE, status, {"missing_file": str(sales_csv)})
                terminal_rows.append({"Code": code, "Client": name[:20], "Taxable": 0.0, "Total_Tax": 0.0, "Status": status})
                consolidated_rows.append(make_consolidated_row(code, name, gstin, freq, period, status))
                continue
            proc_dir.mkdir(parents=True, exist_ok=True)
            pd.DataFrame(columns=EMPTY_SALES_COLUMNS).to_csv(sales_csv, index=False)
            nil_source = "NO_UPLOAD_CONFIRMED_NIL"

        sales_df = pd.read_csv(sales_csv, dtype={"pos_state_code": str, "hsn_sac": str, "counterparty_gstin": str})
        is_nil_outward = sales_df.empty
        if is_nil_outward and not nil_source:
            nil_source = "ZERO_SALES_VOUCHERS"

        snap_dir.mkdir(parents=True, exist_ok=True)
        source_hash = sha256_file(sales_csv)
        manifest_path = snap_dir / "snapshot_manifest.json"

        if manifest_path.exists() and not refreeze:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            latest = manifest["snapshots"][-1]
            nil_tag = "_NIL" if latest["totals"].get("nil_return") else ""
            status = f"FROZEN{nil_tag}_UNCHANGED" if latest["source_csv_sha256"] == source_hash else "DRIFT_DETECTED(use --refreeze)"
            if status.startswith("DRIFT"):
                record_stage_issue(exc_dir, GSTR1_ISSUE, "DRIFT_DETECTED", {
                    "frozen_source_sha256": latest["source_csv_sha256"],
                    "current_source_sha256": source_hash,
                    "action": "Review sales_hygiene_passed.csv changes, then rerun with --refreeze",
                })
            else:
                clear_stage_issue(exc_dir, GSTR1_ISSUE)
            row_obj = make_consolidated_row(
                code,
                name,
                gstin,
                freq,
                period,
                status,
                totals=latest["totals"],
                json_file=latest.get("gstr1_json_file", ""),
                json_sha256=latest.get("gstr1_json_sha256", ""),
            )
            terminal_rows.append({
                "Code": code,
                "Client": name[:20],
                "Taxable": row_obj["net_taxable"],
                "Total_Tax": row_obj["total_tax_liability"],
                "Status": status,
            })
            consolidated_rows.append(row_obj)
            continue

        version_num = 1
        existing_snapshots: list[dict[str, Any]] = []
        if manifest_path.exists():
            existing_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            existing_snapshots = existing_manifest.get("snapshots", [])
            version_num = len(existing_snapshots) + 1

        payload, totals = build_gstr1_payload(gstin, period, sales_df, nil_source=nil_source)

        nil_suffix = "_NIL" if is_nil_outward else ""
        json_filename = f"GSTR1_{gstin}_{fp}{nil_suffix}_v{version_num}.json"
        xlsx_filename = f"GSTR1_Review_{gstin}_{fp}{nil_suffix}_v{version_num}.xlsx"
        json_path = snap_dir / json_filename
        xlsx_path = snap_dir / xlsx_filename

        json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        write_review_excel(xlsx_path, sales_df, payload, totals)

        json_hash = sha256_file(json_path)
        existing_snapshots.append({
            "version": version_num,
            "frozen_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "source_csv_sha256": source_hash,
            "gstr1_json_file": json_filename,
            "gstr1_json_sha256": json_hash,
            "totals": totals,
        })
        manifest_path.write_text(json.dumps({"client_gstin": gstin, "period": period, "snapshots": existing_snapshots}, indent=2), encoding="utf-8")

        status_label = f"FROZEN_NIL_v{version_num}" if is_nil_outward else f"FROZEN_v{version_num}"
        clear_stage_issue(exc_dir, GSTR1_ISSUE)
        row_obj = make_consolidated_row(
            code,
            name,
            gstin,
            freq,
            period,
            status_label,
            totals=totals,
            json_file=json_filename,
            json_sha256=json_hash,
        )
        terminal_rows.append({
            "Code": code,
            "Client": name[:20],
            "Taxable": row_obj["net_taxable"],
            "Total_Tax": row_obj["total_tax_liability"],
            "Status": status_label,
        })
        consolidated_rows.append(row_obj)

    print(f"\n=== STEP 4-5 GSTR-1 BUILD & SNAPSHOT FREEZE | Period: {period} ===\n")
    print(pd.DataFrame(terminal_rows).to_string(index=False))

    consolidated_df = pd.DataFrame(consolidated_rows)
    summary_csv_path = report_paths.period_report(period, report_paths.GSTR1, f"gstr1_consolidated_summary_{period}.csv")
    consolidated_df.to_csv(summary_csv_path, index=False)

    grand_taxable = round(consolidated_df["net_taxable"].sum(), 2)
    grand_tax = round(consolidated_df["total_tax_liability"].sum(), 2)
    print(f"\n[Practice Totals] Net Taxable: Rs. {grand_taxable:,.2f} | Total GSTR-1 Tax: Rs. {grand_tax:,.2f}")
    print(f"[Saved] Consolidated 20-client summary exported to: {summary_csv_path}\n")

def main() -> None:
    setup_logging()
    target_period = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("--") else DEFAULT_PERIOD
    force_flag = "--force" in sys.argv
    refreeze_flag = "--refreeze" in sys.argv
    create_nil_flag = "--create-nil-for-missing" in sys.argv
    build_all_gstr1(
        target_period,
        force_unreviewed=force_flag,
        refreeze=refreeze_flag,
        create_nil_for_missing=create_nil_flag,
    )


if __name__ == "__main__":
    main()
