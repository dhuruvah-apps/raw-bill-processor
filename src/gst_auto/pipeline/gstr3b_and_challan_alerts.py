import csv
import json
import os
import smtplib
import socket
import ssl
import sys
import time
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from typing import Literal, TypedDict

import pandas as pd

from gst_auto.core import data_paths, report_paths
from gst_auto.core.exceptions_util import clear_stage_issue, record_stage_issue
from gst_auto.core.log_config import setup_logging
from gst_auto.core.workspace import CLIENTS_DIR, ENV_FILE

# Force IPv4 (AF_INET) so Indian mobile hotspots don't hang on IPv6 routes
_orig_getaddrinfo = socket.getaddrinfo
def _ipv4_only_getaddrinfo(
    host: bytes | str | None,
    port: bytes | str | int | None,
    family: int = 0,
    type: int = 0,
    proto: int = 0,
    flags: int = 0,
) -> list[
    tuple[Literal[socket.AddressFamily.AF_INET], socket.SocketKind, int, str, tuple[str, int]]
    | tuple[Literal[socket.AddressFamily.AF_INET6], socket.SocketKind, int, str, tuple[str, int, int, int] | tuple[int, bytes]]
]:
    return _orig_getaddrinfo(host, port, socket.AF_INET, type, proto, flags)
socket.getaddrinfo = _ipv4_only_getaddrinfo

BASE_DIR = CLIENTS_DIR
MASTER_CSV = data_paths.data_file("client_master.csv")
FINANCIAL_YEAR = "2026-27"
DEFAULT_PERIOD = "11-2026"
GSTR3B_ISSUE = "gstr3b_issue"
PRACTICE_NAME = "Your Accounting Practice"  # Customize your firm name
SMTP_HOST = "gmail.com"
SMTP_PORT = 465
DELAY_SECONDS = 2.0


class ItcSetoff(TypedDict):
    itc_utilized_igst: float
    itc_utilized_cgst: float
    itc_utilized_sgst: float
    itc_utilized_cess: float
    closing_itc_igst: float
    closing_itc_cgst: float
    closing_itc_sgst: float
    closing_itc_cess: float
    challan_igst: float
    challan_cgst: float
    challan_sgst: float
    challan_cess: float
    rcm_cash_payable: float
    net_cash_challan_payable: float


class Table31Outward(TypedDict):
    taxable_value: float
    igst: float
    cgst: float
    sgst: float
    cess: float
    rcm_cash_payable: float


class Table4EligibleItc(TypedDict):
    current_2b_igst: float
    current_2b_cgst: float
    current_2b_sgst: float
    current_2b_cess: float
    opening_itc_igst: float
    opening_itc_cgst: float
    opening_itc_sgst: float
    opening_itc_cess: float
    rule_42_43_reversal: float


class Gstr3bDraft(TypedDict):
    gstin: str
    legal_name: str
    fp: str
    generated_at: str
    table_3_1_outward: Table31Outward
    table_4_eligible_itc: Table4EligibleItc
    table_6_1_payment_setoff: ItcSetoff


class Gstr3bSummaryRow(TypedDict):
    client_code: str
    legal_name: str
    gstin: str
    filing_frequency: str
    client_email: str
    period: str
    status: str
    outward_taxable: float
    outward_tax_total: float
    eligible_itc_total: float
    net_cash_challan_payable: float
    challan_igst: float
    challan_cgst: float
    challan_sgst: float
    challan_cess: float
    rcm_cash_payable: float
    closing_itc_total: float

def load_env_if_needed() -> None:
    env_path = ENV_FILE
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())

