import csv
import json
import logging
import re
import sys
from pathlib import Path
from typing import Any, TypedDict

import pandas as pd

from gst_auto.core import app_settings, data_paths, report_paths
from gst_auto.core.exceptions_util import clear_report_csv, clear_stage_issue, record_stage_issue
from gst_auto.core.log_config import setup_logging
from gst_auto.core.periods import financial_year
from gst_auto.core.workspace import CLIENTS_DIR

BASE_DIR = CLIENTS_DIR
logger = logging.getLogger(__name__)
MASTER_CSV = data_paths.data_file("client_master.csv")
GSTR2B_ISSUE = "gstr2b_recon_issue"


class Gstr2bRow(TypedDict):
    voucher_type: str
    supplier_gstin: str
    supplier_name: str
    invoice_no: str
    invoice_date: str
    taxable_2b: float
    igst_2b: float
    cgst_2b: float
    sgst_2b: float
    cess_2b: float
    total_tax_2b: float
    grand_total_2b: float
    itc_avail_2b: str
    ineligible_reason: str


class ReconRow(TypedDict):
    supplier_gstin: str
    supplier_name: str
    invoice_no: str
    invoice_date: str
    recon_status: str
    ims_action: str
    taxable_books: float
    taxable_2b: float
    tax_books: float
    tax_2b: float
    tax_diff_books_minus_2b: float
    claimable_itc_3b: float
    igst_claimable: float
    cgst_claimable: float
    sgst_claimable: float
    cess_claimable: float


class Consolidated2bRow(TypedDict):
    client_code: str
    legal_name: str
    gstin: str
    filing_frequency: str
    period: str
    status: str
    books_itc: float
    gstr2b_itc: float
    eligible_3b_itc: float
    held_itc_at_risk: float
    igst_claimable: float
    cgst_claimable: float
    sgst_claimable: float
    cess_claimable: float
    matched_invoices: int
    in_books_not_in_2b: int
    value_tax_mismatches: int
    in_2b_not_in_books: int


class DashboardRow(TypedDict):
    Code: str
    Client: str
    Books_ITC: float
    GSTR2B_ITC: float
    Eligible_3B: float
    Held_ITC: float
    Status: str

def normalize_inv_key(inv_no: str) -> str:
    """Strips punctuation/spaces and leading zeros on trailing digits for resilient matching."""
    cleaned = re.sub(r"[^A-Z0-9]", "", str(inv_no).upper().strip())
    cleaned = re.sub(r"([A-Z]+)0+([1-9][0-9]*)$", r"\1\2", cleaned)
    return cleaned

