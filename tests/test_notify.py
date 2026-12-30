import csv
import imaplib
import json
import os
import smtplib
from collections.abc import Mapping, Sequence
from email.header import Header
from email.message import EmailMessage
from pathlib import Path
from typing import Any, NoReturn

import pandas as pd
import pytest

from gst_auto.core import app_settings
from gst_auto.models import UnmatchedEmail
from gst_auto.notify import fetch_gmail_attachments as gmail
from gst_auto.notify import send_reminders as reminders
from gst_auto.notify import send_vendor_reminders as vendors
from tests.sample_clients import Workspace

PERIOD = "11-2026"
SUPPLIER_1 = "33AABCV1111G1Z5"
SUPPLIER_2 = "27AABCM2222H1Z8"
CLIENT_GSTIN = "33AABCT1234D1Z1"


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> NoReturn:
        raise AssertionError("network access attempted")

    monkeypatch.setattr(smtplib, "SMTP_SSL", refuse)
    monkeypatch.setattr(smtplib, "SMTP", refuse)
    monkeypatch.setattr(imaplib, "IMAP4_SSL", refuse)
    for var in ("GMAIL_SENDER", "GMAIL_APP_PASSWORD"):
        monkeypatch.delenv(var, raising=False)


def write_csv(path: Path, rows: Sequence[Mapping[str, object]], fieldnames: Sequence[str] | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = fieldnames or list(rows[0].keys())
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
    return path


def read_rows(path: Path) -> list[dict[str, str]]:
    with open(path, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


# ---------- send_reminders ----------

PENDING_COLUMNS = ["client_code", "legal_name", "gstin", "client_email", "reminder_text"]


def pending_csv(ws: Workspace, rows: Sequence[Mapping[str, object]]) -> Path:
    return write_csv(ws.reports / PERIOD / "01_Intake" / f"pending_reminders_{PERIOD}.csv", rows, PENDING_COLUMNS)


def pending_row(code: str, email: str, gstin: str | None = None) -> dict[str, str]:
    return {
        "client_code": code, "legal_name": f"Client {code}", "gstin": gstin or f"GSTIN{code}",
        "client_email": email, "reminder_text": f"Please send data for {code}",
    }


def test_batch_reminders_dry_run_lists_emails_without_credentials(
    workspace: Workspace, caplog: pytest.LogCaptureFixture
) -> None:
    pending_csv(workspace, [pending_row("C001", "c1@example.com"), pending_row("C002", "c2@example.com")])

    reminders.send_batch_reminders(PERIOD, dry_run=True)

    out = caplog.text
    assert "[DRY RUN] Would email c1@example.com | Subject: Action Required: GST Data & Bills for 11-2026 | Client C001" in out
    assert "[DRY RUN] Would email c2@example.com" in out
    assert "Done! Sent: 0 | Skipped: 0" in out


def test_batch_reminders_skips_invalid_emails_and_already_sent(
    workspace: Workspace, caplog: pytest.LogCaptureFixture
) -> None:
    pending_csv(workspace, [
        pending_row("C001", "c1@example.com", gstin="33aabca1111a1z1"),
        pending_row("C002", "not-an-email"),
        pending_row("C003", ""),
        pending_row("C004", "c4@example.com"),
    ])
    sent_log = workspace.reports / PERIOD / "notifications" / f"sent_reminders_log_{PERIOD}.csv"
    write_csv(sent_log, [{"timestamp": "t", "client_code": "C001", "gstin": "33AABCA1111A1Z1",
                          "client_email": "c1@example.com", "status": "SENT"}])

    reminders.send_batch_reminders(PERIOD, dry_run=True)

    out = caplog.text
    assert "[SKIP] C001 (Client C001) -> Already reminded for 11-2026" in out
    assert "[SKIP] C002 (Client C002) -> Missing/invalid email" in out
    assert "[SKIP] C003 (Client C003) -> Missing/invalid email" in out
    assert "[DRY RUN] Would email c4@example.com" in out
    assert "Would email c1@example.com" not in out
    assert "Done! Sent: 0 | Skipped: 3" in out
    assert len(read_rows(sent_log)) == 1  # dry run never records a send


def test_batch_reminders_header_only_file_reports_no_pending_clients(
    workspace: Workspace, caplog: pytest.LogCaptureFixture
) -> None:
    pending_csv(workspace, [])

    reminders.send_batch_reminders(PERIOD, dry_run=True)

    assert f"No pending clients found in pending_reminders_{PERIOD}.csv." in caplog.text


def test_batch_reminders_missing_file_raises(workspace: Workspace) -> None:
    with pytest.raises(FileNotFoundError, match=r"pending_reminders_11-2026\.csv"):
        reminders.send_batch_reminders(PERIOD, dry_run=True)


def test_batch_reminders_live_send_requires_credentials(workspace: Workspace) -> None:
    pending_csv(workspace, [pending_row("C001", "c1@example.com")])

    with pytest.raises(RuntimeError, match="GMAIL_SENDER"):
        reminders.send_batch_reminders(PERIOD, dry_run=False)


# ---------- send_vendor_reminders ----------

FOLLOWUP_COLUMNS = [
    "client_code", "client_name", "client_gstin", "supplier_gstin", "supplier_name", "invoice_no",
    "invoice_date", "taxable_books", "tax_books", "tax_2b", "recon_status", "tax_diff_books_minus_2b",
]


def followup_row(
    supplier: str, invoice_no: str, status: str = "IN_BOOKS_NOT_IN_2B", tax_books: float = 900.0, tax_2b: float = 0.0
) -> dict[str, object]:
    return {
        "client_code": "C999", "client_name": "Demo Engineering", "client_gstin": CLIENT_GSTIN,
        "supplier_gstin": supplier, "supplier_name": f"Vendor {supplier[:2]}", "invoice_no": invoice_no,
        "invoice_date": "2026-11-05", "taxable_books": 5000.0, "tax_books": tax_books, "tax_2b": tax_2b,
        "recon_status": status, "tax_diff_books_minus_2b": tax_books - tax_2b,
    }


def followup_csv(ws: Workspace, rows: Sequence[Mapping[str, object]]) -> Path:
    path = ws.reports / PERIOD / "06_GSTR2B" / f"vendor_itc_followup_{PERIOD}.csv"
    return write_csv(path, rows, FOLLOWUP_COLUMNS)


def write_vendor_master(ws: Workspace, rows: Sequence[Mapping[str, object]]) -> Path:
    return write_csv(ws.data / "vendor_master.csv", rows,
                     ["supplier_gstin", "supplier_name", "supplier_email"])


@pytest.fixture
def vendor_ws(workspace: Workspace) -> Workspace:
    workspace.bind(vendors)
    return workspace


def test_sync_vendor_master_creates_file_with_new_suppliers(
    vendor_ws: Workspace, caplog: pytest.LogCaptureFixture
) -> None:
    df = pd.DataFrame([
        {"supplier_gstin": SUPPLIER_2.lower(), "supplier_name": "Pune Switchgear"},
        {"supplier_gstin": SUPPLIER_1, "supplier_name": "Chennai Steel"},
        {"supplier_gstin": SUPPLIER_1, "supplier_name": "Chennai Steel"},
        {"supplier_gstin": None, "supplier_name": "No GSTIN"},
    ])

    vendor_map = vendors.sync_and_load_vendor_master(df)

    assert set(vendor_map) == {SUPPLIER_1, SUPPLIER_2}
    rows = read_rows(vendor_ws.data / "vendor_master.csv")
    assert [r["supplier_gstin"] for r in rows] == sorted([SUPPLIER_1, SUPPLIER_2])
    assert all(r["supplier_email"] == "" for r in rows)
    assert "Added 2 new supplier GSTIN(s)" in caplog.text


def test_sync_vendor_master_keeps_existing_emails_and_appends_only_new(
    vendor_ws: Workspace, caplog: pytest.LogCaptureFixture
) -> None:
    write_vendor_master(vendor_ws, [
        {"supplier_gstin": SUPPLIER_1, "supplier_name": "Chennai Steel", "supplier_email": "sales@chennai.example"},
    ])
    df = pd.DataFrame([
        {"supplier_gstin": SUPPLIER_1, "supplier_name": "Renamed"},
        {"supplier_gstin": SUPPLIER_2, "supplier_name": "Pune Switchgear"},
    ])

    vendor_map = vendors.sync_and_load_vendor_master(df)

    assert vendor_map[SUPPLIER_1]["supplier_email"] == "sales@chennai.example"
    assert vendor_map[SUPPLIER_1]["supplier_name"] == "Chennai Steel"
    rows = {r["supplier_gstin"]: r for r in read_rows(vendor_ws.data / "vendor_master.csv")}
    assert rows[SUPPLIER_1]["supplier_email"] == "sales@chennai.example"
    assert rows[SUPPLIER_2]["supplier_name"] == "Pune Switchgear"
    assert "Added 1 new supplier GSTIN(s)" in caplog.text


def test_load_client_cc_map_maps_gstin_to_email(vendor_ws: Workspace) -> None:
    vendor_ws.write_master(vendor_ws.client, {**vendor_ws.client, "client_code": "C998", "gstin": "29AABCB2222B1Z2", "client_email": ""})

    assert vendors.load_client_cc_map() == {vendor_ws.client["gstin"]: "demo@example.com"}


def test_format_invoice_lines_labels_missing_and_mismatched_invoices() -> None:
    group = pd.DataFrame([
        followup_row(SUPPLIER_1, "INV-1"),
        followup_row(SUPPLIER_1, "INV-2", status="TAX_MISMATCH", tax_books=900.0, tax_2b=800.0),
    ])

    lines = vendors.format_invoice_lines(group).splitlines()

    assert lines[0].startswith("  1. Invoice No: INV-1 | Date: 2026-11-05 | Taxable: Rs.5,000.00 | GST: Rs.900.00")
    assert lines[0].endswith("[Missing in GSTR-2B]")
    assert lines[1].endswith("[Value/Tax Mismatch (Books Tax: Rs.900.00 vs 2B Tax: Rs.800.00)]")


def test_vendor_reminders_dry_run_sends_only_to_vendors_with_email(
    vendor_ws: Workspace, caplog: pytest.LogCaptureFixture
) -> None:
    write_vendor_master(vendor_ws, [
        {"supplier_gstin": SUPPLIER_1, "supplier_name": "Chennai Steel", "supplier_email": "sales@chennai.example"},
    ])
    followup_csv(vendor_ws, [
        followup_row(SUPPLIER_1, "INV-1", tax_books=900.0),
        followup_row(SUPPLIER_1, "INV-2", tax_books=900.0),
        followup_row(SUPPLIER_2, "INV-3"),
    ])

    vendors.send_vendor_itc_reminders(PERIOD, dry_run=True)

    out = caplog.text
    assert f"[DRY RUN] To: sales@chennai.example | Client: C999 | Vendor: {SUPPLIER_1} | Invoices: 2 | ITC: Rs.1,800.00" in out
    assert f"[SKIP] Client C999 -> Vendor {SUPPLIER_2}" in out and "Add email in vendor_master.csv" in out
    assert "Done! Vendor Emails Sent: 0 | Skipped: 1" in out
    assert SUPPLIER_2 in {r["supplier_gstin"] for r in read_rows(vendor_ws.data / "vendor_master.csv")}


def test_vendor_reminders_skip_pairs_already_in_sent_log(
    vendor_ws: Workspace, caplog: pytest.LogCaptureFixture
) -> None:
    write_vendor_master(vendor_ws, [
        {"supplier_gstin": SUPPLIER_1, "supplier_name": "Chennai Steel", "supplier_email": "sales@chennai.example"},
    ])
    followup_csv(vendor_ws, [followup_row(SUPPLIER_1, "INV-1")])
    write_csv(vendor_ws.reports / PERIOD / "notifications" / f"sent_vendor_reminders_log_{PERIOD}.csv", [{
        "timestamp": "t", "client_code": "C999", "client_gstin": CLIENT_GSTIN.lower(),
        "supplier_gstin": SUPPLIER_1, "supplier_email": "x", "invoice_count": 1, "itc_at_risk": 1, "status": "SENT",
    }])

    vendors.send_vendor_itc_reminders(PERIOD, dry_run=True)

    out = caplog.text
    assert f"Already notified for {PERIOD}" in out
    assert "[DRY RUN]" not in out


def test_vendor_reminders_dry_run_with_cc_client(vendor_ws: Workspace, caplog: pytest.LogCaptureFixture) -> None:
    vendor_ws.write_master({**vendor_ws.client, "gstin": CLIENT_GSTIN})
    write_vendor_master(vendor_ws, [
        {"supplier_gstin": SUPPLIER_1, "supplier_name": "Chennai Steel", "supplier_email": "sales@chennai.example"},
    ])
    followup_csv(vendor_ws, [followup_row(SUPPLIER_1, "INV-1")])

    vendors.send_vendor_itc_reminders(PERIOD, dry_run=True, cc_client=True)

    assert "[DRY RUN] To: sales@chennai.example" in caplog.text


def test_vendor_reminders_header_only_file_reports_no_discrepancies(
    vendor_ws: Workspace, caplog: pytest.LogCaptureFixture
) -> None:
    followup_csv(vendor_ws, [])

    vendors.send_vendor_itc_reminders(PERIOD, dry_run=True)

    assert f"No vendor discrepancies found in vendor_itc_followup_{PERIOD}.csv." in caplog.text
    assert not (vendor_ws.data / "vendor_master.csv").exists()


def test_vendor_reminders_missing_file_and_missing_credentials(vendor_ws: Workspace) -> None:
    with pytest.raises(FileNotFoundError, match=r"vendor_itc_followup_11-2026\.csv"):
        vendors.send_vendor_itc_reminders(PERIOD, dry_run=True)
    with pytest.raises(RuntimeError, match="GMAIL_SENDER"):
        vendors.send_vendor_itc_reminders(PERIOD, dry_run=False)


def test_the_vendor_plan_says_who_would_be_emailed_and_who_skipped_and_writes_nothing(vendor_ws: Workspace) -> None:
    write_vendor_master(vendor_ws, [
        {"supplier_gstin": SUPPLIER_1, "supplier_name": "Chennai Steel", "supplier_email": "sales@chennai.example"},
    ])
    followup_csv(vendor_ws, [
        followup_row(SUPPLIER_1, "INV-1", tax_books=900.0),
        followup_row(SUPPLIER_1, "INV-2", tax_books=100.0),
        followup_row(SUPPLIER_2, "INV-3"),  # a vendor with no address yet
    ])
    before = (vendor_ws.data / "vendor_master.csv").read_text(encoding="utf-8")

    plan = vendors.plan_vendor_reminders(PERIOD)

    assert [(t.supplier_gstin, t.supplier_email, t.invoices, t.itc_at_risk, t.action) for t in plan] == [
        (SUPPLIER_2, "", 1, 900.0, vendors.NO_EMAIL), (SUPPLIER_1, "sales@chennai.example", 2, 1000.0, vendors.SEND),
    ]
    assert plan[1].client_code == "C999" and plan[1].client_gstin == CLIENT_GSTIN and plan[1].supplier_name == "Chennai Steel"
    assert (vendor_ws.data / "vendor_master.csv").read_text(encoding="utf-8") == before  # the plan does not add the new vendor


def test_the_vendor_plan_marks_pairs_already_emailed_and_needs_the_follow_up_list(vendor_ws: Workspace) -> None:
    with pytest.raises(FileNotFoundError, match=r"vendor_itc_followup_11-2026\.csv"):
        vendors.plan_vendor_reminders(PERIOD)
    write_vendor_master(vendor_ws, [
        {"supplier_gstin": SUPPLIER_1, "supplier_name": "Chennai Steel", "supplier_email": "sales@chennai.example"},
    ])
    followup_csv(vendor_ws, [followup_row(SUPPLIER_1, "INV-1")])
    write_csv(vendor_ws.reports / PERIOD / "notifications" / f"sent_vendor_reminders_log_{PERIOD}.csv", [{
        "timestamp": "t", "client_code": "C999", "client_gstin": CLIENT_GSTIN.lower(),
        "supplier_gstin": SUPPLIER_1, "supplier_email": "x", "invoice_count": 1, "itc_at_risk": 1, "status": "SENT",
    }])

    assert [t.action for t in vendors.plan_vendor_reminders(PERIOD)] == [vendors.ALREADY_SENT]
    followup_csv(vendor_ws, [])
    assert vendors.plan_vendor_reminders(PERIOD) == []


def test_a_failed_vendor_email_is_reported_and_does_not_stop_the_rest_and_is_tried_again(
    vendor_ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_vendor_master(vendor_ws, [
        {"supplier_gstin": SUPPLIER_1, "supplier_name": "Chennai Steel", "supplier_email": "sales@chennai.example"},
        {"supplier_gstin": SUPPLIER_2, "supplier_name": "Pune Switchgear", "supplier_email": "full@pune.example"},
    ])
    followup_csv(vendor_ws, [followup_row(SUPPLIER_1, "INV-1"), followup_row(SUPPLIER_2, "INV-2")])
    monkeypatch.setenv("GMAIL_SENDER", "firm@example.com")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "pw")
    server = FakeSmtp(refuse={"full@pune.example"})
    monkeypatch.setattr(vendors, "open_smtp", lambda _sender, _password: server)
    app_settings.save({"email_delay_seconds": 0})

    result = vendors.send_vendor_itc_reminders(PERIOD)

    assert (result.sent, result.skipped) == (1, 0)
    assert result.failed == [(f"C999 -> Pune Switchgear ({SUPPLIER_2})", "mailbox full")]
    assert [m["To"] for m in server.sent] == ["sales@chennai.example"] and server.closed
    log = read_rows(vendor_ws.reports / PERIOD / "notifications" / f"sent_vendor_reminders_log_{PERIOD}.csv")
    assert [row["supplier_gstin"] for row in log] == [SUPPLIER_1]  # the failed one is not recorded, so it is tried next time
    assert {t.supplier_gstin: t.action for t in vendors.plan_vendor_reminders(PERIOD)} == {SUPPLIER_1: vendors.ALREADY_SENT, SUPPLIER_2: vendors.SEND}


def test_load_env_if_needed_reads_env_file_without_overriding_existing(
    vendor_ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(os, "environ", {"GMAIL_SENDER": "already@example.com"})
    vendor_ws.root.joinpath(".env").write_text(
        "# comment\nGMAIL_SENDER=me@example.com\nGMAIL_APP_PASSWORD=abcd efgh\nnot a pair\n", encoding="utf-8"
    )

    vendors.load_env_if_needed()

    assert os.environ == {"GMAIL_SENDER": "already@example.com", "GMAIL_APP_PASSWORD": "abcd efgh"}


# ---------- fetch_gmail_attachments (pure helpers) ----------

@pytest.mark.parametrize(
    "raw, expected",
    [
        ('inv/oice:2026*"v1"?.pdf', "inv_oice_2026__v1__.pdf"),
        ("  report.xlsx  ", "report.xlsx"),
        ("a\\b|c<d>.csv", "a_b_c_d_.csv"),
    ],
)
def test_sanitize_filename_replaces_illegal_characters(raw: str, expected: str) -> None:
    assert gmail.sanitize_filename(raw) == expected


def test_sanitize_filename_falls_back_for_blank_names() -> None:
    assert gmail.sanitize_filename("   ").startswith("attachment_")


def test_decode_mime_str_handles_encoded_plain_and_empty_values() -> None:
    encoded = Header("Invoice ₹500 \u2013 GSTR", "utf-8").encode()

    assert gmail.decode_mime_str(encoded) == "Invoice ₹500 \u2013 GSTR"
    assert gmail.decode_mime_str("Plain subject") == "Plain subject"
    assert gmail.decode_mime_str("") == ""


def test_extract_plain_reply_text_strips_quoted_history() -> None:
    msg = EmailMessage()
    msg.set_content(
        "Approved, please file.\n\n  Thanks  \n\nOn Mon, 7 Dec 2026 at 10:00, Practice <p@example.com> wrote:\n"
        "> Please confirm GSTR-3B\n"
    )

    assert gmail.extract_plain_reply_text(msg) == "Approved, please file. Thanks"


def test_extract_plain_reply_text_uses_plain_part_of_multipart_and_truncates() -> None:
    msg = EmailMessage()
    msg.set_content("OK " * 200)
    msg.add_alternative("<p>HTML only</p>", subtype="html")
    msg.add_attachment(b"data", maintype="application", subtype="pdf", filename="a.pdf")

    text = gmail.extract_plain_reply_text(msg)

    assert text.startswith("OK OK OK")
    assert len(text) == 300
    assert "HTML" not in text


def test_extract_plain_reply_text_without_plain_body_is_empty() -> None:
    msg = EmailMessage()
    msg.set_content("<p>approved</p>", subtype="html")
    msg.add_attachment(b"x", maintype="application", subtype="pdf", filename="a.pdf")

    assert gmail.extract_plain_reply_text(msg) == ""


@pytest.mark.parametrize("text", ["Approved", "ok to file", "Go ahead please", "CONFIRMED"])
def test_approval_regex_matches_approvals(text: str) -> None:
    assert gmail.APPROVAL_REGEX.search(text)
    assert not gmail.REJECTION_REGEX.search(text)


@pytest.mark.parametrize("text", ["Not approved", "do not file", "please hold", "wrong figures"])
def test_rejection_regex_matches_rejections(text: str) -> None:
    assert gmail.REJECTION_REGEX.search(text)


def test_load_client_lookup_maps_email_and_gstin(workspace: Workspace) -> None:
    workspace.bind(gmail)
    workspace.write_master(workspace.client)

    email_map, gstin_map = gmail.load_client_lookup()

    expected = ("C999", workspace.client["gstin"], workspace.client["legal_name"])
    assert email_map == {"demo@example.com": expected}
    assert gstin_map == {workspace.client["gstin"]: expected}


def test_load_client_lookup_requires_master(workspace: Workspace) -> None:
    workspace.bind(gmail)

    with pytest.raises(FileNotFoundError):
        gmail.load_client_lookup()


def approval_args(ws: Workspace) -> tuple[str, str, str, str, str, str, str]:
    c = ws.client
    return (c["client_code"], c["gstin"], c["legal_name"], PERIOD, "demo@example.com", "<msg-1@x>", "Approved")


def test_mark_gstr3b_client_approved_updates_summary_draft_and_log(workspace: Workspace) -> None:
    workspace.bind(gmail)
    c = workspace.client
    other = "29AABCB2222B1Z2"
    summary = workspace.reports / PERIOD / "09_GSTR3B" / f"gstr3b_challan_summary_{PERIOD}.csv"
    write_csv(summary, [
        {"gstin": c["gstin"], "status": "CHALLAN_DUE"},
        {"gstin": other, "status": "CHALLAN_DUE"},
    ])
    draft = workspace.period_dir(c, PERIOD) / "07_GSTR3B_Draft" / f"GSTR3B_Draft_{c['gstin']}_112026.json"
    draft.parent.mkdir()
    draft.write_text(json.dumps({"table_3_1": {"x": 1}}), encoding="utf-8")

    gmail.mark_gstr3b_client_approved(*approval_args(workspace))

    statuses = {r["gstin"]: r["status"] for r in read_rows(summary)}
    assert statuses == {c["gstin"]: "CLIENT_APPROVED", other: "CHALLAN_DUE"}
    data = json.loads(draft.read_text(encoding="utf-8"))
    assert data["table_3_1"] == {"x": 1}
    assert data["client_approval"]["status"] == "CLIENT_APPROVED"
    assert data["client_approval"]["approved_by_email"] == "demo@example.com"
    assert data["client_approval"]["reply_snippet"] == "Approved"

    log = read_rows(workspace.reports / PERIOD / "09_GSTR3B" / f"gstr3b_approvals_log_{PERIOD}.csv")
    assert len(log) == 1
    assert (log[0]["client_code"], log[0]["gstin"], log[0]["period"], log[0]["message_id"]) == (
        "C999", c["gstin"], PERIOD, "<msg-1@x>")


def test_mark_gstr3b_client_approved_appends_to_log_without_summary_or_draft(workspace: Workspace) -> None:
    workspace.bind(gmail)

    gmail.mark_gstr3b_client_approved(*approval_args(workspace))
    gmail.mark_gstr3b_client_approved(*approval_args(workspace))

    log_path = workspace.reports / PERIOD / "09_GSTR3B" / f"gstr3b_approvals_log_{PERIOD}.csv"
    assert len(read_rows(log_path)) == 2
    assert log_path.read_text(encoding="utf-8").count("timestamp") == 1  # header written once
    assert not (workspace.reports / PERIOD / "09_GSTR3B" / f"gstr3b_challan_summary_{PERIOD}.csv").exists()


# ---------- reminder plan and failed sends ----------
def test_the_plan_says_who_would_be_emailed_and_why_others_would_not(workspace: Workspace) -> None:
    pending_csv(workspace, [pending_row("C001", "c1@example.com"), pending_row("C002", "not-an-email"),
                            pending_row("C003", "c3@example.com")])
    write_csv(workspace.reports / PERIOD / "notifications" / f"sent_reminders_log_{PERIOD}.csv",
              [{"timestamp": "t", "client_code": "C003", "gstin": "GSTINC003", "client_email": "c3@example.com",
                "status": "SENT"}])

    plan = reminders.plan_reminders(PERIOD)

    assert [(t.code, t.email, t.action) for t in plan] == [
        ("C001", "c1@example.com", reminders.SEND), ("C002", "not-an-email", reminders.NO_EMAIL),
        ("C003", "c3@example.com", reminders.ALREADY_SENT)]


def test_the_plan_needs_the_pending_list(workspace: Workspace) -> None:
    with pytest.raises(FileNotFoundError, match=r"pending_reminders_11-2026\.csv"):
        reminders.plan_reminders(PERIOD)


class FakeSmtp:
    def __init__(self, refuse: set[str]) -> None:
        self.refuse = refuse
        self.sent: list[EmailMessage] = []
        self.closed = False

    def send_message(self, msg: EmailMessage) -> None:
        if msg["To"] in self.refuse:
            raise smtplib.SMTPException("mailbox full")
        self.sent.append(msg)

    def quit(self) -> None:
        self.closed = True


def test_a_failed_email_is_reported_and_does_not_stop_the_rest(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    pending_csv(workspace, [pending_row(c, f"{c.lower()}@example.com") for c in ("C001", "C002", "C003")])
    monkeypatch.setenv("GMAIL_SENDER", "firm@example.com")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "pw")
    monkeypatch.setenv("PRACTICE_NAME", "Dhuruvah & Co")
    server = FakeSmtp(refuse={"c002@example.com"})
    monkeypatch.setattr(reminders, "open_smtp", lambda _sender, _password: server)
    app_settings.save({"email_delay_seconds": 0})

    result = reminders.send_batch_reminders(PERIOD)

    assert (result.sent, result.skipped, result.failed) == (2, 0, [("C002 - Client C002", "mailbox full")])
    assert [m["To"] for m in server.sent] == ["c001@example.com", "c003@example.com"]
    assert server.sent[0]["From"] == "Dhuruvah & Co <firm@example.com>"
    assert server.closed
    log = read_rows(workspace.reports / PERIOD / "notifications" / f"sent_reminders_log_{PERIOD}.csv")
    assert [row["client_code"] for row in log] == ["C001", "C003"]  # the failed one is retried next time


# ---------- fetching bills from Gmail ----------
class FakeMailbox:
    def __init__(self, messages: list[EmailMessage]) -> None:
        self.messages = {str(i + 1).encode(): m.as_bytes() for i, m in enumerate(messages)}
        self.fetched_as: list[str] = []
        self.logged_out = False

    def select(self, _folder: str) -> tuple[str, list[bytes]]:
        return "OK", [b"1"]

    def search(self, _charset: None, _criteria: str) -> tuple[str, list[bytes]]:
        return "OK", [b" ".join(self.messages)]

    def fetch(self, number: bytes, parts: str) -> tuple[str, list[Any]]:
        self.fetched_as.append(parts)
        return "OK", [(b"1 (BODY[] {10}", self.messages[number]), b")"]

    def logout(self) -> None:
        self.logged_out = True


def bill_email(sender: str, subject: str, message_id: str) -> EmailMessage:
    msg = EmailMessage()
    msg["From"], msg["Subject"], msg["Message-ID"] = sender, subject, message_id
    msg.set_content("Please find the bills.")
    msg.add_attachment(b"%PDF bill", maintype="application", subtype="pdf", filename="sales.pdf")
    return msg


def test_fetch_files_each_clients_bills_and_lists_the_senders_it_could_not_match(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace.bind(gmail)
    workspace.write_master(workspace.client)
    monkeypatch.setenv("GMAIL_SENDER", "firm@example.com")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "pw")
    mailbox = FakeMailbox([
        bill_email("demo@example.com", f"Bills for {PERIOD}", "<m1@x>"),
        bill_email("stranger@example.com", "Invoices", "<m2@x>"),
    ])
    monkeypatch.setattr(gmail, "open_imap", lambda _sender, _password: mailbox)

    result = gmail.fetch_attachments_and_approvals(PERIOD)

    assert (result.saved_files, result.clients, result.approvals) == (1, ["C999"], 0)
    assert result.unmatched == [UnmatchedEmail("stranger@example.com", "Invoices", 1)]
    assert (workspace.period_dir(workspace.client, PERIOD) / "01_Raw_Uploads" / "sales.pdf").read_bytes() == b"%PDF bill"
    assert set(mailbox.fetched_as) == {"(BODY.PEEK[])"}  # reading must not mark anyone's email as read
    assert mailbox.logged_out

    again = gmail.fetch_attachments_and_approvals(PERIOD)
    assert again.saved_files == 0  # the email already filed is not saved twice


def test_fetch_needs_the_gmail_settings(workspace: Workspace) -> None:
    workspace.bind(gmail)
    workspace.write_master(workspace.client)

    with pytest.raises(RuntimeError, match="GMAIL_SENDER"):
        gmail.fetch_attachments_and_approvals(PERIOD)
