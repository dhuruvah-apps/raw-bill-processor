import csv
import logging
import os
import smtplib
import sys
import time
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path

import pandas as pd

from gst_auto.core import app_settings, data_paths, report_paths
from gst_auto.core.log_config import audit, setup_logging
from gst_auto.core.mail import gmail_credentials, open_smtp, practice_name
from gst_auto.core.workspace import ENV_FILE
from gst_auto.models import ReminderResult, VendorReminderTarget

logger = logging.getLogger(__name__)
VENDOR_MASTER_CSV = data_paths.data_file("vendor_master.csv")
CLIENT_MASTER_CSV = data_paths.data_file("client_master.csv")

# What a vendor reminder run does with each client and vendor pair
SEND = "SEND"
NO_EMAIL = "NO_EMAIL"
ALREADY_SENT = "ALREADY_SENT"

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
            logger.info("[Vendor Master] Added %s new supplier GSTIN(s) to %s.", newly_added, VENDOR_MASTER_CSV.name)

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

def _followup_file(period: str) -> Path:
    path = report_paths.period_report(period, report_paths.GSTR2B, f"vendor_itc_followup_{period}.csv")
    if not path.exists():
        raise FileNotFoundError(f"Missing {path}. Run the GSTR-2B reconciliation for {period} first.")
    return path


def _read_followup(path: Path) -> pd.DataFrame:
    return pd.read_csv(path, dtype={"supplier_gstin": str, "client_gstin": str, "invoice_no": str})