def parse_gstr2b_json(json_path: Path) -> pd.DataFrame:
    """Parses official GSTN GSTR-2B JSON (data.docdata.b2b and cdnr)."""
    raw = json.loads(json_path.read_text(encoding="utf-8-sig"))
    docdata = raw.get("data", raw).get("docdata", {})
    rows: list[Gstr2bRow] = []

    for supplier in docdata.get("b2b", []):
        ctin = str(supplier.get("ctin", "")).strip().upper()
        trdnm = str(supplier.get("trdnm", "")).strip()
        for inv in supplier.get("inv", []):
            inum = str(inv.get("inum", "")).strip()
            idt = str(inv.get("dt", "")).strip()
            val = float(inv.get("val", 0.0))
            itc_avail = str(inv.get("itcavl", "Y")).strip().upper()
            rsn = str(inv.get("rsn", "")).strip()

            txval = sum(float(i.get("txval", 0.0)) for i in inv.get("items", [])) or float(inv.get("txval", 0.0))
            igst = sum(float(i.get("igst", 0.0)) for i in inv.get("items", [])) or float(inv.get("igst", 0.0))
            cgst = sum(float(i.get("cgst", 0.0)) for i in inv.get("items", [])) or float(inv.get("cgst", 0.0))
            sgst = sum(float(i.get("sgst", 0.0)) for i in inv.get("items", [])) or float(inv.get("sgst", 0.0))
            cess = sum(float(i.get("cess", 0.0)) for i in inv.get("items", [])) or float(inv.get("cess", 0.0))

            rows.append({
                "voucher_type": "INV",
                "supplier_gstin": ctin,
                "supplier_name": trdnm,
                "invoice_no": inum,
                "invoice_date": idt,
                "taxable_2b": round(txval, 2),
                "igst_2b": round(igst, 2),
                "cgst_2b": round(cgst, 2),
                "sgst_2b": round(sgst, 2),
                "cess_2b": round(cess, 2),
                "total_tax_2b": round(igst + cgst + sgst + cess, 2),
                "grand_total_2b": round(val, 2),
                "itc_avail_2b": itc_avail,
                "ineligible_reason": rsn,
            })

    for supplier in docdata.get("cdnr", []):
        ctin = str(supplier.get("ctin", "")).strip().upper()
        trdnm = str(supplier.get("trdnm", "")).strip()
        for nt in supplier.get("nt", []):
            nt_num = str(nt.get("ntnum", "")).strip()
            nt_dt = str(nt.get("dt", "")).strip()
            nt_typ = str(nt.get("typ", "C")).strip().upper()
            sign = -1.0 if nt_typ == "C" else 1.0
            val = sign * float(nt.get("val", 0.0))
            itc_avail = str(nt.get("itcavl", "Y")).strip().upper()

            txval = sign * (sum(float(i.get("txval", 0.0)) for i in nt.get("items", [])) or float(nt.get("txval", 0.0)))
            igst = sign * (sum(float(i.get("igst", 0.0)) for i in nt.get("items", [])) or float(nt.get("igst", 0.0)))
            cgst = sign * (sum(float(i.get("cgst", 0.0)) for i in nt.get("items", [])) or float(nt.get("cgst", 0.0)))
            sgst = sign * (sum(float(i.get("sgst", 0.0)) for i in nt.get("items", [])) or float(nt.get("sgst", 0.0)))
            cess = sign * (sum(float(i.get("cess", 0.0)) for i in nt.get("items", [])) or float(nt.get("cess", 0.0)))

            rows.append({
                "voucher_type": "CRN" if nt_typ == "C" else "DBN",
                "supplier_gstin": ctin,
                "supplier_name": trdnm,
                "invoice_no": nt_num,
                "invoice_date": nt_dt,
                "taxable_2b": round(txval, 2),
                "igst_2b": round(igst, 2),
                "cgst_2b": round(cgst, 2),
                "sgst_2b": round(sgst, 2),
                "cess_2b": round(cess, 2),
                "total_tax_2b": round(igst + cgst + sgst + cess, 2),
                "grand_total_2b": round(val, 2),
                "itc_avail_2b": itc_avail,
                "ineligible_reason": str(nt.get("rsn", "")).strip(),
            })

    return pd.DataFrame(rows)

def parse_gstr2b_excel(xlsx_path: Path) -> pd.DataFrame:
    """Parses portal-downloaded GSTR-2B Excel ('B2B' sheet)."""
    xl = pd.ExcelFile(xlsx_path)
    sheet = next((s for s in xl.sheet_names if "b2b" in str(s).lower()), xl.sheet_names[0])
    df = pd.read_excel(xlsx_path, sheet_name=sheet)
    df.columns = [str(c).strip().lower() for c in df.columns]

    col_map = {
        "gstin of supplier": "supplier_gstin",
        "trade/legal name": "supplier_name",
        "invoice number": "invoice_no",
        "invoice date": "invoice_date",
        "taxable value (₹)": "taxable_2b",
        "taxable value": "taxable_2b",
        "integrated tax (₹)": "igst_2b",
        "integrated tax": "igst_2b",
        "central tax (₹)": "cgst_2b",
        "central tax": "cgst_2b",
        "state/ut tax (₹)": "sgst_2b",
        "state/ut tax": "sgst_2b",
        "cess (₹)": "cess_2b",
        "cess": "cess_2b",
        "invoice value (₹)": "grand_total_2b",
        "invoice value": "grand_total_2b",
        "itc availability": "itc_avail_2b",
    }
    df = df.rename(columns={k: v for k, v in col_map.items() if k in df.columns})
    if "supplier_gstin" not in df.columns or "invoice_no" not in df.columns:
        return pd.DataFrame()

    df = df[df["supplier_gstin"].notna()].copy()
    df["voucher_type"] = "INV"
    df["supplier_gstin"] = df["supplier_gstin"].astype(str).str.strip().str.upper()
    df["supplier_name"] = df["supplier_name"].fillna("").astype(str).str.strip()
    df["invoice_no"] = df["invoice_no"].astype(str).str.strip()
    df["invoice_date"] = df["invoice_date"].astype(str).str.strip()
    df["itc_avail_2b"] = df["itc_avail_2b"].fillna("Y").astype(str).str.strip().str.upper().str[:1]
    df["ineligible_reason"] = ""

    for col in ["taxable_2b", "igst_2b", "cgst_2b", "sgst_2b", "cess_2b", "grand_total_2b"]:
        df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0.0)
    df["total_tax_2b"] = (df["igst_2b"] + df["cgst_2b"] + df["sgst_2b"] + df["cess_2b"]).round(2)
    return df

