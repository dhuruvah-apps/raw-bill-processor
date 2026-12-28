import csv
import email
import json
import re
import socket
import sys
from dataclasses import dataclass, field
from datetime import datetime
from email.header import decode_header
from email.message import Message
from email.utils import parseaddr
from pathlib import Path
from typing import Literal, cast

import pandas as pd

from gst_auto.core import data_paths, report_paths
from gst_auto.core.log_config import setup_logging
from gst_auto.core.mail import gmail_credentials, open_imap
from gst_auto.core.periods import financial_year
from gst_auto.core.workspace import CLIENTS_DIR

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

# (client_code, gstin, legal_name)
ClientRecord = tuple[str, str, str]

BASE_DIR = CLIENTS_DIR
MASTER_CSV = data_paths.data_file("client_master.csv")
DEFAULT_PERIOD = "11-2026"
ALLOWED_EXTS = {".csv", ".xls", ".xlsx", ".pdf", ".jpg", ".jpeg", ".png"}

GSTIN_REGEX = re.compile(r"[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1}")
PERIOD_REGEX = re.compile(r"\b(0[1-9]|1[0-2])-20[0-9]{2}\b")
APPROVAL_REGEX = re.compile(r"\b(APPROVED|APPROVE|CONFIRMED|PROCEED|OK TO FILE|GO AHEAD)\b", re.IGNORECASE)
REJECTION_REGEX = re.compile(r"\b(NOT APPROVED|DO NOT FILE|HOLD|REJECT|CORRECTION|WRONG)\b", re.IGNORECASE)

@dataclass(frozen=True)
class UnmatchedEmail:
    sender: str
    subject: str
    attachments: int


@dataclass(frozen=True)
class FetchResult:
    saved_files: int
    clients: list[str]  # codes of the clients whose uploads folder received files
    approvals: int  # GSTR-3B approval replies recorded
    unmatched: list[UnmatchedEmail] = field(default_factory=list)  # bills from senders that match no client


def decode_mime_str(value: str | None) -> str:
    if not value:
        return ""
    parts = decode_header(value)
    decoded: list[str] = []
    for text, charset in parts:
        if isinstance(text, bytes):
            decoded.append(text.decode(charset or "utf-8", errors="replace"))
        else:
            decoded.append(text)
    return "".join(decoded)

def sanitize_filename(filename: str) -> str:
    clean = re.sub(r'[\\/*?:"<>|]', "_", filename).strip()
    return clean or f"attachment_{int(datetime.now().timestamp())}"

def extract_plain_reply_text(msg: Message) -> str:
    """Extracts plain text from email body and strips quoted reply history."""
    raw_text = ""
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() == "text/plain" and part.get("Content-Disposition") is None:
                payload = cast("bytes | None", part.get_payload(decode=True))
                if payload:
                    raw_text = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
                    break
    else:
        payload = cast("bytes | None", msg.get_payload(decode=True))
        if payload:
            raw_text = payload.decode(msg.get_content_charset() or "utf-8", errors="replace")

    fresh_lines: list[str] = []
    for line in raw_text.splitlines():
        stripped = line.strip()
        if stripped.startswith(">") or re.match(r"^On .+ wrote:$", stripped):
            break
        if stripped:
            fresh_lines.append(stripped)
    return " ".join(fresh_lines)[:300]

