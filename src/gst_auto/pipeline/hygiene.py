import calendar
import csv
import logging
import re
import sys
from datetime import date, datetime
from pathlib import Path

import pandas as pd

from gst_auto.core import app_settings, data_paths, report_paths, turnover
from gst_auto.core.gstin import VALID_STATE_CODES, verify_gstin_checksum
from gst_auto.core.hsn_rules import (
    EIGHT_DIGIT_CSV,
    HSN_MASTER_JSON,
    NO_HSN_RULES,
    SAC_MASTER_JSON,
    hsn_problem,
    may_have_no_hsn,
    rules_for_band,
)
from gst_auto.core.log_config import setup_logging
from gst_auto.core.periods import financial_year
from gst_auto.core.workspace import CLIENTS_DIR
from gst_auto.models import ClientHygiene, HsnRules, HygieneReport
from gst_auto.pipeline.bill_review import approved_bill_hashes

BASE_DIR = CLIENTS_DIR
logger = logging.getLogger(__name__)
MASTER_CSV = data_paths.data_file("client_master.csv")

# How a client's period ended up
READY = "READY_FOR_STEP4"
NEEDS_REVIEW = "HYGIENE_REVIEW"
NO_DATA = "NO_DATA"
EMPTY_FILE = "EMPTY_FILE"
NONE_APPROVED = "NONE_APPROVED"


def period_end_date(period: str) -> date:
    month_str, year_str = period.split("-")
    m, y = int(month_str), int(year_str)
    return date(y, m, calendar.monthrange(y, m)[1])

def run_row_hygiene(row: pd.Series, max_inv_date: date, rules: HsnRules = NO_HSN_RULES) -> str:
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
    split_tolerance = app_settings.number("bill_split_tolerance")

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
            elif abs(cgst - sgst) > split_tolerance:
                errors.append(f"CGST_SGST_UNEQUAL(cgst={cgst:.2f},sgst={sgst:.2f})")
        else:
            if cgst > 0.01 or sgst > 0.01:
                errors.append(f"INTER_STATE_WITH_CGST_SGST(origin={origin_state},pos={pos})")
            if igst <= 0:
                errors.append(f"INTER_STATE_MISSING_IGST(origin={origin_state},pos={pos})")

    unregistered_sale = direction == "SALES" and cp_gstin in {"", "NAN"}
    if len(hsn) not in {4, 6, 8}:
        if not (hsn == "" and unregistered_sale and may_have_no_hsn(rules, registered_buyer=False)):
            errors.append(f"INVALID_HSN_LENGTH('{row.get('hsn_sac', '')}')")
    elif direction == "SALES" and (rule := hsn_problem(hsn, rules)):
        errors.append(f"HSN_RULE({rule})")

    if taxable > 0 and total_tax > 0:
        eff_rate = (total_tax / taxable) * 100.0
        rates, rate_tolerance = app_settings.numbers("gst_rates"), app_settings.number("hygiene_rate_tolerance")
        if not any(abs(eff_rate - valid) <= rate_tolerance for valid in rates):
            errors.append(f"NON_STANDARD_TAX_RATE({eff_rate:.2f}%)")

    inv_date_str = str(row.get("invoice_date", "")).strip()
    try:
        inv_dt = datetime.strptime(inv_date_str, "%Y-%m-%d").date()
        if inv_dt > max_inv_date:
            errors.append(f"FUTURE_INVOICE_DATE({inv_date_str})")
    except ValueError:
        errors.append(f"BAD_DATE_FORMAT({inv_date_str})")

    return "; ".join(errors)

PASSED_FILES = ("hygiene_passed.csv", "sales_hygiene_passed.csv", "purchase_hygiene_passed.csv")


def _clear_outputs(proc_dir: Path, hygiene_exc_path: Path) -> None:
    """Remove what an earlier run wrote for a client who now has no checked bills, so that the returns and the
    reconciliation are never built from files left over from bills that are no longer approved."""
    hygiene_exc_path.unlink(missing_ok=True)
    for name in PASSED_FILES:
        (proc_dir / name).unlink(missing_ok=True)