def load_gstr2b_folder(gstr2b_dir: Path) -> pd.DataFrame:
    frames: list[pd.DataFrame] = []
    for f in sorted(gstr2b_dir.iterdir()):
        if not f.is_file() or f.name.startswith("."):
            continue
        ext = f.suffix.lower()
        if ext == ".json":
            frames.append(parse_gstr2b_json(f))
        elif ext in {".xlsx", ".xls"}:
            frames.append(parse_gstr2b_excel(f))
    if not frames:
        return pd.DataFrame()
    valid = [df for df in frames if not df.empty]
    return pd.concat(valid, ignore_index=True) if valid else pd.DataFrame()

def _claim_component(r: "pd.Series[Any]", component: str, claim_ratio: float) -> float:
    return round(float(r.get(component, 0.0)) * claim_ratio, 2) if claim_ratio else 0.0

def reconcile_client(books_df: pd.DataFrame, g2b_df: pd.DataFrame) -> pd.DataFrame:
    books = books_df.copy()
    if not books.empty:
        sign = 1.0 - 2.0 * (books["voucher_type"].str.upper() == "CRN")  # -1 for a credit note, else 1
        books["taxable_books"] = (books["taxable_value"].astype(float) * sign).round(2)
        books["igst_books"] = (books["igst"].astype(float) * sign).round(2)
        books["cgst_books"] = (books["cgst"].astype(float) * sign).round(2)
        books["sgst_books"] = (books["sgst"].astype(float) * sign).round(2)
        books["cess_books"] = (books["cess"].astype(float) * sign).round(2)
        books["total_tax_books"] = (
            books["igst_books"] + books["cgst_books"] + books["sgst_books"] + books["cess_books"]
        ).round(2)
        books["match_key"] = (
            books["counterparty_gstin"].fillna("").str.strip().str.upper()
            + "|"
            + books["invoice_no"].apply(normalize_inv_key)
        )
    else:
        books = pd.DataFrame(columns=["match_key", "counterparty_gstin", "invoice_no", "invoice_date",
                                      "taxable_books", "igst_books", "cgst_books", "sgst_books", "cess_books", "total_tax_books"])

    g2b = g2b_df.copy()
    if not g2b.empty:
        g2b["match_key"] = (
            g2b["supplier_gstin"].fillna("").str.strip().str.upper()
            + "|"
            + g2b["invoice_no"].apply(normalize_inv_key)
        )
    else:
        g2b = pd.DataFrame(columns=["match_key", "supplier_gstin", "supplier_name", "invoice_no", "invoice_date",
                                    "taxable_2b", "igst_2b", "cgst_2b", "sgst_2b", "cess_2b", "total_tax_2b",
                                    "itc_avail_2b", "ineligible_reason"])

    merged = pd.merge(
        books,
        g2b,
        on="match_key",
        how="outer",
        suffixes=("_book", "_2b"),
    )

    exact, fuzzy = app_settings.number("recon_exact_tolerance"), app_settings.number("recon_fuzzy_tolerance")
    results: list[ReconRow] = []
    for _, r in merged.iterrows():
        in_books = pd.notna(r.get("total_tax_books"))
        in_2b = pd.notna(r.get("total_tax_2b"))

        supplier_gstin = r.get("counterparty_gstin") if in_books else r.get("supplier_gstin")
        supplier_name = r.get("supplier_name", "") if pd.notna(r.get("supplier_name")) else ""
        inv_no = r.get("invoice_no_book") if in_books else r.get("invoice_no_2b")
        inv_dt = r.get("invoice_date_book") if in_books else r.get("invoice_date_2b")

        tx_b = float(r.get("taxable_books", 0.0)) if in_books else 0.0
        tx_2b = float(r.get("taxable_2b", 0.0)) if in_2b else 0.0
        tax_b = float(r.get("total_tax_books", 0.0)) if in_books else 0.0
        tax_2b = float(r.get("total_tax_2b", 0.0)) if in_2b else 0.0
        tax_diff = round(tax_b - tax_2b, 2)
        itc_avail = str(r.get("itc_avail_2b", "Y")).strip().upper() if in_2b else "N"

        if in_books and in_2b:
            if itc_avail == "N":
                status = "INELIGIBLE_IN_2B"
                ims_action = "REJECT_OR_MARK_INELIGIBLE"
                claimable_itc = 0.0
            elif abs(tax_diff) <= exact and abs(tx_b - tx_2b) <= exact:
                status = "EXACT_MATCH"
                ims_action = "ACCEPT_IN_IMS"
                claimable_itc = tax_2b
            elif abs(tax_diff) <= fuzzy:
                status = "FUZZY_TOLERANCE_MATCH"
                ims_action = "ACCEPT_IN_IMS"
                claimable_itc = min(tax_b, tax_2b)
            else:
                status = "VALUE_OR_TAX_MISMATCH"
                ims_action = "KEEP_PENDING_QUERY_VENDOR"
                claimable_itc = min(tax_b, tax_2b)
        elif in_books and not in_2b:
            status = "IN_BOOKS_NOT_IN_2B"
            ims_action = "HOLD_ITC_CHASE_VENDOR"
            claimable_itc = 0.0
        else:
            status = "IN_2B_NOT_IN_BOOKS"
            ims_action = "VERIFY_OR_REJECT_IN_IMS"
            claimable_itc = 0.0

        # Claim per-head ITC pro-rata when the total is capped below the 2B tax, so heads never sum above the total
        claim_ratio = claimable_itc / tax_2b if claimable_itc > 0 and tax_2b > 0 else 0.0

        results.append({
            "supplier_gstin": str(supplier_gstin or "").strip(),
            "supplier_name": supplier_name,
            "invoice_no": str(inv_no or "").strip(),
            "invoice_date": str(inv_dt or "").strip(),
            "recon_status": status,
            "ims_action": ims_action,
            "taxable_books": round(tx_b, 2),
            "taxable_2b": round(tx_2b, 2),
            "tax_books": round(tax_b, 2),
            "tax_2b": round(tax_2b, 2),
            "tax_diff_books_minus_2b": tax_diff,
            "claimable_itc_3b": round(claimable_itc, 2),
            "igst_claimable": _claim_component(r, "igst_2b", claim_ratio),
            "cgst_claimable": _claim_component(r, "cgst_2b", claim_ratio),
            "sgst_claimable": _claim_component(r, "sgst_2b", claim_ratio),
            "cess_claimable": _claim_component(r, "cess_2b", claim_ratio),
        })

    return pd.DataFrame(results)

