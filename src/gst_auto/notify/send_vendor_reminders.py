import csv
import os
import smtplib
import socket
import ssl
import sys
import time
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from typing import Literal

import pandas as pd

from gst_auto.core import data_paths, report_paths
from gst_auto.core.log_config import setup_logging
from gst_auto.core.workspace import ENV_FILE

# Force IPv4 (AF_INET) so Indian mobile hotspots don't hang on IPv6 routes
_orig_getaddrinfo = socket.getaddrinfo
_AddrInfo = list[
    tuple[Literal[socket.AddressFamily.AF_INET], socket.SocketKind, int, str, tuple[str, int]]
    | tuple[
        Literal[socket.AddressFamily.AF_INET6],
        socket.SocketKind,
        int,
        str,
        tuple[str, int, int, int] | tuple[int, bytes],
    ]
]
def _ipv4_only_getaddrinfo(
    host: bytes | str | None,
    port: bytes | str | int | None,
    family: int = 0,
    type: int = 0,
    proto: int = 0,
    flags: int = 0,
) -> _AddrInfo:
    return _orig_getaddrinfo(host, port, socket.AF_INET, type, proto, flags)
socket.getaddrinfo = _ipv4_only_getaddrinfo

DEFAULT_PERIOD = "11-2026"
PRACTICE_NAME = "Your Accounting Practice"  # Customize your firm name
VENDOR_MASTER_CSV = data_paths.data_file("vendor_master.csv")
CLIENT_MASTER_CSV = data_paths.data_file("client_master.csv")
SMTP_HOST = "gmail.com"
SMTP_PORT = 465
DELAY_SECONDS = 2.0

def load_env_if_needed() -> None:
    env_path = ENV_FILE
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())

