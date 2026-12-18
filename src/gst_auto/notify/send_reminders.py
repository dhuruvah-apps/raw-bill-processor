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

from gst_auto.core import report_paths
from gst_auto.core.log_config import setup_logging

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
SMTP_HOST = "gmail.com"
SMTP_PORT = 465
DELAY_SECONDS = 2.0  # Gentle pacing between emails


def send_batch_reminders(period: str = DEFAULT_PERIOD, dry_run: bool = False) -> None:
    sender_email = os.environ.get("GMAIL_SENDER", "").strip()
    app_password = os.environ.get("GMAIL_APP_PASSWORD", "").replace(" ", "").strip()

    if not dry_run and (not sender_email or not app_password):
        raise RuntimeError(
            "Set GMAIL_SENDER and GMAIL_APP_PASSWORD environment variables before sending."
        )

    csv_path = report_paths.period_report(period, report_paths.INTAKE, f"pending_reminders_{period}.csv")
    if not csv_path.exists():
        raise FileNotFoundError(
            f"Missing {csv_path}. Run 'python intake_status.py {period}' first."
        )

    log_path = report_paths.period_report(period, report_paths.NOTIFICATIONS, f"sent_reminders_log_{period}.csv")
    already_sent: set[str] = set()
    if log_path.exists():
        with open(log_path, encoding="utf-8-sig") as lf:
            for row in csv.DictReader(lf):
                already_sent.add(row.get("gstin", "").strip().upper())

    with open(csv_path, encoding="utf-8-sig") as f:
        pending_rows = list(csv.DictReader(f))

    if not pending_rows:
        print(f"No pending clients found in {csv_path.name}.")
        return

    context = ssl.create_default_context()
    sent_count = 0
    skipped_count = 0

    server: smtplib.SMTP_SSL | None = None
    if not dry_run:
        server = smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, context=context)
        server.login(sender_email, app_password)

    try:
        log_exists = log_path.exists()
        with open(log_path, mode="a", newline="", encoding="utf-8") as log_file:
            writer = csv.DictWriter(
                log_file, fieldnames=["timestamp", "client_code", "gstin", "client_email", "status"]
            )
            if not log_exists:
                writer.writeheader()

            for row in pending_rows:
                code = row.get("client_code", "").strip()
                name = row.get("legal_name", "").strip()
                gstin = row.get("gstin", "").strip().upper()
                to_email = row.get("client_email", "").strip()
                reminder_body = row.get("reminder_text", "").strip()

                if not to_email or "@" not in to_email:
                    print(f"[SKIP] {code} ({name}) -> Missing/invalid email")
                    skipped_count += 1
                    continue

                if gstin in already_sent:
                    print(f"[SKIP] {code} ({name}) -> Already reminded for {period}")
                    skipped_count += 1
                    continue

                msg = EmailMessage()
                msg["Subject"] = f"Action Required: GST Data & Bills for {period} | {name} ({gstin})"
                msg["From"] = f"{PRACTICE_NAME} <{sender_email or 'preview@gmail.com'}>"
                msg["To"] = to_email
                msg.set_content(
                    f"{reminder_body}\n\n"
                    f"Accepted Formats: Excel (.xlsx/.xls), CSV, PDF invoices, or clear photos/scans of bills.\n"
                    f"Reply directly to this email with your attachments or upload them to your shared folder.\n\n"
                    f"Regards,\n{PRACTICE_NAME}"
                )

                if dry_run:
                    print(f"[DRY RUN] Would email {to_email} | Subject: {msg['Subject']}")
                elif server is not None:
                    server.send_message(msg)
                    writer.writerow({
                        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "client_code": code,
                        "gstin": gstin,
                        "client_email": to_email,
                        "status": "SENT",
                    })
                    print(f"[SENT] {code} -> {name} <{to_email}>")
                    sent_count += 1
                    time.sleep(DELAY_SECONDS)
    finally:
        if server:
            server.quit()

    print(f"\nDone! Sent: {sent_count} | Skipped: {skipped_count}")


def main() -> None:
    setup_logging()
    target_period = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_PERIOD
    is_dry_run = "--dry-run" in sys.argv
    send_batch_reminders(target_period, dry_run=is_dry_run)


if __name__ == "__main__":
    main()