def make_consolidated_2b_row(
    code: str,
    name: str,
    gstin: str,
    freq: str,
    period: str,
    status: str,
    books_itc: float = 0.0,
    g2b_itc: float = 0.0,
    eligible_3b: float = 0.0,
    held_itc: float = 0.0,
    igst_claim: float = 0.0,
    cgst_claim: float = 0.0,
    sgst_claim: float = 0.0,
    cess_claim: float = 0.0,
    matched_cnt: int = 0,
    missing_in_2b_cnt: int = 0,
    mismatch_cnt: int = 0,
    unbooked_2b_cnt: int = 0,
) -> Consolidated2bRow:
    return {
        "client_code": code,
        "legal_name": name,
        "gstin": gstin,
        "filing_frequency": freq,
        "period": period,
        "status": status,
        "books_itc": round(books_itc, 2),
        "gstr2b_itc": round(g2b_itc, 2),
        "eligible_3b_itc": round(eligible_3b, 2),
        "held_itc_at_risk": round(held_itc, 2),
        "igst_claimable": round(igst_claim, 2),
        "cgst_claimable": round(cgst_claim, 2),
        "sgst_claimable": round(sgst_claim, 2),
        "cess_claimable": round(cess_claim, 2),
        "matched_invoices": matched_cnt,
        "in_books_not_in_2b": missing_in_2b_cnt,
        "value_tax_mismatches": mismatch_cnt,
        "in_2b_not_in_books": unbooked_2b_cnt,
    }

