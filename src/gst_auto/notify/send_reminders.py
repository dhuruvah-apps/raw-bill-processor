import csv
import smtplib
import socket
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from typing import Literal

from gst_auto.core import report_paths
from gst_auto.core.log_config import setup_logging
from gst_auto.core.mail import gmail_credentials, open_smtp, practice_name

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
DELAY_SECONDS = 2.0  # Gentle pacing between emails

# What a reminder run does with each client
SEND = "SEND"
NO_EMAIL = "NO_EMAIL"
ALREADY_SENT = "ALREADY_SENT"


@dataclass(frozen=True)
class ReminderTarget:
    code: str
    name: str
    gstin: str
    email: str
    action: str  # SEND, NO_EMAIL or ALREADY_SENT


@dataclass(frozen=True)
class ReminderResult:
    sent: int
    skipped: int
    failed: list[tuple[str, str]] = field(default_factory=list)  # (client, why the email could not be sent)


def _pending_csv(period: str) -> Path:
    path = report_paths.period_report(period, report_paths.INTAKE, f"pending_reminders_{period}.csv")
    if not path.exists():
        raise FileNotFoundError(f"Missing {path}. Run 'python intake_status.py {period}' first.")
    return path


def _sent_log(period: str) -> Path:
    return report_paths.period_report(period, report_paths.NOTIFICATIONS, f"sent_reminders_log_{period}.csv")


def _already_sent(log_path: Path) -> set[str]:
    sent: set[str] = set()
    if log_path.exists():
        with open(log_path, encoding="utf-8-sig") as lf:
            for row in csv.DictReader(lf):
                sent.add(row.get("gstin", "").strip().upper())
    return sent


def _decide(row: dict[str, str], already_sent: set[str]) -> str:
    email = row.get("client_email", "").strip()
    if not email or "@" not in email:
        return NO_EMAIL
    if row.get("gstin", "").strip().upper() in already_sent:
        return ALREADY_SENT
    return SEND


def plan_reminders(period: str = DEFAULT_PERIOD) -> list[ReminderTarget]:
    """Who a reminder run would email, and who it would skip and why. Sends nothing."""
    with open(_pending_csv(period), encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    already_sent = _already_sent(_sent_log(period))
    return [
        ReminderTarget(
            row.get("client_code", "").strip(), row.get("legal_name", "").strip(),
            row.get("gstin", "").strip().upper(), row.get("client_email", "").strip(), _decide(row, already_sent),
        )
        for row in rows
    ]


def send_batch_reminders(period: str = DEFAULT_PERIOD, dry_run: bool = False) -> ReminderResult:
    sender_email, app_password = gmail_credentials()

    if not dry_run and (not sender_email or not app_password):
        raise RuntimeError(
            "Set GMAIL_SENDER and GMAIL_APP_PASSWORD environment variables before sending."
        )

    csv_path = _pending_csv(period)
    log_path = _sent_log(period)
    already_sent = _already_sent(log_path)

    with open(csv_path, encoding="utf-8-sig") as f:
        pending_rows = list(csv.DictReader(f))

    if not pending_rows:
        print(f"No pending clients found in {csv_path.name}.")
        return ReminderResult(0, 0)

    sent_count = 0
    skipped_count = 0
    failed: list[tuple[str, str]] = []

    server: smtplib.SMTP_SSL | None = None
    if not dry_run:
        server = open_smtp(sender_email, app_password)
    firm = practice_name()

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

                decision = _decide(row, already_sent)
                if decision == NO_EMAIL:
                    print(f"[SKIP] {code} ({name}) -> Missing/invalid email")
                    skipped_count += 1
                    continue

                if decision == ALREADY_SENT:
                    print(f"[SKIP] {code} ({name}) -> Already reminded for {period}")
                    skipped_count += 1
                    continue

                msg = EmailMessage()
                msg["Subject"] = f"Action Required: GST Data & Bills for {period} | {name} ({gstin})"
                msg["From"] = f"{firm} <{sender_email or 'preview@gmail.com'}>"
                msg["To"] = to_email
                msg.set_content(
                    f"{reminder_body}\n\n"
                    f"Accepted Formats: Excel (.xlsx/.xls), CSV, PDF invoices, or clear photos/scans of bills.\n"
                    f"Reply directly to this email with your attachments or upload them to your shared folder.\n\n"
                    f"Regards,\n{firm}"
                )

                if dry_run:
                    print(f"[DRY RUN] Would email {to_email} | Subject: {msg['Subject']}")
                elif server is not None:
                    try:
                        server.send_message(msg)
                    except (smtplib.SMTPException, OSError) as exc:
                        print(f"[FAILED] {code} -> {name} <{to_email}>: {exc}")
                        failed.append((f"{code} - {name}", str(exc)))
                        continue
                    writer.writerow({
                        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "client_code": code,
                        "gstin": gstin,
                        "client_email": to_email,
                        "status": "SENT",
                    })
                    log_file.flush()
                    print(f"[SENT] {code} -> {name} <{to_email}>")
                    sent_count += 1
                    time.sleep(DELAY_SECONDS)
    finally:
        if server:
            server.quit()

    print(f"\nDone! Sent: {sent_count} | Skipped: {skipped_count}" + (f" | Failed: {len(failed)}" if failed else ""))
    return ReminderResult(sent_count, skipped_count, failed)


def main() -> None:
    setup_logging()
    target_period = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_PERIOD
    is_dry_run = "--dry-run" in sys.argv
    send_batch_reminders(target_period, dry_run=is_dry_run)


if __name__ == "__main__":
    main()