def read_vendor_master() -> dict[str, dict[str, str]]:
    """The vendors' names and e-mail addresses from vendor_master.csv. Reads only."""
    vendors: dict[str, dict[str, str]] = {}
    if VENDOR_MASTER_CSV.exists():
        with open(VENDOR_MASTER_CSV, encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                gstin = row.get("supplier_gstin", "").strip().upper()
                if gstin:
                    vendors[gstin] = {
                        "supplier_gstin": gstin, "supplier_name": row.get("supplier_name", "").strip(),
                        "supplier_email": row.get("supplier_email", "").strip(),
                    }
    return vendors


def _already_notified(period: str) -> set[str]:
    """The ``client GSTIN|vendor GSTIN`` pairs already emailed for the period."""
    log_path = report_paths.period_report(period, report_paths.NOTIFICATIONS, f"sent_vendor_reminders_log_{period}.csv")
    pairs: set[str] = set()
    if log_path.exists():
        with open(log_path, encoding="utf-8-sig") as lf:
            for row in csv.DictReader(lf):
                pairs.add(f"{row.get('client_gstin', '').strip().upper()}|{row.get('supplier_gstin', '').strip().upper()}")
    return pairs


def _decide(email: str, pair_key: str, already_sent: set[str]) -> str:
    if not email or "@" not in email:
        return NO_EMAIL
    return ALREADY_SENT if pair_key in already_sent else SEND


def plan_vendor_reminders(period: str | None = None) -> list[VendorReminderTarget]:
    """Which vendors a reminder run would email for the period, one per client and vendor, and which it would skip and why.
    Sends and writes nothing."""
    period = period or app_settings.default_period()
    frame = _read_followup(_followup_file(period))
    if frame.empty:
        return []
    vendors = read_vendor_master()
    already_sent = _already_notified(period)
    targets: list[VendorReminderTarget] = []
    for (c_code, c_name, c_gstin, s_gstin), group in frame.groupby(["client_code", "client_name", "client_gstin", "supplier_gstin"], dropna=False):
        supplier = str(s_gstin).strip().upper()
        client_gstin = str(c_gstin).strip().upper()
        info = vendors.get(supplier, {})
        email = info.get("supplier_email", "").strip()
        name = info.get("supplier_name") or str(group["supplier_name"].iloc[0] or supplier).strip()
        targets.append(VendorReminderTarget(
            client_code=str(c_code), client_name=str(c_name), client_gstin=client_gstin, supplier_gstin=supplier, supplier_name=name,
            supplier_email=email, invoices=len(group), itc_at_risk=round(float(group["tax_diff_books_minus_2b"].clip(lower=0).sum()), 2),
            action=_decide(email, f"{client_gstin}|{supplier}", already_sent),
        ))
    return targets


def send_vendor_itc_reminders(period: str | None = None, dry_run: bool = False, cc_client: bool = False) -> ReminderResult:
    """Email each vendor about the invoices a client booked that GSTR-2B does not show or shows differently. A vendor is
    emailed once per client and period. An email that fails is reported and not recorded, so the next run tries it again."""
    period = period or app_settings.default_period()
    load_env_if_needed()
    sender_email, app_password = gmail_credentials()

    if not dry_run and (not sender_email or not app_password):
        raise RuntimeError("Set GMAIL_SENDER and GMAIL_APP_PASSWORD in .env or environment variables first.")

    followup_path = _followup_file(period)
    df = _read_followup(followup_path)
    if df.empty:
        logger.info("No vendor discrepancies found in %s.", followup_path.name)
        return ReminderResult(0, 0)

    vendor_map = sync_and_load_vendor_master(df)
    client_cc_map = load_client_cc_map() if cc_client else {}

    log_path = report_paths.period_report(period, report_paths.NOTIFICATIONS, f"sent_vendor_reminders_log_{period}.csv")
    already_sent = _already_notified(period)

    grouped = df.groupby(["client_code", "client_name", "client_gstin", "supplier_gstin"], dropna=False)

    server: smtplib.SMTP_SSL | None = None
    if not dry_run:
        server = open_smtp(sender_email, app_password)

    sent_count = 0
    skipped_count = 0
    failed: list[tuple[str, str]] = []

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
                    logger.warning(
                        "[SKIP] Client %s -> Vendor %s (%s): Add email in vendor_master.csv", c_code, s_gstin, s_name[:22],
                    )
                    skipped_count += 1
                    continue

                if pair_key in already_sent:
                    logger.info("[SKIP] Client %s -> Vendor %s: Already notified for %s", c_code, s_gstin, period)
                    skipped_count += 1
                    continue

                itc_at_risk = round(group["tax_diff_books_minus_2b"].clip(lower=0).sum(), 2)
                invoice_block = format_invoice_lines(group)

                msg = EmailMessage()
                msg["Subject"] = (
                    f"GST ITC Reconciliation ({period}): Missing/Mismatched Invoices for {c_name} ({c_gstin})"
                )
                msg["From"] = f"{practice_name()} <{sender_email or 'preview@gmail.com'}>"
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
                    f"Regards,\n{practice_name()}"
                )

                if dry_run:
                    logger.info(
                        "[DRY RUN] To: %s | Client: %s | Vendor: %s | Invoices: %s | ITC: Rs.%s",
                        to_email, c_code, s_gstin, len(group), f"{itc_at_risk:,.2f}",
                    )
                elif server is not None:
                    try:
                        server.send_message(msg)
                    except (smtplib.SMTPException, OSError) as exc:
                        logger.error("[FAILED] Client %s -> Vendor %s <%s>: %s", c_code, s_gstin, to_email, exc)
                        failed.append((f"{c_code} -> {s_name} ({s_gstin})", str(exc)))
                        continue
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
                    logger.info(
                        "[SENT] Client %s -> Vendor %s <%s> (%s inv | Rs.%s)",
                        c_code, s_gstin, to_email, len(group), f"{itc_at_risk:,.2f}",
                    )
                    sent_count += 1
                    time.sleep(app_settings.number("email_delay_seconds"))
    finally:
        if server:
            server.quit()

    logger.info("Done! Vendor Emails Sent: %s | Skipped: %s%s", sent_count, skipped_count, f" | Failed: {len(failed)}" if failed else "")
    if not dry_run:
        audit("vendor reminders sent", period=period, sent=sent_count, skipped=skipped_count, failed=len(failed))
    return ReminderResult(sent_count, skipped_count, failed)

def main() -> None:
    setup_logging()
    target_period = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("--") else None
    is_dry_run = "--dry-run" in sys.argv
    cc_flag = "--cc-client" in sys.argv
    send_vendor_itc_reminders(target_period, dry_run=is_dry_run, cc_client=cc_flag)


if __name__ == "__main__":
    main()