def load_client_lookup() -> tuple[dict[str, ClientRecord], dict[str, ClientRecord]]:
    """Maps both lowercase client_email and uppercase GSTIN to (client_code, gstin, legal_name)."""
    if not MASTER_CSV.exists():
        raise FileNotFoundError(f"Missing {MASTER_CSV}. Ensure client_master.csv exists.")

    email_map: dict[str, ClientRecord] = {}
    gstin_map: dict[str, ClientRecord] = {}
    with open(MASTER_CSV, encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            code = row.get("client_code", "").strip().upper()
            gstin = row.get("gstin", "").strip().upper()
            name = row.get("legal_name", "").strip()
            client_email = row.get("client_email", "").strip().lower()
            if code and gstin:
                gstin_map[gstin] = (code, gstin, name)
                if client_email:
                    email_map[client_email] = (code, gstin, name)
    return email_map, gstin_map

def mark_gstr3b_client_approved(code: str, gstin: str, name: str, period: str, sender: str, msg_id: str, snippet: str) -> None:
    """Updates gstr3b_challan_summary_{period}.csv, draft JSON, and logs approval audit."""
    fp = period.replace("-", "")
    summary_csv = report_paths.period_report(period, report_paths.GSTR3B, f"gstr3b_challan_summary_{period}.csv")
    if summary_csv.exists():
        df = pd.read_csv(summary_csv, dtype={"gstin": str})
        mask = df["gstin"].str.strip().str.upper() == gstin
        if mask.any():
            df.loc[mask, "status"] = "CLIENT_APPROVED"
            df.to_csv(summary_csv, index=False)

    draft_json = BASE_DIR / f"{code}_{gstin}" / financial_year(period) / period / "07_GSTR3B_Draft" / f"GSTR3B_Draft_{gstin}_{fp}.json"
    if draft_json.exists():
        data = json.loads(draft_json.read_text(encoding="utf-8"))
        data["client_approval"] = {
            "status": "CLIENT_APPROVED",
            "approved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "approved_by_email": sender,
            "message_id": msg_id,
            "reply_snippet": snippet,
        }
        draft_json.write_text(json.dumps(data, indent=2), encoding="utf-8")

    approval_log = report_paths.period_report(period, report_paths.GSTR3B, f"gstr3b_approvals_log_{period}.csv")
    log_exists = approval_log.exists()
    with open(approval_log, mode="a", newline="", encoding="utf-8") as lf:
        writer = csv.DictWriter(
            lf,
            fieldnames=["timestamp", "client_code", "legal_name", "gstin", "period", "sender", "message_id", "reply_snippet"],
        )
        if not log_exists:
            writer.writeheader()
        writer.writerow({
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "client_code": code,
            "legal_name": name,
            "gstin": gstin,
            "period": period,
            "sender": sender,
            "message_id": msg_id,
            "reply_snippet": snippet,
        })

def fetch_attachments_and_approvals(default_period: str = DEFAULT_PERIOD, unread_only: bool = True) -> FetchResult:
    """Save the bills clients emailed into their upload folders. Emails are only read, never marked as read."""
    user_email, app_password = gmail_credentials()

    if not user_email or not app_password:
        raise RuntimeError("Set GMAIL_SENDER and GMAIL_APP_PASSWORD environment variables first.")

    email_map, gstin_map = load_client_lookup()

    log_path = report_paths.system_report("fetched_emails_log.csv")
    processed_msg_ids: set[str] = set()
    if log_path.exists():
        with open(log_path, encoding="utf-8-sig") as lf:
            for row in csv.DictReader(lf):
                processed_msg_ids.add(row.get("message_id", "").strip())

    mail = open_imap(user_email, app_password)
    mail.select("INBOX")

    search_criteria = "(UNSEEN)" if unread_only else "(ALL)"
    status, messages = mail.search(None, search_criteria)
    if status != "OK" or not messages[0]:
        print("No matching emails found in Inbox.")
        mail.logout()
        return FetchResult(0, [], 0)

    msg_nums = messages[0].split()
    saved_files = 0
    approved_clients = 0
    unmatched: list[UnmatchedEmail] = []
    saved_clients: set[str] = set()

    log_exists = log_path.exists()
    with open(log_path, mode="a", newline="", encoding="utf-8") as log_file:
        writer = csv.DictWriter(
            log_file,
            fieldnames=["timestamp", "message_id", "sender", "client_code", "gstin", "period", "event_type", "files_saved"],
        )
        if not log_exists:
            writer.writeheader()

        for num in msg_nums:
            _, data = mail.fetch(num, "(BODY.PEEK[])")  # PEEK: reading must not mark the email as read
            raw_email = cast("tuple[bytes, bytes]", data[0])[1]
            msg = email.message_from_bytes(raw_email)

            msg_id = (msg.get("Message-ID") or f"msg_{num.decode()}").strip()
            if msg_id in processed_msg_ids:
                continue

            _, sender_addr = parseaddr(msg.get("From", ""))
            sender_addr = sender_addr.lower().strip()
            subject = decode_mime_str(msg.get("Subject", ""))

            # 1. Match client via GSTIN in subject first, fallback to sender email
            client_match: ClientRecord | None = None
            gstin_hit = GSTIN_REGEX.search(subject.upper())
            if gstin_hit and gstin_hit.group(0) in gstin_map:
                client_match = gstin_map[gstin_hit.group(0)]
            elif sender_addr in email_map:
                client_match = email_map[sender_addr]

            # 2. Detect period from subject (e.g., 11-2026) or use default_period
            period_hit = PERIOD_REGEX.search(subject)
            target_period = period_hit.group(0) if period_hit else default_period

            # 3. Check for GSTR-3B Challan Approval Reply
            if client_match and "GSTR-3B" in subject.upper():
                reply_text = extract_plain_reply_text(msg)
                if APPROVAL_REGEX.search(reply_text) and not REJECTION_REGEX.search(reply_text):
                    code, gstin, name = client_match
                    mark_gstr3b_client_approved(code, gstin, name, target_period, sender_addr, msg_id, reply_text)
                    approved_clients += 1
                    print(f"[APPROVED] {code}_{gstin} ({name}) approved GSTR-3B for {target_period} -> '{reply_text[:60]}'")
                    writer.writerow({
                        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "message_id": msg_id,
                        "sender": sender_addr,
                        "client_code": code,
                        "gstin": gstin,
                        "period": target_period,
                        "event_type": "GSTR3B_APPROVAL",
                        "files_saved": 0,
                    })
                    processed_msg_ids.add(msg_id)
                    continue

            # 4. Extract supported attachments (Bills / Excel / PDFs / Challan receipts)
            attachments: list[tuple[str, bytes]] = []
            for part in msg.walk():
                if part.get_content_maintype() == "multipart":
                    continue
                if part.get("Content-Disposition") is None:
                    continue

                raw_fname = decode_mime_str(part.get_filename())
                if not raw_fname:
                    continue
                ext = Path(raw_fname).suffix.lower()
                if ext in ALLOWED_EXTS:
                    attachments.append((sanitize_filename(raw_fname), cast("bytes", part.get_payload(decode=True))))

            if not attachments:
                continue

            if not client_match:
                print(f"[UNMATCHED] From: {sender_addr} | Subject: '{subject}' ({len(attachments)} attachment(s))")
                unmatched.append(UnmatchedEmail(sender_addr, subject, len(attachments)))
                continue

            code, gstin, _ = client_match
            dest_dir = BASE_DIR / f"{code}_{gstin}" / financial_year(target_period) / target_period / "01_Raw_Uploads"
            dest_dir.mkdir(parents=True, exist_ok=True)

            count_for_msg = 0
            for fname, payload in attachments:
                target_path = dest_dir / fname
                if target_path.exists():
                    stamp = datetime.now().strftime("%H%M%S")
                    target_path = dest_dir / f"{target_path.stem}_{stamp}{target_path.suffix}"
                with open(target_path, "wb") as out_f:
                    out_f.write(payload)
                saved_files += 1
                count_for_msg += 1
                print(f"[SAVED] {code}_{gstin} ({target_period}) -> {target_path.name}")

            writer.writerow({
                "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "message_id": msg_id,
                "sender": sender_addr,
                "client_code": code,
                "gstin": gstin,
                "period": target_period,
                "event_type": "ATTACHMENT_INTAKE",
                "files_saved": count_for_msg,
            })
            processed_msg_ids.add(msg_id)
            saved_clients.add(code)

    mail.logout()
    print(
        f"\nFetch Complete! Saved {saved_files} attachment(s) | "
        f"GSTR-3B Approvals Recorded: {approved_clients} | Unmatched emails: {len(unmatched)}"
    )
    return FetchResult(saved_files, sorted(saved_clients), approved_clients, unmatched)

def main() -> None:
    setup_logging()
    period_arg = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("--") else DEFAULT_PERIOD
    scan_all = "--all" in sys.argv
    fetch_attachments_and_approvals(default_period=period_arg, unread_only=not scan_all)


if __name__ == "__main__":
    main()