def run_hygiene_for_period(period: str | None = None, *, approved_only: bool = False) -> HygieneReport:
    """Check every client's bills for the period and write the files the GST returns are built from.

    With `approved_only`, bills the operator has not approved yet are left out (and counted), as the Tally
    export does, so a return is never built from unreviewed bills.
    """
    if not MASTER_CSV.exists():
        raise FileNotFoundError(f"Missing {MASTER_CSV}. Ensure client_master.csv exists.")

    period = period or app_settings.default_period()
    max_inv_date = period_end_date(period)
    results: list[ClientHygiene] = []
    consolidated_exceptions: list[pd.DataFrame] = []

    with open(MASTER_CSV, encoding="utf-8-sig") as f:
        clients = list(csv.DictReader(f))

    for client in clients:
        code = client.get("client_code", "").strip().upper()
        name = client.get("legal_name", "").strip()
        gstin = client.get("gstin", "").strip().upper()
        rules = rules_for_band(
            turnover.stored_band(client.get("turnover_band", "")), EIGHT_DIGIT_CSV, HSN_MASTER_JSON, SAC_MASTER_JSON,
        )

        period_dir = BASE_DIR / f"{code}_{gstin}" / financial_year(period) / period
        proc_dir = period_dir / "02_Processed"
        exc_dir = period_dir / "03_Exceptions"
        proc_dir.mkdir(parents=True, exist_ok=True)
        exc_dir.mkdir(parents=True, exist_ok=True)

        canonical_csv = proc_dir / "canonical_ready.csv"
        hygiene_exc_path = exc_dir / "hygiene_exceptions.csv"
        if not canonical_csv.exists():
            _clear_outputs(proc_dir, hygiene_exc_path)
            results.append(ClientHygiene(code, name, 0, 0, 0, 0, NO_DATA))
            continue

        df = pd.read_csv(canonical_csv, dtype={"pos_state_code": str, "hsn_sac": str, "counterparty_gstin": str})
        if df.empty:
            _clear_outputs(proc_dir, hygiene_exc_path)
            results.append(ClientHygiene(code, name, 0, 0, 0, 0, EMPTY_FILE))
            continue

        not_approved = 0
        if approved_only:
            approved = df["record_hash"].isin(approved_bill_hashes(proc_dir))
            not_approved = int((~approved).sum())
            df = df[approved]
            if df.empty:
                _clear_outputs(proc_dir, hygiene_exc_path)
                results.append(ClientHygiene(code, name, 0, 0, 0, not_approved, NONE_APPROVED))
                continue

        for col in ["taxable_value", "cgst", "sgst", "igst", "cess", "grand_total"]:
            df[col] = pd.to_numeric(df[col] if col in df.columns else pd.Series(0, index=df.index), errors="coerce").fillna(0.0)

        df["hygiene_errors"] = df.apply(run_row_hygiene, axis=1, args=(max_inv_date, rules))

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

        results.append(ClientHygiene(
            code, name, len(sales_df), len(purch_df), len(flagged_df), not_approved,
            READY if flagged_df.empty else NEEDS_REVIEW,
        ))

    summary = pd.DataFrame([
        {
            "Code": r.code, "Client": r.name[:20], "Sales_OK": r.sales_ok, "Purch_OK": r.purchases_ok,
            "Flagged": r.flagged, **({"Not_Approved": r.not_approved} if approved_only else {}), "Status": r.status,
        }
        for r in results
    ])
    logger.info("=== STEP 3 HYGIENE REPORT (SALES vs PURCHASE) | Period: %s ===\n%s", period, summary.to_string(index=False))

    master_exc_path = report_paths.period_report(period, report_paths.HYGIENE, f"all_hygiene_exceptions_{period}.csv")
    if consolidated_exceptions:
        pd.concat(consolidated_exceptions, ignore_index=True).to_csv(master_exc_path, index=False)
        logger.warning("[Action Needed] Consolidated hygiene exceptions saved to: %s", master_exc_path)
    else:
        master_exc_path.unlink(missing_ok=True)
        logger.info("[All Clear] Zero hygiene violations across all processed clients!")
    return HygieneReport(period, results, master_exc_path if consolidated_exceptions else None)

def main() -> None:
    setup_logging()
    target_period = sys.argv[1] if len(sys.argv) > 1 else None
    run_hygiene_for_period(target_period)


if __name__ == "__main__":
    main()