def run_step6_reconciliation(period: str | None = None) -> None:
    if not MASTER_CSV.exists():
        raise FileNotFoundError(f"Missing {MASTER_CSV}. Ensure client_master.csv exists.")

    period = period or app_settings.default_period()
    fy = financial_year(period)
    fp = period.replace("-", "")
    dashboard_rows: list[DashboardRow] = []
    consolidated_rows: list[Consolidated2bRow] = []
    vendor_followups: list[pd.DataFrame] = []

    with open(MASTER_CSV, encoding="utf-8-sig") as f:
        clients = list(csv.DictReader(f))

    for client in clients:
        code = client.get("client_code", "").strip().upper()
        name = client.get("legal_name", "").strip()
        gstin = client.get("gstin", "").strip().upper()
        freq = client.get("filing_frequency", "Monthly").strip()

        period_dir = BASE_DIR / f"{code}_{gstin}" / fy / period
        proc_dir = period_dir / "02_Processed"
        g2b_dir = period_dir / "05_GSTR2B_Input"
        recon_dir = period_dir / "06_2B_Reconciliation"
        exc_dir = period_dir / "03_Exceptions"
        g2b_dir.mkdir(parents=True, exist_ok=True)
        recon_dir.mkdir(parents=True, exist_ok=True)

        purch_csv = proc_dir / "purchase_hygiene_passed.csv"
        books_df = pd.read_csv(purch_csv, dtype={"counterparty_gstin": str, "invoice_no": str}) if purch_csv.exists() else pd.DataFrame()
        g2b_df = load_gstr2b_folder(g2b_dir)

        if books_df.empty and g2b_df.empty:
            status = "NO_BOOKS_OR_2B"
            clear_stage_issue(exc_dir, GSTR2B_ISSUE)
            dashboard_rows.append({
                "Code": code, "Client": name[:20], "Books_ITC": 0.0, "GSTR2B_ITC": 0.0,
                "Eligible_3B": 0.0, "Held_ITC": 0.0, "Status": status
            })
            consolidated_rows.append(make_consolidated_2b_row(code, name, gstin, freq, period, status))
            continue

        if g2b_df.empty and not books_df.empty:
            status = "MISSING_2B_FILE"
            record_stage_issue(exc_dir, GSTR2B_ISSUE, status, {
                "books_invoices_without_2b": len(books_df),
                "action": f"Place the GSTR-2B JSON/Excel in {g2b_dir}",
            })
            b_itc = round((books_df["igst"] + books_df["cgst"] + books_df["sgst"] + books_df["cess"]).sum(), 2)
            dashboard_rows.append({
                "Code": code, "Client": name[:20], "Books_ITC": b_itc, "GSTR2B_ITC": 0.0,
                "Eligible_3B": 0.0, "Held_ITC": b_itc, "Status": status
            })
            consolidated_rows.append(
                make_consolidated_2b_row(
                    code, name, gstin, freq, period, status,
                    books_itc=b_itc, held_itc=b_itc, missing_in_2b_cnt=len(books_df)
                )
            )
            continue

        recon_df = reconcile_client(books_df, g2b_df)

        recon_csv = recon_dir / f"2B_Recon_{gstin}_{fp}.csv"
        recon_xlsx = recon_dir / f"2B_Recon_Report_{gstin}_{fp}.xlsx"
        recon_df.to_csv(recon_csv, index=False)

        with pd.ExcelWriter(recon_xlsx, engine="openpyxl") as writer:
            recon_df.to_excel(writer, sheet_name="Full_Reconciliation", index=False)
            vendor_issues = recon_df[recon_df["recon_status"].isin(["IN_BOOKS_NOT_IN_2B", "VALUE_OR_TAX_MISMATCH"])]
            if not vendor_issues.empty:
                vendor_issues.to_excel(writer, sheet_name="Vendor_Followup", index=False)
            unbooked_2b = recon_df[recon_df["recon_status"] == "IN_2B_NOT_IN_BOOKS"]
            if not unbooked_2b.empty:
                unbooked_2b.to_excel(writer, sheet_name="In_2B_Not_In_Books", index=False)

        issues = recon_df[recon_df["recon_status"].isin(["IN_BOOKS_NOT_IN_2B", "VALUE_OR_TAX_MISMATCH"])].copy()
        if not issues.empty:
            issues.insert(0, "client_code", code)
            issues.insert(1, "client_name", name)
            issues.insert(2, "client_gstin", gstin)
            vendor_followups.append(issues)

        books_itc = round(recon_df["tax_books"].sum(), 2)
        g2b_itc = round(recon_df["tax_2b"].sum(), 2)
        eligible_3b = round(recon_df["claimable_itc_3b"].sum(), 2)
        held_itc = round((recon_df["tax_books"] - recon_df["claimable_itc_3b"]).clip(lower=0).sum(), 2)

        matched_cnt = int(recon_df["recon_status"].isin(["EXACT_MATCH", "FUZZY_TOLERANCE_MATCH"]).sum())
        missing_2b_cnt = int((recon_df["recon_status"] == "IN_BOOKS_NOT_IN_2B").sum())
        val_mismatch_cnt = int((recon_df["recon_status"] == "VALUE_OR_TAX_MISMATCH").sum())
        unbooked_2b_cnt = int((recon_df["recon_status"] == "IN_2B_NOT_IN_BOOKS").sum())
        non_match_total = int((~recon_df["recon_status"].isin(["EXACT_MATCH", "FUZZY_TOLERANCE_MATCH"])).sum())

        status = "RECONCILED_100%" if non_match_total == 0 else f"REVIEW({non_match_total}_items)"
        if non_match_total == 0:
            clear_stage_issue(exc_dir, GSTR2B_ISSUE)
        else:
            record_stage_issue(exc_dir, GSTR2B_ISSUE, status, {
                "in_books_not_in_2b": missing_2b_cnt,
                "value_or_tax_mismatch": val_mismatch_cnt,
                "in_2b_not_in_books": unbooked_2b_cnt,
                "report": str(recon_xlsx),
            })
        dashboard_rows.append({
            "Code": code,
            "Client": name[:20],
            "Books_ITC": books_itc,
            "GSTR2B_ITC": g2b_itc,
            "Eligible_3B": eligible_3b,
            "Held_ITC": held_itc,
            "Status": status,
        })
        consolidated_rows.append(
            make_consolidated_2b_row(
                code=code,
                name=name,
                gstin=gstin,
                freq=freq,
                period=period,
                status=status,
                books_itc=books_itc,
                g2b_itc=g2b_itc,
                eligible_3b=eligible_3b,
                held_itc=held_itc,
                igst_claim=recon_df["igst_claimable"].sum(),
                cgst_claim=recon_df["cgst_claimable"].sum(),
                sgst_claim=recon_df["sgst_claimable"].sum(),
                cess_claim=recon_df["cess_claimable"].sum(),
                matched_cnt=matched_cnt,
                missing_in_2b_cnt=missing_2b_cnt,
                mismatch_cnt=val_mismatch_cnt,
                unbooked_2b_cnt=unbooked_2b_cnt,
            )
        )

    dashboard = pd.DataFrame(dashboard_rows).to_string(index=False)
    logger.info("=== STEP 6-7 GSTR-2B & IMS RECONCILIATION REPORT | Period: %s ===\n%s", period, dashboard)

    consolidated_df = pd.DataFrame(consolidated_rows)
    summary_csv_path = report_paths.period_report(period, report_paths.GSTR2B, f"gstr2b_consolidated_summary_{period}.csv")
    consolidated_df.to_csv(summary_csv_path, index=False)

    tot_books = round(consolidated_df["books_itc"].sum(), 2)
    tot_2b = round(consolidated_df["gstr2b_itc"].sum(), 2)
    tot_elig = round(consolidated_df["eligible_3b_itc"].sum(), 2)
    tot_held = round(consolidated_df["held_itc_at_risk"].sum(), 2)
    logger.info(
        "[Practice ITC Totals] Books: Rs. %s | GSTR-2B: Rs. %s | Eligible 3B: Rs. %s | Held ITC: Rs. %s",
        f"{tot_books:,.2f}", f"{tot_2b:,.2f}", f"{tot_elig:,.2f}", f"{tot_held:,.2f}",
    )
    logger.info("[Saved] Consolidated 20-client 2B summary exported to: %s", summary_csv_path)

    if vendor_followups:
        followup_csv = report_paths.period_report(period, report_paths.GSTR2B, f"vendor_itc_followup_{period}.csv")
        all_issues_df = pd.concat(vendor_followups, ignore_index=True)
        all_issues_df.to_csv(followup_csv, index=False)
        logger.warning("[Vendor Follow-Up] %s mismatched/missing vendor invoices -> %s", len(all_issues_df), followup_csv)
    else:
        clear_report_csv(report_paths.period_report(period, report_paths.GSTR2B, f"vendor_itc_followup_{period}.csv"))
        logger.info("[All Clear] Zero vendor mismatches across all reconciled clients!")

def main() -> None:
    setup_logging()
    target_period = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("--") else None
    run_step6_reconciliation(target_period)


if __name__ == "__main__":
    main()