def sync_and_load_opening_ledgers(clients: list[dict[str, str]], period: str) -> dict[str, dict[str, str]]:
    ledger_path = data_paths.data_file(f"opening_ledgers_{period}.csv")
    existing: dict[str, dict[str, str]] = {}
    if ledger_path.exists():
        with open(ledger_path, encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                gstin = row.get("gstin", "").strip().upper()
                if gstin:
                    existing[gstin] = row

    updated = False
    fieldnames = [
        "client_code", "gstin",
        "open_itc_igst", "open_itc_cgst", "open_itc_sgst", "open_itc_cess",
        "open_cash_igst", "open_cash_cgst", "open_cash_sgst", "open_cash_cess",
        "rcm_tax_payable", "itc_reversal_rule42_43"
    ]
    for c in clients:
        code = c.get("client_code", "").strip().upper()
        gstin = c.get("gstin", "").strip().upper()
        if gstin and gstin not in existing:
            existing[gstin] = {
                "client_code": code, "gstin": gstin,
                "open_itc_igst": "0", "open_itc_cgst": "0", "open_itc_sgst": "0", "open_itc_cess": "0",
                "open_cash_igst": "0", "open_cash_cgst": "0", "open_cash_sgst": "0", "open_cash_cess": "0",
                "rcm_tax_payable": "0", "itc_reversal_rule42_43": "0",
            }
            updated = True

    if updated or not ledger_path.exists():
        with open(ledger_path, mode="w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            for gstin in sorted(existing.keys()):
                writer.writerow(existing[gstin])

    return existing

def compute_gst_itc_setoff(
    liab_igst: float, liab_cgst: float, liab_sgst: float, liab_cess: float,
    avail_igst: float, avail_cgst: float, avail_sgst: float, avail_cess: float,
    cash_igst: float = 0.0, cash_cgst: float = 0.0, cash_sgst: float = 0.0, cash_cess: float = 0.0,
    rcm_cash: float = 0.0,
) -> ItcSetoff:
    """
    Applies official Indian GST Section 49A/49B ITC utilization rules:
    1. IGST ITC -> IGST -> CGST -> SGST
    2. CGST ITC -> CGST -> IGST (never SGST)
    3. SGST ITC -> SGST -> IGST (never CGST)
    4. Cess ITC -> Cess only
    """
    rem_liab_i, rem_liab_c, rem_liab_s, rem_liab_cs = liab_igst, liab_cgst, liab_sgst, liab_cess
    rem_itc_i, rem_itc_c, rem_itc_s, rem_itc_cs = avail_igst, avail_cgst, avail_sgst, avail_cess

    # Step 1: Utilize IGST Credit (IGST -> CGST -> SGST)
    use_i_on_i = min(rem_itc_i, rem_liab_i)
    rem_itc_i -= use_i_on_i
    rem_liab_i -= use_i_on_i

    use_i_on_c = min(rem_itc_i, rem_liab_c)
    rem_itc_i -= use_i_on_c
    rem_liab_c -= use_i_on_c

    use_i_on_s = min(rem_itc_i, rem_liab_s)
    rem_itc_i -= use_i_on_s
    rem_liab_s -= use_i_on_s

    # Step 2: Utilize CGST Credit (CGST -> IGST)
    use_c_on_c = min(rem_itc_c, rem_liab_c)
    rem_itc_c -= use_c_on_c
    rem_liab_c -= use_c_on_c

    use_c_on_i = min(rem_itc_c, rem_liab_i)
    rem_itc_c -= use_c_on_i
    rem_liab_i -= use_c_on_i

    # Step 3: Utilize SGST Credit (SGST -> IGST)
    use_s_on_s = min(rem_itc_s, rem_liab_s)
    rem_itc_s -= use_s_on_s
    rem_liab_s -= use_s_on_s

    use_s_on_i = min(rem_itc_s, rem_liab_i)
    rem_itc_s -= use_s_on_i
    rem_liab_i -= use_s_on_i

    # Step 4: Utilize Cess Credit (Cess -> Cess)
    use_cs_on_cs = min(rem_itc_cs, rem_liab_cs)
    rem_itc_cs -= use_cs_on_cs
    rem_liab_cs -= use_cs_on_cs

    # Step 5: Apply existing Cash Ledger balance + add mandatory RCM cash liability
    challan_i = max(0.0, round(rem_liab_i - cash_igst, 2))
    challan_c = max(0.0, round(rem_liab_c - cash_cgst, 2))
    challan_s = max(0.0, round(rem_liab_s - cash_sgst, 2))
    challan_cs = max(0.0, round(rem_liab_cs - cash_cess, 2))
    rcm_payable = max(0.0, round(rcm_cash, 2))

    total_challan = round(challan_i + challan_c + challan_s + challan_cs + rcm_payable, 2)

    return {
        "itc_utilized_igst": round(use_i_on_i + use_i_on_c + use_i_on_s, 2),
        "itc_utilized_cgst": round(use_c_on_c + use_c_on_i, 2),
        "itc_utilized_sgst": round(use_s_on_s + use_s_on_i, 2),
        "itc_utilized_cess": round(use_cs_on_cs, 2),
        "closing_itc_igst": round(rem_itc_i, 2),
        "closing_itc_cgst": round(rem_itc_c, 2),
        "closing_itc_sgst": round(rem_itc_s, 2),
        "closing_itc_cess": round(rem_itc_cs, 2),
        "challan_igst": challan_i,
        "challan_cgst": challan_c,
        "challan_sgst": challan_s,
        "challan_cess": challan_cs,
        "rcm_cash_payable": rcm_payable,
        "net_cash_challan_payable": total_challan,
    }

def build_gstr3b_and_challans(period: str = DEFAULT_PERIOD) -> pd.DataFrame:
    if not MASTER_CSV.exists():
        raise FileNotFoundError(f"Missing {MASTER_CSV}. Ensure client_master.csv exists.")

    fp = period.replace("-", "")
    with open(MASTER_CSV, encoding="utf-8-sig") as f:
        clients = list(csv.DictReader(f))

    ledgers = sync_and_load_opening_ledgers(clients, period)
    rows: list[Gstr3bSummaryRow] = []

    for client in clients:
        code = client.get("client_code", "").strip().upper()
        name = client.get("legal_name", "").strip()
        gstin = client.get("gstin", "").strip().upper()
        freq = client.get("filing_frequency", "Monthly").strip()
        email = client.get("client_email", "").strip()

        period_dir = BASE_DIR / f"{code}_{gstin}" / FINANCIAL_YEAR / period
        snap_manifest = period_dir / "04_GSTR1_Snapshot" / "snapshot_manifest.json"
        recon_csv = period_dir / "06_2B_Reconciliation" / f"2B_Recon_{gstin}_{fp}.csv"
        g3b_dir = period_dir / "07_GSTR3B_Draft"
        g3b_dir.mkdir(parents=True, exist_ok=True)
        exc_dir = period_dir / "03_Exceptions"

        if not snap_manifest.exists():
            record_stage_issue(exc_dir, GSTR3B_ISSUE, "MISSING_GSTR1_SNAPSHOT", {
                "missing_file": str(snap_manifest),
                "action": "Freeze GSTR-1 (gstr1_builder.py) for this period first",
            })
            rows.append({
                "client_code": code, "legal_name": name, "gstin": gstin, "filing_frequency": freq,
                "client_email": email, "period": period, "status": "MISSING_GSTR1_SNAPSHOT",
                "outward_taxable": 0.0, "outward_tax_total": 0.0, "eligible_itc_total": 0.0,
                "net_cash_challan_payable": 0.0, "challan_igst": 0.0, "challan_cgst": 0.0,
                "challan_sgst": 0.0, "challan_cess": 0.0, "rcm_cash_payable": 0.0,
                "closing_itc_total": 0.0,
            })
            continue

        manifest = json.loads(snap_manifest.read_text(encoding="utf-8"))
        clear_stage_issue(exc_dir, GSTR3B_ISSUE)
        g1_totals = manifest["snapshots"][-1]["totals"]

        out_taxable = round(float(g1_totals.get("net_taxable", 0.0)), 2)
        liab_i = round(float(g1_totals.get("net_igst", 0.0)), 2)
        liab_c = round(float(g1_totals.get("net_cgst", 0.0)), 2)
        liab_s = round(float(g1_totals.get("net_sgst", 0.0)), 2)
        liab_cs = round(float(g1_totals.get("net_cess", 0.0)), 2)
        out_tax_total = round(liab_i + liab_c + liab_s + liab_cs, 2)

        # Load reconciled eligible ITC from Step 6
        itc_2b_i = itc_2b_c = itc_2b_s = itc_2b_cs = 0.0
        if recon_csv.exists():
            rdf = pd.read_csv(recon_csv)
            if not rdf.empty:
                itc_2b_i = round(float(rdf["igst_claimable"].sum()), 2)
                itc_2b_c = round(float(rdf["cgst_claimable"].sum()), 2)
                itc_2b_s = round(float(rdf["sgst_claimable"].sum()), 2)
                itc_2b_cs = round(float(rdf["cess_claimable"].sum()), 2)

        ldg = ledgers.get(gstin, {})
        open_i = float(ldg.get("open_itc_igst", 0.0))
        open_c = float(ldg.get("open_itc_cgst", 0.0))
        open_s = float(ldg.get("open_itc_sgst", 0.0))
        open_cs = float(ldg.get("open_itc_cess", 0.0))
        cash_i = float(ldg.get("open_cash_igst", 0.0))
        cash_c = float(ldg.get("open_cash_cgst", 0.0))
        cash_s = float(ldg.get("open_cash_sgst", 0.0))
        cash_cs = float(ldg.get("open_cash_cess", 0.0))
        rcm_cash = float(ldg.get("rcm_tax_payable", 0.0))
        reversal = float(ldg.get("itc_reversal_rule42_43", 0.0))

        # Deduct Rule 42/43 reversals proportionally from current ITC
        gross_curr_itc = itc_2b_i + itc_2b_c + itc_2b_s + itc_2b_cs
        if reversal > 0 and gross_curr_itc > 0:
            ratio = max(0.0, (gross_curr_itc - reversal) / gross_curr_itc)
            itc_2b_i = round(itc_2b_i * ratio, 2)
            itc_2b_c = round(itc_2b_c * ratio, 2)
            itc_2b_s = round(itc_2b_s * ratio, 2)
            itc_2b_cs = round(itc_2b_cs * ratio, 2)

        setoff = compute_gst_itc_setoff(
            liab_igst=liab_i, liab_cgst=liab_c, liab_sgst=liab_s, liab_cess=liab_cs,
            avail_igst=open_i + itc_2b_i,
            avail_cgst=open_c + itc_2b_c,
            avail_sgst=open_s + itc_2b_s,
            avail_cess=open_cs + itc_2b_cs,
            cash_igst=cash_i, cash_cgst=cash_c, cash_sgst=cash_s, cash_cess=cash_cs,
            rcm_cash=rcm_cash,
        )

        eligible_total = round(itc_2b_i + itc_2b_c + itc_2b_s + itc_2b_cs, 2)
        closing_itc_total = round(
            setoff["closing_itc_igst"] + setoff["closing_itc_cgst"] + setoff["closing_itc_sgst"] + setoff["closing_itc_cess"], 2
        )
        status = "CHALLAN_DUE" if setoff["net_cash_challan_payable"] > 0 else "ZERO_CASH_ITC_COVERED"

        draft_payload: Gstr3bDraft = {
            "gstin": gstin,
            "legal_name": name,
            "fp": fp,
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "table_3_1_outward": {
                "taxable_value": out_taxable,
                "igst": liab_i, "cgst": liab_c, "sgst": liab_s, "cess": liab_cs,
                "rcm_cash_payable": rcm_cash,
            },
            "table_4_eligible_itc": {
                "current_2b_igst": itc_2b_i, "current_2b_cgst": itc_2b_c,
                "current_2b_sgst": itc_2b_s, "current_2b_cess": itc_2b_cs,
                "opening_itc_igst": open_i, "opening_itc_cgst": open_c,
                "opening_itc_sgst": open_s, "opening_itc_cess": open_cs,
                "rule_42_43_reversal": reversal,
            },
            "table_6_1_payment_setoff": setoff,
        }
        draft_json_path = g3b_dir / f"GSTR3B_Draft_{gstin}_{fp}.json"
        draft_json_path.write_text(json.dumps(draft_payload, indent=2), encoding="utf-8")

        rows.append({
            "client_code": code,
            "legal_name": name,
            "gstin": gstin,
            "filing_frequency": freq,
            "client_email": email,
            "period": period,
            "status": status,
            "outward_taxable": out_taxable,
            "outward_tax_total": out_tax_total,
            "eligible_itc_total": eligible_total,
            "net_cash_challan_payable": setoff["net_cash_challan_payable"],
            "challan_igst": setoff["challan_igst"],
            "challan_cgst": setoff["challan_cgst"],
            "challan_sgst": setoff["challan_sgst"],
            "challan_cess": setoff["challan_cess"],
            "rcm_cash_payable": setoff["rcm_cash_payable"],
            "closing_itc_total": closing_itc_total,
        })

    summary_df = pd.DataFrame(rows)
    out_csv = report_paths.period_report(period, report_paths.GSTR3B, f"gstr3b_challan_summary_{period}.csv")
    summary_df.to_csv(out_csv, index=False)

    print(f"\n=== STEP 9-10 GSTR-3B LIABILITY & CHALLAN SUMMARY | Period: {period} ===\n")
    disp = summary_df[["client_code", "legal_name", "outward_tax_total", "eligible_itc_total", "net_cash_challan_payable", "status"]].copy()
    disp["legal_name"] = disp["legal_name"].str[:20]
    print(disp.to_string(index=False))

    tot_challan = round(summary_df["net_cash_challan_payable"].sum(), 2)
    due_clients = int((summary_df["net_cash_challan_payable"] > 0).sum())
    print(f"\n[Practice Challan Totals] {due_clients} client(s) have cash payable | Total PMT-06 Cash: Rs. {tot_challan:,.2f}")
    print(f"[Saved] Consolidated GSTR-3B & Challan sheet: {out_csv}\n")
    return summary_df

def send_challan_approval_emails(
    summary_df: pd.DataFrame,
    period: str,
    dry_run: bool = False,
    include_zero_cash: bool = False,
) -> None:
    load_env_if_needed()
    sender_email = os.environ.get("GMAIL_SENDER", "").strip()
    app_password = os.environ.get("GMAIL_APP_PASSWORD", "").replace(" ", "").strip()

    if not dry_run and (not sender_email or not app_password):
        raise RuntimeError("Set GMAIL_SENDER and GMAIL_APP_PASSWORD in .env or environment variables first.")

    log_path = report_paths.period_report(period, report_paths.NOTIFICATIONS, f"sent_challan_alerts_log_{period}.csv")
    already_sent: set[str] = set()
    if log_path.exists():
        with open(log_path, encoding="utf-8-sig") as lf:
            for row in csv.DictReader(lf):
                already_sent.add(row.get("gstin", "").strip().upper())

    valid_statuses = {"CHALLAN_DUE", "ZERO_CASH_ITC_COVERED"} if include_zero_cash else {"CHALLAN_DUE"}
    targets = summary_df[summary_df["status"].isin(valid_statuses)].copy()

    if targets.empty:
        print("No clients match the alert criteria for GSTR-3B challan approval.")
        return

    context = ssl.create_default_context()
    server: smtplib.SMTP_SSL | None = None
    if not dry_run:
        server = smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, context=context)
        server.login(sender_email, app_password)

    sent_cnt = 0
    skip_cnt = 0

    try:
        log_exists = log_path.exists()
        with open(log_path, mode="a", newline="", encoding="utf-8") as log_file:
            writer = csv.DictWriter(
                log_file,
                fieldnames=["timestamp", "client_code", "gstin", "client_email", "net_cash_payable", "status"],
            )
            if not log_exists:
                writer.writeheader()

            for _, r in targets.iterrows():
                code = r["client_code"]
                name = r["legal_name"]
                gstin = r["gstin"]
                to_email = str(r["client_email"]).strip()
                net_cash = float(r["net_cash_challan_payable"])

                if not to_email or "@" not in to_email:
                    print(f"[SKIP] {code} ({name}): Missing/invalid client email")
                    skip_cnt += 1
                    continue

                if gstin in already_sent:
                    print(f"[SKIP] {code} ({name}): Challan approval alert already sent for {period}")
                    skip_cnt += 1
                    continue

                msg = EmailMessage()
                if net_cash > 0:
                    msg["Subject"] = f"Approval Required: GSTR-3B Tax & Challan Summary ({period}) | Rs. {net_cash:,.2f} Payable | {name}"
                    action_line = (
                        f"Net Cash Challan (PMT-06) Payable: Rs. {net_cash:,.2f}\n"
                        f"  - IGST Cash: Rs. {r['challan_igst']:,.2f}\n"
                        f"  - CGST Cash: Rs. {r['challan_cgst']:,.2f}\n"
                        f"  - SGST Cash: Rs. {r['challan_sgst']:,.2f}\n"
                        f"  - Cess Cash: Rs. {r['challan_cess']:,.2f}\n"
                        f"  - RCM Cash : Rs. {r['rcm_cash_payable']:,.2f}\n\n"
                        f"Please reply 'APPROVED' to confirm these figures and arrange fund transfer / challan payment "
                        f"so we can complete GSTR-3B filing before the due date."
                    )
                else:
                    msg["Subject"] = f"For Approval: GSTR-3B Summary ({period}) | Rs. 0.00 Cash Payable | {name}"
                    action_line = (
                        f"Net Cash Challan (PMT-06) Payable: Rs. 0.00 (Fully covered by eligible ITC)\n"
                        f"Closing ITC Carry-Forward: Rs. {r['closing_itc_total']:,.2f}\n\n"
                        f"Please reply 'APPROVED' so we can proceed with final GSTR-3B filing."
                    )

                msg["From"] = f"{PRACTICE_NAME} <{sender_email or 'preview@gmail.com'}>"
                msg["To"] = to_email
                msg.set_content(
                    f"Dear {name} (GSTIN: {gstin}),\n\n"
                    f"We have completed your GSTR-1 and GSTR-2B reconciliation for the return period {period}. "
                    f"Here is your GSTR-3B summary for review and payment approval:\n\n"
                    f"  - Outward Taxable Turnover : Rs. {r['outward_taxable']:,.2f}\n"
                    f"  - Gross Outward Tax (GSTR-1): Rs. {r['outward_tax_total']:,.2f}\n"
                    f"  - Eligible ITC (GSTR-2B)    : Rs. {r['eligible_itc_total']:,.2f}\n"
                    f"------------------------------------------------------------\n"
                    f"{action_line}\n\n"
                    f"Regards,\n{PRACTICE_NAME}"
                )

                if dry_run:
                    print(f"[DRY RUN] To: {to_email} | {code} ({name[:20]}) | Net Cash: Rs. {net_cash:,.2f}")
                else:
                    assert server is not None  # server is always connected when not a dry run
                    server.send_message(msg)
                    writer.writerow({
                        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "client_code": code,
                        "gstin": gstin,
                        "client_email": to_email,
                        "net_cash_payable": net_cash,
                        "status": "SENT",
                    })
                    print(f"[SENT] {code} -> {name} <{to_email}> | Challan: Rs. {net_cash:,.2f}")
                    sent_cnt += 1
                    time.sleep(DELAY_SECONDS)
    finally:
        if server:
            server.quit()

    print(f"\nChallan Alerts Done! Sent: {sent_cnt} | Skipped: {skip_cnt}")

def main() -> None:
    setup_logging()
    target_period = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("--") else DEFAULT_PERIOD
    send_flag = "--send-alerts" in sys.argv
    dry_flag = "--dry-run" in sys.argv
    all_clients_flag = "--include-zero-cash" in sys.argv

    df_3b = build_gstr3b_and_challans(target_period)
    if send_flag or dry_flag:
        send_challan_approval_emails(
            df_3b,
            period=target_period,
            dry_run=dry_flag,
            include_zero_cash=all_clients_flag,
        )


if __name__ == "__main__":
    main()
