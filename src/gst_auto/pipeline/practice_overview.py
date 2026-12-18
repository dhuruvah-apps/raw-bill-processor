import csv
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import TypedDict

import pandas as pd

from gst_auto.core import data_paths, report_paths
from gst_auto.core.log_config import setup_logging
from gst_auto.core.workspace import CLIENTS_DIR

BASE_DIR = CLIENTS_DIR
MASTER_CSV = data_paths.data_file("client_master.csv")
FINANCIAL_YEAR = "2026-27"
DEFAULT_PERIOD = "11-2026"


class MasterRow(TypedDict):
    Code: str
    Client: str
    GSTIN: str
    Freq: str
    Step1_3_Intake: str
    Step4_GSTR1: str
    Outward_Tax: float
    Step6_2B: str
    Elig_ITC: float
    Held_ITC: float
    Step9_3B: str
    Cash_Due: float
    Notices: str
    Next_Action: str


class ActionRow(TypedDict):
    Code: str
    Client: str
    GSTIN: str
    Priority_Action: str

def count_csv_rows(path: Path) -> int:
    if not path.exists():
        return 0
    try:
        return len(pd.read_csv(path))
    except Exception:
        return 0

def count_files(folder: Path) -> int:
    if not folder.exists():
        return 0
    return sum(1 for f in folder.iterdir() if f.is_file() and not f.name.startswith("."))

def load_lookup_csv(path: Path, key_col: str = "gstin") -> dict[str, dict[str, str]]:
    if not path.exists():
        return {}
    df = pd.read_csv(path, dtype=str).fillna("")
    return {row[key_col].strip().upper(): {str(k): str(v) for k, v in row.items()} for _, row in df.iterrows() if key_col in row}

