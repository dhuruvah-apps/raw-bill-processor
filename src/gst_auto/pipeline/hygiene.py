import calendar
import csv
import re
import sys
from datetime import date, datetime
from pathlib import Path

import pandas as pd

from gst_auto.core import data_paths, report_paths
from gst_auto.core.log_config import setup_logging
from gst_auto.core.workspace import CLIENTS_DIR

BASE_DIR = CLIENTS_DIR
MASTER_CSV = data_paths.data_file("client_master.csv")
FINANCIAL_YEAR = "2026-27"
DEFAULT_PERIOD = "11-2026"

MOD36_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
VALID_STATE_CODES = {
    "01", "02", "03", "04", "05", "06", "07", "08", "09", "10",
    "11", "12", "13", "14", "15", "16", "17", "18", "19", "20",
    "21", "22", "23", "24", "25", "26", "27", "28", "29", "30",
    "31", "32", "33", "34", "35", "36", "37", "38", "97", "99"
}
VALID_GST_RATES = [0.0, 0.25, 3.0, 5.0, 12.0, 18.0, 28.0, 40.0]

def verify_gstin_checksum(gstin: str) -> bool:
    gstin = gstin.strip().upper()
    if len(gstin) != 15:
        return False
    if not re.match(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1}$", gstin):
        return False
    total = 0
    for idx in range(14):
        ch = gstin[idx]
        if ch not in MOD36_CHARS:
            return False
        val = MOD36_CHARS.index(ch)
        factor = 2 if idx % 2 != 0 else 1
        quotient, remainder = divmod(val * factor, 36)
        total += quotient + remainder
    check_val = (36 - (total % 36)) % 36
    return MOD36_CHARS[check_val] == gstin[14]

def period_end_date(period: str) -> date:
    month_str, year_str = period.split("-")
    m, y = int(month_str), int(year_str)
    return date(y, m, calendar.monthrange(y, m)[1])

def run_row_hygiene(row: pd.Series, max_inv_date: date) -> str:
    errors: list[str] = []

    direction = str(row.get("supply_direction", "")).strip().upper()
    client_gstin = str(row.get("client_gstin", "")).strip().upper()
    cp_gstin = str(row.get("counterparty_gstin", "")).strip().upper()
    pos = str(row.get("pos_state_code", "")).strip().zfill(2)
    hsn = re.sub(r"\D", "", str(row.get("hsn_sac", "")).strip())

    taxable = float(row.get("taxable_value", 0.0))
    cgst = float(row.get("cgst", 0.0))
    sgst = float(row.get("sgst", 0.0))
    igst = float(row.get("igst", 0.0))
    total_tax = cgst + sgst + igst

    if direction not in {"SALES", "PURCHASE"}:
        errors.append("MISSING_SUPPLY_DIRECTION")

    # Purchases claiming GST ITC must carry a valid supplier GSTIN
    if direction == "PURCHASE" and total_tax > 0 and (not cp_gstin or cp_gstin == "NAN"):
        errors.append("PURCHASE_WITH_TAX_MISSING_SUPPLIER_GSTIN")

    if cp_gstin and cp_gstin != "NAN":
        if not verify_gstin_checksum(cp_gstin):
            errors.append(f"GSTIN_CHECKSUM_FAIL({cp_gstin})")
        if pos in {"", "00"}:
            pos = client_gstin[:2] if direction == "PURCHASE" else cp_gstin[:2]

    if pos not in VALID_STATE_CODES:
        errors.append(f"INVALID_POS_STATE({pos})")

    # For SALES: compare Client State vs POS State
    # For PURCHASE: compare Supplier State (cp_gstin[:2]) vs POS State
    origin_state = client_gstin[:2] if direction == "SALES" else (cp_gstin[:2] if len(cp_gstin) >= 2 else client_gstin[:2])

    if pos in VALID_STATE_CODES and total_tax > 0:
        if origin_state == pos:
            if igst > 0.01:
                errors.append(f"INTRA_STATE_WITH_IGST(pos={pos},igst={igst:.2f})")
            if cgst <= 0 or sgst <= 0:
                errors.append(f"INTRA_STATE_MISSING_CGST_SGST(cgst={cgst:.2f},sgst={sgst:.2f})")
            elif abs(cgst - sgst) > 0.50:
                errors.append(f"CGST_SGST_UNEQUAL(cgst={cgst:.2f},sgst={sgst:.2f})")
        else:
            if cgst > 0.01 or sgst > 0.01:
                errors.append(f"INTER_STATE_WITH_CGST_SGST(origin={origin_state},pos={pos})")
            if igst <= 0:
                errors.append(f"INTER_STATE_MISSING_IGST(origin={origin_state},pos={pos})")

    if len(hsn) not in {4, 6, 8}:
        errors.append(f"INVALID_HSN_LENGTH('{row.get('hsn_sac', '')}')")

    if taxable > 0 and total_tax > 0:
        eff_rate = (total_tax / taxable) * 100.0
        if not any(abs(eff_rate - valid) <= 0.5 for valid in VALID_GST_RATES):
            errors.append(f"NON_STANDARD_TAX_RATE({eff_rate:.2f}%)")

    inv_date_str = str(row.get("invoice_date", "")).strip()
    try:
        inv_dt = datetime.strptime(inv_date_str, "%Y-%m-%d").date()
        if inv_dt > max_inv_date:
            errors.append(f"FUTURE_INVOICE_DATE({inv_date_str})")
    except ValueError:
        errors.append(f"BAD_DATE_FORMAT({inv_date_str})")

    return "; ".join(errors)