def load_client_cc_map() -> dict[str, str]:
    """Maps client_gstin -> client_email so clients can optionally be CC'd."""
    cc_map: dict[str, str] = {}
    if CLIENT_MASTER_CSV.exists():
        with open(CLIENT_MASTER_CSV, encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                gstin = row.get("gstin", "").strip().upper()
                email = row.get("client_email", "").strip()
                if gstin and email:
                    cc_map[gstin] = email
    return cc_map

def sync_and_load_vendor_master(followup_df: pd.DataFrame) -> dict[str, dict[str, str]]:
    """
    Loads vendor_master.csv and auto-appends any newly seen supplier GSTINs
    from vendor_itc_followup_{period}.csv so you only fill emails once.
    """
    existing: dict[str, dict[str, str]] = {}
    if VENDOR_MASTER_CSV.exists():
        with open(VENDOR_MASTER_CSV, encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                sgstin = row.get("supplier_gstin", "").strip().upper()
                if sgstin:
                    existing[sgstin] = {
                        "supplier_gstin": sgstin,
                        "supplier_name": row.get("supplier_name", "").strip(),
                        "supplier_email": row.get("supplier_email", "").strip(),
                    }

    newly_added = 0
    for _, r in followup_df.iterrows():
        sgstin = str(r.get("supplier_gstin", "")).strip().upper()
        sname = str(r.get("supplier_name", "")).strip()
        if sgstin and sgstin != "NAN" and sgstin not in existing:
            existing[sgstin] = {
                "supplier_gstin": sgstin,
                "supplier_name": sname,
                "supplier_email": "",
            }
            newly_added += 1

    if newly_added > 0 or not VENDOR_MASTER_CSV.exists():
        with open(VENDOR_MASTER_CSV, mode="w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=["supplier_gstin", "supplier_name", "supplier_email"])
            writer.writeheader()
            for item in sorted(existing.values(), key=lambda x: x["supplier_gstin"]):
                writer.writerow(item)
        if newly_added > 0:
            print(f"[Vendor Master] Added {newly_added} new supplier GSTIN(s) to {VENDOR_MASTER_CSV.name}.")

    return existing

def format_invoice_lines(group_df: pd.DataFrame) -> str:
    lines: list[str] = []
    for idx, (_, r) in enumerate(group_df.iterrows(), start=1):
        status_label = (
            "Missing in GSTR-2B"
            if r["recon_status"] == "IN_BOOKS_NOT_IN_2B"
            else f"Value/Tax Mismatch (Books Tax: Rs.{r['tax_books']:.2f} vs 2B Tax: Rs.{r['tax_2b']:.2f})"
        )
        lines.append(
            f"  {idx}. Invoice No: {r['invoice_no']} | Date: {r['invoice_date']} | "
            f"Taxable: Rs.{r['taxable_books']:,.2f} | GST: Rs.{r['tax_books']:,.2f} -> [{status_label}]"
        )
    return "\n".join(lines)

def send_vendor_itc_reminders(period: str = DEFAULT_PERIOD, dry_run: bool = False, cc_client: bool = False) -> None:
    load_env_if_needed()
    sender_email = os.environ.get("GMAIL_SENDER", "").strip()
    app_password = os.environ.get("GMAIL_APP_PASSWORD", "").replace(" ", "").strip()

    if not dry_run and (not sender_email or not app_password):
        raise RuntimeError("Set GMAIL_SENDER and GMAIL_APP_PASSWORD in .env or environment variables first.")

    followup_path = report_paths.period_report(period, report_paths.GSTR2B, f"vendor_itc_followup_{period}.csv")
    if not followup_path.exists():
        raise FileNotFoundError(
            f"Missing {followup_path}. Run 'python step6_2b_reconciler.py {period}' first."
        )

    df = pd.read_csv(followup_path, dtype={"supplier_gstin": str, "client_gstin": str, "invoice_no": str})
    if df.empty:
        print(f"No vendor discrepancies found in {followup_path.name}.")
        return

    vendor_map = sync_and_load_vendor_master(df)
    client_cc_map = load_client_cc_map() if cc_client else {}

    log_path = report_paths.period_report(period, report_paths.NOTIFICATIONS, f"sent_vendor_reminders_log_{period}.csv")
    already_sent: set[str] = set()
    if log_path.exists():
        with open(log_path, encoding="utf-8-sig") as lf:
            for row in csv.DictReader(lf):
                key = f"{row.get('client_gstin', '').strip().upper()}|{row.get('supplier_gstin', '').strip().upper()}"
                already_sent.add(key)

    grouped = df.groupby(["client_code", "client_name", "client_gstin", "supplier_gstin"], dropna=False)

    context = ssl.create_default_context()
    server: smtplib.SMTP_SSL | None = None
    if not dry_run:
        server = smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, context=context)
        server.login(sender_email, app_password)

    sent_count = 0
    skipped_count = 0

    try:
        log_exists = log_path.exists()
        with open(log_path, mode="a", newline="", encoding="utf-8") as log_file:
            writer = csv.DictWriter(
                log_file,
                fieldnames=[
                    "timestamp", "client_code", "client_gstin", "supplier_gstin",
                    "supplier_email", "invoice_count", "itc_at_risk", "status"
                ],
            )
            if not log_exists:
                writer.writeheader()

            for (c_code, c_name, c_gstin, s_gstin), group in grouped:
                s_gstin = str(s_gstin).strip().upper()
                c_gstin = str(c_gstin).strip().upper()
                pair_key = f"{c_gstin}|{s_gstin}"

                vendor_info = vendor_map.get(s_gstin, {})
                to_email = vendor_info.get("supplier_email", "").strip()
                s_name = vendor_info.get("supplier_name") or str(group["supplier_name"].iloc[0] or s_gstin).strip()

                if not to_email or "@" not in to_email:
                    print(f"[SKIP] Client {c_code} -> Vendor {s_gstin} ({s_name[:22]}): Add email in vendor_master.csv")
                    skipped_count += 1
                    continue

                if pair_key in already_sent:
                    print(f"[SKIP] Client {c_code} -> Vendor {s_gstin}: Already notified for {period}")
                    skipped_count += 1
                    continue

                itc_at_risk = round(group["tax_diff_books_minus_2b"].clip(lower=0).sum(), 2)
                invoice_block = format_invoice_lines(group)

                msg = EmailMessage()
                msg["Subject"] = (
                    f"GST ITC Reconciliation ({period}): Missing/Mismatched Invoices for {c_name} ({c_gstin})"
                )
                msg["From"] = f"{PRACTICE_NAME} <{sender_email or 'preview@gmail.com'}>"
                msg["To"] = to_email
                if cc_client and c_gstin in client_cc_map:
                    msg["Cc"] = client_cc_map[c_gstin]

                msg.set_content(
                    f"Dear {s_name} (GSTIN: {s_gstin}),\n\n"
                    f"While reconciling GSTR-2B for our client {c_name} (GSTIN: {c_gstin}) for the return period "
                    f"{period}, we noticed the following invoice(s) totaling Rs. {itc_at_risk:,.2f} in GST ITC "
                    f"are either not yet reflecting in GSTR-2B or have a value/tax mismatch:\n\n"
                    f"{invoice_block}\n\n"
                    f"Kindly upload/amend these invoice details in your upcoming GSTR-1 / IFF filing at the earliest "
                    f"so input tax credit can be claimed smoothly.\n\n"
                    f"If already filed, please reply with the ARN or amended invoice details.\n\n"
                    f"Regards,\n{PRACTICE_NAME}"
                )

                if dry_run:
                    print(f"[DRY RUN] To: {to_email} | Client: {c_code} | Vendor: {s_gstin} | Invoices: {len(group)} | ITC: Rs.{itc_at_risk:,.2f}")
                elif server is not None:
                    server.send_message(msg)
                    writer.writerow({
                        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "client_code": c_code,
                        "client_gstin": c_gstin,
                        "supplier_gstin": s_gstin,
                        "supplier_email": to_email,
                        "invoice_count": len(group),
                        "itc_at_risk": itc_at_risk,
                        "status": "SENT",
                    })
                    print(f"[SENT] Client {c_code} -> Vendor {s_gstin} <{to_email}> ({len(group)} inv | Rs.{itc_at_risk:,.2f})")
                    sent_count += 1
                    time.sleep(DELAY_SECONDS)
    finally:
        if server:
            server.quit()

    print(f"\nDone! Vendor Emails Sent: {sent_count} | Skipped: {skipped_count}")

def main() -> None:
    setup_logging()
    target_period = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("--") else DEFAULT_PERIOD
    is_dry_run = "--dry-run" in sys.argv
    cc_flag = "--cc-client" in sys.argv
    send_vendor_itc_reminders(target_period, dry_run=is_dry_run, cc_client=cc_flag)


if __name__ == "__main__":
    main()