def build_practice_overview(period: str = DEFAULT_PERIOD) -> None:
    if not MASTER_CSV.exists():
        raise FileNotFoundError(f"Missing {MASTER_CSV}. Ensure client_master.csv exists.")

    fp = period.replace("-", "")
    with open(MASTER_CSV, encoding="utf-8-sig") as f:
        clients = list(csv.DictReader(f))

    # Load consolidated stage outputs if generated
    g1_map = load_lookup_csv(report_paths.period_report(period, report_paths.GSTR1, f"gstr1_consolidated_summary_{period}.csv"))
    g2b_map = load_lookup_csv(report_paths.period_report(period, report_paths.GSTR2B, f"gstr2b_consolidated_summary_{period}.csv"))
    g3b_map = load_lookup_csv(report_paths.period_report(period, report_paths.GSTR3B, f"gstr3b_challan_summary_{period}.csv"))

    # Load filing register & notices register
    reg_path = report_paths.annual_report(FINANCIAL_YEAR, f"filing_register_{FINANCIAL_YEAR}.csv")
    reg_df = pd.read_csv(reg_path, dtype=str).fillna("") if reg_path.exists() else pd.DataFrame()

    notice_path = report_paths.annual_report(FINANCIAL_YEAR, f"gst_notices_register_{FINANCIAL_YEAR}.csv")
    notice_df = pd.read_csv(notice_path, dtype=str).fillna("") if notice_path.exists() else pd.DataFrame()

    master_rows: list[MasterRow] = []
    action_queue: list[ActionRow] = []

    for c in clients:
        code = c.get("client_code", "").strip().upper()
        name = c.get("legal_name", "").strip()
        gstin = c.get("gstin", "").strip().upper()
        freq = c.get("filing_frequency", "Monthly").strip()

        period_dir = BASE_DIR / f"{code}_{gstin}" / FINANCIAL_YEAR / period
        raw_dir = period_dir / "01_Raw_Uploads"
        proc_dir = period_dir / "02_Processed"
        exc_dir = period_dir / "03_Exceptions"
        snap_manifest = period_dir / "04_GSTR1_Snapshot" / "snapshot_manifest.json"
        g3b_draft = period_dir / "07_GSTR3B_Draft" / f"GSTR3B_Draft_{gstin}_{fp}.json"

        # Stage 1-3: Intake & Hygiene
        queued = count_files(raw_dir)
        archived = count_files(proc_dir / "raw_archive")
        failed = sum(1 for x in exc_dir.glob("FAILED_*") if x.is_file()) if exc_dir.exists() else 0
        exc_rows = count_csv_rows(exc_dir / "intake_exceptions.csv") + count_csv_rows(exc_dir / "hygiene_exceptions.csv") + failed
        sales_ok = count_csv_rows(proc_dir / "sales_hygiene_passed.csv")
        purch_ok = count_csv_rows(proc_dir / "purchase_hygiene_passed.csv")

        if (archived + queued + failed) == 0 and not snap_manifest.exists():
            intake_stage = "PENDING_UPLOAD"
        elif queued > 0:
            intake_stage = f"QUEUED({queued})"
        elif exc_rows > 0:
            intake_stage = f"EXC({exc_rows})"
        else:
            intake_stage = f"CLEAN({sales_ok}S/{purch_ok}P)"

        # Stage 4-5: GSTR-1 Snapshot & Filing Status
        g1_row = g1_map.get(gstin, {})
        g1_tax = float(g1_row.get("total_tax_liability") or 0.0)
        g1_status = g1_row.get("status") or ("FROZEN" if snap_manifest.exists() else "NOT_BUILT")

        if not reg_df.empty:
            r1 = reg_df[(reg_df["gstin"].str.upper() == gstin) & (reg_df["period"] == period) & (reg_df["return_type"] == "GSTR1")]
            if not r1.empty and r1.iloc[0]["arn"]:
                g1_status = f"FILED({r1.iloc[0]['arn'][:8]}..)"

        # Stage 6-7: GSTR-2B Reconciliation
        g2b_row = g2b_map.get(gstin, {})
        elig_itc = float(g2b_row.get("eligible_3b_itc") or 0.0)
        held_itc = float(g2b_row.get("held_itc_at_risk") or 0.0)
        g2b_status = g2b_row.get("status") or "NOT_RECONCILED"

        # Stage 9-11: GSTR-3B Challan, Approval & Filing
        g3b_row = g3b_map.get(gstin, {})
        cash_due = float(g3b_row.get("net_cash_challan_payable") or 0.0)
        g3b_status = g3b_row.get("status") or "NOT_COMPUTED"

        if g3b_draft.exists():
            d3b = json.loads(g3b_draft.read_text(encoding="utf-8"))
            if d3b.get("client_approval", {}).get("status") == "CLIENT_APPROVED":
                g3b_status = "CLIENT_APPROVED"

        if not reg_df.empty:
            r3 = reg_df[(reg_df["gstin"].str.upper() == gstin) & (reg_df["period"] == period) & (reg_df["return_type"] == "GSTR3B")]
            if not r3.empty and r3.iloc[0]["arn"]:
                g3b_status = f"FILED({r3.iloc[0]['arn'][:8]}..)"

        # Notices SLA Check
        open_notices = 0
        urgent_notice_tag = "-"
        if not notice_df.empty:
            cn = notice_df[(notice_df["gstin"].str.upper() == gstin) & (notice_df["reply_arn"] == "")]
            open_notices = len(cn)
            if open_notices > 0:
                urgent_notice_tag = "; ".join(f"{x['form_type']}:{x['sla_status']}" for _, x in cn.iterrows())

        # Determine Next Action Bottleneck
        if "OVERDUE" in urgent_notice_tag or "URGENT" in urgent_notice_tag:
            next_action = f"REPLY_NOTICE({urgent_notice_tag})"
        elif intake_stage == "PENDING_UPLOAD":
            next_action = "CHASE_CLIENT_DATA"
        elif exc_rows > 0:
            next_action = f"FIX_{exc_rows}_EXCEPTIONS"
        elif not g1_status.startswith("FILED") and not g1_status.startswith("FROZEN"):
            next_action = "RUN_STEP4_GSTR1"
        elif not g1_status.startswith("FILED"):
            next_action = "FILE_GSTR1_PORTAL"
        elif g2b_status in {"NOT_RECONCILED", "MISSING_2B_FILE"}:
            next_action = "DROP_2B_AND_RECON"
        elif g3b_status == "CHALLAN_DUE":
            next_action = f"AWAIT_APPROVAL(Rs.{cash_due:,.0f})"
        elif g3b_status in {"CLIENT_APPROVED", "ZERO_CASH_ITC_COVERED"}:
            next_action = "FILE_GSTR3B_PORTAL"
        elif g3b_status.startswith("FILED"):
            next_action = "COMPLETED"
        else:
            next_action = "RUN_STEP9_3B"

        if next_action != "COMPLETED":
            action_queue.append({"Code": code, "Client": name[:20], "GSTIN": gstin, "Priority_Action": next_action})

        master_rows.append({
            "Code": code,
            "Client": name[:18],
            "GSTIN": gstin,
            "Freq": freq,
            "Step1_3_Intake": intake_stage,
            "Step4_GSTR1": g1_status[:18],
            "Outward_Tax": round(g1_tax, 2),
            "Step6_2B": g2b_status[:16],
            "Elig_ITC": round(elig_itc, 2),
            "Held_ITC": round(held_itc, 2),
            "Step9_3B": g3b_status[:18],
            "Cash_Due": round(cash_due, 2),
            "Notices": urgent_notice_tag[:18],
            "Next_Action": next_action,
        })

    df = pd.DataFrame(master_rows)

    print(f"\n=========================================================================================================")
    print(f"   PRACTICE-WIDE GST HEALTH DASHBOARD | Period: {period} | Generated: {datetime.now():%Y-%m-%d %H:%M}")
    print(f"=========================================================================================================\n")
    print(df.to_string(index=False))

    # Executive KPI Totals
    tot_outward = df["Outward_Tax"].sum()
    tot_itc = df["Elig_ITC"].sum()
    tot_held = df["Held_ITC"].sum()
    tot_cash = df["Cash_Due"].sum()
    g1_filed_cnt = int(df["Step4_GSTR1"].str.startswith("FILED").sum())
    g3b_filed_cnt = int(df["Step9_3B"].str.startswith("FILED").sum())
    completed_cnt = int((df["Next_Action"] == "COMPLETED").sum())

    print("\n--- Practice KPI Summary ---")
    print(f"  Clients Fully Completed : {completed_cnt} / {len(df)}  (GSTR-1 Filed: {g1_filed_cnt} | GSTR-3B Filed: {g3b_filed_cnt})")
    print(f"  Total Outward Tax (G1)  : Rs. {tot_outward:,.2f}")
    print(f"  Eligible 3B ITC (2B)    : Rs. {tot_itc:,.2f}  (Vendor ITC on Hold: Rs. {tot_held:,.2f})")
    print(f"  Net Cash Challans Due   : Rs. {tot_cash:,.2f}")

    xlsx_out = report_paths.period_report(period, report_paths.DASHBOARD, f"practice_health_dashboard_{period}.xlsx")
    with pd.ExcelWriter(xlsx_out, engine="openpyxl") as writer:
        df.to_excel(writer, sheet_name="All_20_Clients_Health", index=False)
        if action_queue:
            pd.DataFrame(action_queue).to_excel(writer, sheet_name="Immediate_Action_Queue", index=False)

    print(f"\n[Saved] Executive Dashboard Workbook: {xlsx_out}\n")

def main() -> None:
    setup_logging()
    target_period = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("--") else DEFAULT_PERIOD
    build_practice_overview(target_period)


if __name__ == "__main__":
    main()