def run_hygiene_for_period(period: str = DEFAULT_PERIOD) -> None:
    if not MASTER_CSV.exists():
        raise FileNotFoundError(f"Missing {MASTER_CSV}. Ensure client_master.csv exists.")

    max_inv_date = period_end_date(period)
    summary_rows: list[dict[str, str | int]] = []
    consolidated_exceptions: list[pd.DataFrame] = []

    with open(MASTER_CSV, encoding="utf-8-sig") as f:
        clients = list(csv.DictReader(f))

    for client in clients:
        code = client.get("client_code", "").strip().upper()
        name = client.get("legal_name", "").strip()
        gstin = client.get("gstin", "").strip().upper()

        period_dir = BASE_DIR / f"{code}_{gstin}" / FINANCIAL_YEAR / period
        proc_dir = period_dir / "02_Processed"
        exc_dir = period_dir / "03_Exceptions"
        proc_dir.mkdir(parents=True, exist_ok=True)
        exc_dir.mkdir(parents=True, exist_ok=True)

        canonical_csv = proc_dir / "canonical_ready.csv"
        hygiene_exc_path = exc_dir / "hygiene_exceptions.csv"
        if not canonical_csv.exists():
            hygiene_exc_path.unlink(missing_ok=True)
            summary_rows.append({
                "Code": code, "Client": name[:20], "Sales_OK": 0, "Purch_OK": 0, "Flagged": 0, "Status": "NO_DATA"
            })
            continue

        df = pd.read_csv(canonical_csv, dtype={"pos_state_code": str, "hsn_sac": str, "counterparty_gstin": str})
        if df.empty:
            hygiene_exc_path.unlink(missing_ok=True)
            summary_rows.append({
                "Code": code, "Client": name[:20], "Sales_OK": 0, "Purch_OK": 0, "Flagged": 0, "Status": "EMPTY_FILE"
            })
            continue

        for col in ["taxable_value", "cgst", "sgst", "igst", "cess", "grand_total"]:
            df[col] = pd.to_numeric(df[col] if col in df.columns else pd.Series(0, index=df.index), errors="coerce").fillna(0.0)

        df["hygiene_errors"] = df.apply(lambda r: run_row_hygiene(r, max_inv_date), axis=1)

        passed_df = df[df["hygiene_errors"] == ""].drop(columns=["hygiene_errors"])
        flagged_df = df[df["hygiene_errors"] != ""].copy()

        sales_df = passed_df[passed_df["supply_direction"] == "SALES"]
        purch_df = passed_df[passed_df["supply_direction"] == "PURCHASE"]

        passed_df.to_csv(proc_dir / "hygiene_passed.csv", index=False)
        sales_df.to_csv(proc_dir / "sales_hygiene_passed.csv", index=False)
        purch_df.to_csv(proc_dir / "purchase_hygiene_passed.csv", index=False)

        if not flagged_df.empty:
            flagged_df.to_csv(hygiene_exc_path, index=False)
            flagged_with_client = flagged_df.copy()
            flagged_with_client.insert(0, "client_code", code)
            flagged_with_client.insert(1, "legal_name", name)
            consolidated_exceptions.append(flagged_with_client)
        elif hygiene_exc_path.exists():
            hygiene_exc_path.unlink()

        status = "READY_FOR_STEP4" if flagged_df.empty else "HYGIENE_REVIEW"
        summary_rows.append({
            "Code": code,
            "Client": name[:20],
            "Sales_OK": len(sales_df),
            "Purch_OK": len(purch_df),
            "Flagged": len(flagged_df),
            "Status": status,
        })

    report_df = pd.DataFrame(summary_rows)
    print(f"\n=== STEP 3 HYGIENE REPORT (SALES vs PURCHASE) | Period: {period} ===\n")
    print(report_df.to_string(index=False))

    master_exc_path = report_paths.period_report(period, report_paths.HYGIENE, f"all_hygiene_exceptions_{period}.csv")
    if consolidated_exceptions:
        pd.concat(consolidated_exceptions, ignore_index=True).to_csv(master_exc_path, index=False)
        print(f"\n[Action Needed] Consolidated hygiene exceptions saved to: {master_exc_path}\n")
    else:
        master_exc_path.unlink(missing_ok=True)
        print("\n[All Clear] Zero hygiene violations across all processed clients!\n")

def main() -> None:
    setup_logging()
    target_period = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_PERIOD
    run_hygiene_for_period(target_period)


if __name__ == "__main__":
    main()
