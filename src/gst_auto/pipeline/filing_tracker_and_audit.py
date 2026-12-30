import csv
import hashlib
import json
import logging
import os
import sys
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from pathlib import Path
from typing import TypedDict

import pandas as pd

from gst_auto.core import app_settings, data_paths, periods, report_paths, turnover
from gst_auto.core.log_config import audit, setup_logging
from gst_auto.core.mail import gmail_credentials, open_smtp, practice_name
from gst_auto.core.periods import financial_year, fy_periods
from gst_auto.core.workspace import CLIENTS_DIR, ENV_FILE
from gst_auto.models import ClientChoice, FilingRow, NoticeAlert, NoticeRow, TrackerSnapshot

BASE_DIR = CLIENTS_DIR
logger = logging.getLogger(__name__)
MASTER_CSV = data_paths.data_file("client_master.csv")

QRMP_QUARTER_END_MONTHS = {6, 9, 12, 3}
NOT_REQUIRED = {"IFF": "OPTIONAL", "PMT06": "PAY_IF_DUE"}  # returns that carry no duty to file, and their status


class PeriodMetrics(TypedDict):
    books_sales_tax: float
    gstr1_filed_tax: float
    gstr1_nil: bool
    gstr1_sha256: str
    books_purch_itc: float
    gstr3b_itc_claimed: float
    net_cash_due: float
    client_approved: bool


class AnnualAuditRow(TypedDict):
    client_code: str
    legal_name: str
    gstin: str
    returns_filed: int
    returns_pending: int
    open_notices: int
    fy_books_outward_tax: float
    fy_gstr1_outward_tax: float
    outward_variance_9c: float
    fy_books_inward_itc: float
    fy_gstr3b_claimed_itc: float
    itc_variance_9c: float
    fy_net_cash_payable: float
    accrued_late_fee_rs: float
    accrued_interest_rs: float
    gstr9_readiness: str


def notice_sla_days() -> dict[str, int]:
    """The days allowed to reply to each kind of notice, by form (Settings > Timing)."""
    return app_settings.pairs("notice_sla_days")

def current_financial_year() -> str:
    """The financial year of today's date: where notices are filed unless another year is given."""
    return financial_year(date.today().strftime("%m-%Y"))

def load_env_if_needed() -> None:
    env_path = ENV_FILE
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())

def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()

def next_month_year(month: int, year: int) -> tuple[int, int]:
    return (1, year + 1) if month == 12 else (month + 1, year)

def iff_recorded_months(gstin: str, months: Sequence[str]) -> list[str]:
    """The months, among `months`, whose IFF has an acknowledgement recorded in the filing register. Only reads."""
    wanted, found = set(months), set[str]()
    for fy in {financial_year(month) for month in months}:
        path = report_paths.annual_report(fy, f"filing_register_{fy}.csv")
        if not path.exists():
            continue
        with open(path, encoding="utf-8-sig") as handle:
            for row in csv.DictReader(handle):
                if (
                    row.get("gstin", "").strip().upper() == gstin.strip().upper()
                    and row.get("return_type", "").strip().upper() == "IFF"
                    and row.get("period", "").strip() in wanted
                    and row.get("arn", "").strip()
                ):
                    found.add(row["period"].strip())
    return sorted(found)


def get_statutory_due_date(period: str, return_type: str, freq: str, gstin: str) -> date:
    m_str, y_str = period.split("-")
    m, y = int(m_str), int(y_str)
    next_m, next_y = next_month_year(m, y)
    is_qrmp = periods.is_quarterly(freq)
    state_code = gstin[:2]

    if return_type == "IFF":
        return date(next_y, next_m, app_settings.integer("due_day_iff"))
    if return_type == "PMT06":
        return date(next_y, next_m, app_settings.integer("due_day_pmt06"))
    quarter_end = is_qrmp and m in QRMP_QUARTER_END_MONTHS
    if return_type == "GSTR1":
        return date(next_y, next_m, app_settings.integer("due_day_gstr1_quarterly" if quarter_end else "due_day_gstr1"))

    if quarter_end:
        first_group = state_code in app_settings.codes("qrmp_first_group_states")
        day = app_settings.integer("due_day_gstr3b_quarterly_first" if first_group else "due_day_gstr3b_quarterly_second")
    else:
        day = app_settings.integer("due_day_gstr3b")
    return date(next_y, next_m, day)


def returns_for(freq: str, month: int) -> list[str]:
    """The returns a client has for a month. A monthly filer has GSTR-1 and GSTR-3B. A quarterly (QRMP) filer has
    the quarter's GSTR-1 and GSTR-3B in the month the quarter ends, and in the other two months only the optional
    IFF and the PMT-06 payment."""
    if not periods.is_quarterly(freq) or month in QRMP_QUARTER_END_MONTHS:
        return ["GSTR1", "GSTR3B"]
    return ["IFF", "PMT06"]


def is_unfiled(status: str) -> bool:
    """Whether a return in the register still has to be filed. IFF is optional and PMT-06 is paid only when tax is
    due, so neither counts as unfiled (or overdue) until an acknowledgement is recorded."""
    return not status.startswith("FILED") and status not in NOT_REQUIRED.values()

def calculate_late_fee_and_interest(
    due_dt: date,
    filed_dt_str: str,
    is_nil: bool,
    net_cash_payable: float,
    ref_date: date,
    band: str = "",
    return_type: str = "GSTR3B",
) -> tuple[int, float, float]:
    """``(days late, late fee, interest)``. The late fee is a daily amount (Rs 50, or Rs 20 for a nil return) up to a
    cap that depends on the turnover `band` (see ``core/turnover``). Interest is 18% a year on the net cash tax
    payable and only for a GSTR-3B; a GSTR-1, or a nil return, carries none."""
    if filed_dt_str:
        try:
            actual_dt = datetime.strptime(filed_dt_str.strip(), "%Y-%m-%d").date()
        except ValueError:
            return 0, 0.0, 0.0
    else:
        if ref_date <= due_dt:
            return 0, 0.0, 0.0
        actual_dt = ref_date

    delay_days = max(0, (actual_dt - due_dt).days)
    if delay_days == 0:
        return 0, 0.0, 0.0

    daily_fee = app_settings.number("late_fee_daily_nil" if is_nil else "late_fee_daily")
    late_fee = min(delay_days * daily_fee, turnover.late_fee_cap(band, is_nil=is_nil))
    interest = 0.0
    if return_type == "GSTR3B" and not is_nil:
        interest_rate = app_settings.number("interest_rate_percent") / 100
        interest = round((max(0.0, net_cash_payable) * interest_rate * delay_days) / 365.0, 2)
    return delay_days, round(late_fee, 2), interest

def load_period_metrics(code: str, gstin: str, period: str) -> PeriodMetrics:
    fp = period.replace("-", "")
    period_dir = BASE_DIR / f"{code}_{gstin}" / financial_year(period) / period

    sales_csv = period_dir / "02_Processed" / "sales_hygiene_passed.csv"
    purch_csv = period_dir / "02_Processed" / "purchase_hygiene_passed.csv"

    books_sales_tax = 0.0
    if sales_csv.exists():
        sdf = pd.read_csv(sales_csv)
        if not sdf.empty:
            sign = 1.0 - 2.0 * (sdf["voucher_type"].str.upper() == "CRN")  # -1 for a credit note, else 1
            books_sales_tax = round(((sdf["igst"] + sdf["cgst"] + sdf["sgst"] + sdf["cess"]) * sign).sum(), 2)

    books_purch_itc = 0.0
    if purch_csv.exists():
        pdf = pd.read_csv(purch_csv)
        if not pdf.empty:
            sign = 1.0 - 2.0 * (pdf["voucher_type"].str.upper() == "CRN")  # -1 for a credit note, else 1
            books_purch_itc = round(((pdf["igst"] + pdf["cgst"] + pdf["sgst"] + pdf["cess"]) * sign).sum(), 2)

    manifest_path = period_dir / "04_GSTR1_Snapshot" / "snapshot_manifest.json"
    g1_tax = 0.0
    g1_nil = False
    g1_hash = ""
    if manifest_path.exists():
        man = json.loads(manifest_path.read_text(encoding="utf-8"))
        latest = man["snapshots"][-1]
        tot = latest["totals"]
        g1_tax = round(tot.get("net_igst", 0) + tot.get("net_cgst", 0) + tot.get("net_sgst", 0) + tot.get("net_cess", 0), 2)
        g1_nil = bool(tot.get("nil_return", False))
        g1_hash = latest.get("gstr1_json_sha256", "")

    g3b_draft = period_dir / "07_GSTR3B_Draft" / f"GSTR3B_Draft_{gstin}_{fp}.json"
    g3b_itc_claimed = 0.0
    net_cash_due = 0.0
    client_approved = False
    if g3b_draft.exists():
        d3b = json.loads(g3b_draft.read_text(encoding="utf-8"))
        t4 = d3b.get("table_4_eligible_itc", {})
        g3b_itc_claimed = round(
            t4.get("current_2b_igst", 0) + t4.get("current_2b_cgst", 0)
            + t4.get("current_2b_sgst", 0) + t4.get("current_2b_cess", 0), 2
        )
        net_cash_due = round(float(d3b.get("table_6_1_payment_setoff", {}).get("net_cash_challan_payable", 0.0)), 2)
        client_approved = d3b.get("client_approval", {}).get("status") == "CLIENT_APPROVED"

    return {
        "books_sales_tax": books_sales_tax,
        "gstr1_filed_tax": g1_tax,
        "gstr1_nil": g1_nil,
        "gstr1_sha256": g1_hash,
        "books_purch_itc": books_purch_itc,
        "gstr3b_itc_claimed": g3b_itc_claimed,
        "net_cash_due": net_cash_due,
        "client_approved": client_approved,
    }

def sync_filing_register(clients: list[dict[str, str]], target_periods: list[str], fy: str | None = None) -> pd.DataFrame:
    """Bring the financial year's filing register up to date for the periods. `fy` defaults to the year of the
    first period."""
    fy = fy or financial_year(target_periods[0])
    reg_path = report_paths.annual_report(fy, f"filing_register_{fy}.csv")
    columns = [
        "client_code", "legal_name", "gstin", "filing_frequency", "period",
        "return_type", "due_date", "filing_status", "arn", "filed_date",
        "delay_days", "late_fee_rs", "interest_rs", "ack_pdf_sha256", "snapshot_sha256"
    ]

    existing: dict[tuple[str, str, str], dict[str, str]] = {}
    if reg_path.exists():
        with open(reg_path, encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                key = (row["gstin"].strip().upper(), row["period"].strip(), row["return_type"].strip().upper())
                existing[key] = row

    today = date.today()
    for c in clients:
        code = c.get("client_code", "").strip().upper()
        name = c.get("legal_name", "").strip()
        gstin = c.get("gstin", "").strip().upper()
        freq = c.get("filing_frequency", "Monthly").strip()
        band = turnover.stored_band(c.get("turnover_band", ""))

        for period in target_periods:
            m_int = int(period.split("-")[0])
            ret_types = returns_for(freq, m_int)
            # An earlier version listed a monthly GSTR-1 for every month of a quarterly filer. Drop the rows that no
            # longer apply, unless an acknowledgement was recorded on them.
            for stale in [key for key in existing if key[:2] == (gstin, period) and key[2] not in ret_types]:
                if not existing[stale].get("arn", "").strip() and not existing[stale].get("filed_date", "").strip():
                    del existing[stale]
            metrics = load_period_metrics(code, gstin, period)

            ack_dir = BASE_DIR / f"{code}_{gstin}" / financial_year(period) / period / "08_Filed_Acknowledgments"
            ack_dir.mkdir(parents=True, exist_ok=True)
            ack_hashes = {
                rt: sha256_file(p)
                for p in ack_dir.glob("*.pdf")
                for rt in ["GSTR1", "GSTR3B"]
                if rt.lower() in p.name.lower().replace("-", "")
            }

            for rt in ret_types:
                key = (gstin, period, rt)
                due_dt = get_statutory_due_date(period, rt, freq, gstin)
                rec = existing.get(key, {
                    "client_code": code,
                    "legal_name": name,
                    "gstin": gstin,
                    "filing_frequency": freq,
                    "period": period,
                    "return_type": rt,
                    "due_date": due_dt.strftime("%Y-%m-%d"),
                    "filing_status": "PENDING",
                    "arn": "",
                    "filed_date": "",
                    "delay_days": "0",
                    "late_fee_rs": "0.0",
                    "interest_rs": "0.0",
                    "ack_pdf_sha256": "",
                    "snapshot_sha256": "",
                })

                rec["due_date"] = due_dt.strftime("%Y-%m-%d")
                if rt == "GSTR1" and metrics["gstr1_sha256"]:
                    rec["snapshot_sha256"] = metrics["gstr1_sha256"]
                if rt in ack_hashes:
                    rec["ack_pdf_sha256"] = ack_hashes[rt]

                arn_val = rec.get("arn", "").strip()
                filed_str = rec.get("filed_date", "").strip()
                is_nil = metrics["gstr1_nil"] if rt == "GSTR1" else (metrics["gstr1_nil"] and metrics["gstr3b_itc_claimed"] == 0)
                cash_val = 0.0 if rt == "GSTR1" else metrics["net_cash_due"]

                delay_days, late_fee, interest = calculate_late_fee_and_interest(
                    due_dt=due_dt,
                    filed_dt_str=filed_str,
                    is_nil=is_nil,
                    net_cash_payable=cash_val,
                    ref_date=today,
                    band=band,
                    return_type=rt,
                )
                if rt in NOT_REQUIRED:  # no late fee; an IFF cannot be late, and PMT-06 interest is not worked out here
                    late_fee = interest = 0.0
                rec["delay_days"] = str(delay_days)
                rec["late_fee_rs"] = f"{late_fee:.2f}"
                rec["interest_rs"] = f"{interest:.2f}"

                if arn_val:
                    rec["filing_status"] = "FILED_LATE" if delay_days > 0 else "FILED_ON_TIME"
                elif rt in NOT_REQUIRED:
                    rec["filing_status"] = NOT_REQUIRED[rt]
                elif today > due_dt:
                    rec["filing_status"] = "OVERDUE"
                elif rt == "GSTR3B" and metrics["client_approved"]:
                    rec["filing_status"] = "READY_CLIENT_APPROVED"
                elif rt == "GSTR1" and metrics["gstr1_sha256"]:
                    rec["filing_status"] = "READY_SNAPSHOT_FROZEN"
                else:
                    rec["filing_status"] = "PENDING"

                existing[key] = rec

    ordered_rows = [existing[k] for k in sorted(existing.keys(), key=lambda x: (x[1], x[0], x[2]))]
    reg_df = pd.DataFrame(ordered_rows, columns=columns)
    reg_df.to_csv(reg_path, index=False)
    return reg_df

# ================= PORTAL NOTICE & DRC-01 / ASMT-10 TRACKER =================
def sync_and_evaluate_notices(clients: list[dict[str, str]], fy: str | None = None) -> pd.DataFrame:
    fy = fy or current_financial_year()
    notice_csv = report_paths.annual_report(fy, f"gst_notices_register_{fy}.csv")
    columns = [
        "notice_ref_id", "client_code", "legal_name", "gstin", "financial_year",
        "form_type", "section_invoked", "issue_date", "reply_due_date",
        "days_remaining", "sla_status", "demand_amount_rs", "reply_arn",
        "reply_filed_date", "notice_pdf_sha256", "remarks"
    ]

    client_lookup = {
        c.get("gstin", "").strip().upper(): (
            c.get("client_code", "").strip().upper(),
            c.get("legal_name", "").strip(),
        )
        for c in clients
        if c.get("gstin")
    }

    for gstin, (code, _) in client_lookup.items():
        (BASE_DIR / f"{code}_{gstin}" / fy / "09_Notices_And_Replies").mkdir(parents=True, exist_ok=True)

    if not notice_csv.exists():
        empty_df = pd.DataFrame(columns=columns)
        empty_df.to_csv(notice_csv, index=False)
        return empty_df

    df = pd.read_csv(notice_csv, dtype=str).fillna("")
    if df.empty:
        return df

    today = date.today()
    updated_rows: list[dict[str, str]] = []
    for _, r in df.iterrows():
        row = {str(k): str(v) for k, v in r.items()}
        gstin = row.get("gstin", "").strip().upper()
        if gstin in client_lookup:
            row["client_code"], row["legal_name"] = client_lookup[gstin]

        code = row.get("client_code", "").strip().upper()
        ref_id = row.get("notice_ref_id", "").strip()
        reply_arn = row.get("reply_arn", "").strip()

        notice_dir = BASE_DIR / f"{code}_{gstin}" / fy / "09_Notices_And_Replies"
        if notice_dir.exists() and ref_id:
            safe_ref = "".join(ch for ch in ref_id if ch.isalnum())
            for pdf in notice_dir.glob("*.pdf"):
                if safe_ref.lower() in "".join(ch for ch in pdf.stem if ch.isalnum()).lower():
                    row["notice_pdf_sha256"] = sha256_file(pdf)
                    break

        try:
            due_dt = datetime.strptime(row["reply_due_date"].strip(), "%Y-%m-%d").date()
            days_left = (due_dt - today).days
        except ValueError:
            days_left = 0

        row["days_remaining"] = str(days_left)
        if reply_arn:
            row["sla_status"] = "REPLIED_CLOSED"
        elif days_left < 0:
            row["sla_status"] = f"OVERDUE({abs(days_left)}d)"
        elif days_left <= app_settings.integer("notice_urgent_days"):
            row["sla_status"] = f"URGENT_({days_left}d_left)"
        else:
            row["sla_status"] = f"OPEN({days_left}d_left)"

        updated_rows.append(row)

    out_df = pd.DataFrame(updated_rows, columns=columns)
    out_df.to_csv(notice_csv, index=False)
    return out_df


def alert_recipients() -> list[str]:
    """Who the SLA alerts go to: PARTNER_ALERT_EMAILS, or the Gmail sender when that is not set."""
    load_env_if_needed()
    sender_email, _ = gmail_credentials()
    raw_recipients = os.environ.get("PARTNER_ALERT_EMAILS", "").strip() or sender_email
    return [e.strip() for e in raw_recipients.split(",") if "@" in e]


def plan_notice_alerts(notices_df: pd.DataFrame, fy: str | None = None) -> list[NoticeAlert]:
    """The open notices due within 7 days, within 2 days or overdue that the partners were not emailed about at
    that level yet. Sends nothing."""
    if notices_df.empty:
        return []

    fy = fy or current_financial_year()
    alert_log = report_paths.annual_report(fy, "sent_notice_sla_alerts_log.csv")
    sent_keys: set[str] = set()
    if alert_log.exists():
        with open(alert_log, encoding="utf-8-sig") as lf:
            for row in csv.DictReader(lf):
                sent_keys.add(f"{row.get('notice_ref_id', '').strip().upper()}|{row.get('alert_tier', '').strip().upper()}")

    alerts: list[NoticeAlert] = []
    for _, r in notices_df.iterrows():
        if str(r.get("reply_arn", "")).strip():
            continue
        try:
            days_left = int(r["days_remaining"])
        except ValueError:
            continue

        if days_left < 0:
            tier = "OVERDUE"
        elif days_left <= app_settings.integer("notice_critical_days"):
            tier = "CRITICAL_48H"
        elif days_left <= app_settings.integer("notice_urgent_days"):
            tier = "URGENT_7D"
        else:
            continue

        ref_id = str(r["notice_ref_id"]).strip().upper()
        if f"{ref_id}|{tier}" not in sent_keys:
            alerts.append(NoticeAlert(
                tier=tier, days_left=days_left, ref_id=ref_id, client_code=str(r["client_code"]),
                legal_name=str(r["legal_name"]), gstin=str(r["gstin"]), form_type=str(r["form_type"]),
                section=str(r["section_invoked"]), reply_due=str(r["reply_due_date"]),
                demand=float(r.get("demand_amount_rs") or 0.0), remarks=str(r["remarks"]),
            ))
    return alerts


def send_partner_notice_sla_alerts(notices_df: pd.DataFrame, dry_run: bool = False, fy: str | None = None) -> int:
    """Emails practice partners when any open notice hits <=7d (URGENT_7D), <=2d (CRITICAL_48H), or OVERDUE.
    Returns how many notices the email was about."""
    load_env_if_needed()
    sender_email, app_password = gmail_credentials()
    recipients = alert_recipients()

    if not dry_run and (not sender_email or not app_password or not recipients):
        raise RuntimeError("Set GMAIL_SENDER, GMAIL_APP_PASSWORD, and optionally PARTNER_ALERT_EMAILS in .env.")

    fy = fy or current_financial_year()
    to_escalate = plan_notice_alerts(notices_df, fy)
    if not to_escalate:
        logger.info("[Notice SLA Alerts] No new <=7d or OVERDUE escalations to email.")
        return 0
    alert_log = report_paths.annual_report(fy, "sent_notice_sla_alerts_log.csv")

    lines: list[str] = []
    for idx, alert in enumerate(to_escalate, start=1):
        deadline_note = f"OVERDUE by {abs(alert.days_left)} day(s)" if alert.days_left < 0 else f"Due in {alert.days_left} day(s)"
        lines.append(
            f"{idx}. [{alert.tier}] {alert.client_code} - {alert.legal_name} ({alert.gstin})\n"
            f"   Form: {alert.form_type} ({alert.section}) | Ref ID: {alert.ref_id}\n"
            f"   Reply Due: {alert.reply_due} ({deadline_note}) | Demand/Exposure: Rs. {alert.demand:,.2f}\n"
            f"   Remarks: {alert.remarks or 'None'}"
        )

    subject = f"URGENT GST SLA ALERT: {len(to_escalate)} Portal Notice(s) Approaching/Past Reply Deadline"
    body = (
        "Hello Team / Partners,\n\n"
        "The following GST portal notice(s) have crossed an SLA reply threshold (<= 7 days / <= 48 hours / OVERDUE) "
        "and require immediate reply drafting/filing on the GST portal:\n\n"
        + "\n\n".join(lines)
        + "\n\nOnce replied, record the reply ARN in Raw Bill Processor: Compliance > Filing Tracker & Notices > "
        + "Notices > Record Reply.\n\n"
        + f"— {practice_name()} Automation"
    )

    if dry_run:
        logger.info("[DRY RUN] Would email partner alert to %s | Subject: %s\n%s", ", ".join(recipients), subject, body)
        return len(to_escalate)

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = f"{practice_name()} Alerts <{sender_email}>"
    msg["To"] = ", ".join(recipients)
    msg.set_content(body)

    server = open_smtp(sender_email, app_password)
    try:
        server.send_message(msg)
    finally:
        server.quit()

    log_exists = alert_log.exists()
    with open(alert_log, mode="a", newline="", encoding="utf-8") as lf:
        writer = csv.DictWriter(
            lf,
            fieldnames=["timestamp", "notice_ref_id", "client_code", "gstin", "form_type", "alert_tier", "recipients"],
        )
        if not log_exists:
            writer.writeheader()
        for alert in to_escalate:
            writer.writerow({
                "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "notice_ref_id": alert.ref_id,
                "client_code": alert.client_code,
                "gstin": alert.gstin,
                "form_type": alert.form_type,
                "alert_tier": alert.tier,
                "recipients": ", ".join(recipients),
            })

    logger.info("[SENT] Partner SLA Alert emailed to %s for %s notice(s).", ", ".join(recipients), len(to_escalate))
    audit("partner sla alert sent", notices=len(to_escalate), recipients=len(recipients))
    return len(to_escalate)

def log_portal_notice(
    gstin: str,
    form_type: str,
    notice_ref_id: str,
    issue_date_str: str,
    demand_rs: float = 0.0,
    due_date_str: str = "",
    section_invoked: str = "",
    remarks: str = "",
    fy: str | None = None,
) -> None:
    if not MASTER_CSV.exists():
        raise FileNotFoundError(f"Missing {MASTER_CSV}. Ensure client_master.csv exists.")

    with open(MASTER_CSV, encoding="utf-8-sig") as f:
        clients = list(csv.DictReader(f))

    fy = fy or current_financial_year()
    sync_and_evaluate_notices(clients, fy)
    notice_csv = report_paths.annual_report(fy, f"gst_notices_register_{fy}.csv")
    df = pd.read_csv(notice_csv, dtype=str).fillna("")

    gstin_clean = gstin.strip().upper()
    form_clean = form_type.strip().upper()
    ref_clean = notice_ref_id.strip().upper()

    match_client = next((c for c in clients if c.get("gstin", "").strip().upper() == gstin_clean), None)
    if not match_client:
        raise ValueError(f"GSTIN {gstin_clean} not found in client_master.csv")

    issue_dt = datetime.strptime(issue_date_str.strip(), "%Y-%m-%d").date()
    if due_date_str:
        due_dt = datetime.strptime(due_date_str.strip(), "%Y-%m-%d").date()
    else:
        sla_days = notice_sla_days().get(form_clean, app_settings.integer("notice_sla_other_days"))
        due_dt = issue_dt + timedelta(days=sla_days)

    new_row: dict[str, str] = {
        "notice_ref_id": ref_clean,
        "client_code": match_client["client_code"].strip().upper(),
        "legal_name": match_client["legal_name"].strip(),
        "gstin": gstin_clean,
        "financial_year": fy,
        "form_type": form_clean,
        "section_invoked": section_invoked.strip() or ("Sec 61" if form_clean == "ASMT-10" else "Sec 73/74"),
        "issue_date": issue_dt.strftime("%Y-%m-%d"),
        "reply_due_date": due_dt.strftime("%Y-%m-%d"),
        "days_remaining": str((due_dt - date.today()).days),
        "sla_status": "OPEN",
        "demand_amount_rs": f"{float(demand_rs):.2f}",
        "reply_arn": "",
        "reply_filed_date": "",
        "notice_pdf_sha256": "",
        "remarks": remarks.strip(),
    }

    df = df[df["notice_ref_id"].str.upper() != ref_clean]
    df = pd.concat([df, pd.DataFrame([new_row])], ignore_index=True)
    df.to_csv(notice_csv, index=False)
    sync_and_evaluate_notices(clients, fy)
    logger.info(
        "[NOTICE LOGGED] %s (%s) | %s | Ref: %s | Reply Due: %s",
        new_row["client_code"], gstin_clean, form_clean, ref_clean, due_dt,
    )

def log_notice_reply(notice_ref_id: str, reply_arn: str, reply_date_str: str, fy: str | None = None) -> None:
    fy = fy or current_financial_year()
    notice_csv = report_paths.annual_report(fy, f"gst_notices_register_{fy}.csv")
    if not notice_csv.exists():
        raise FileNotFoundError(f"Missing {notice_csv}.")
    df = pd.read_csv(notice_csv, dtype=str).fillna("")
    mask = df["notice_ref_id"].str.upper() == notice_ref_id.strip().upper()
    if not mask.any():
        raise ValueError(f"Notice Ref ID '{notice_ref_id}' not found in {notice_csv.name}")
    df.loc[mask, "reply_arn"] = reply_arn.strip().upper()
    df.loc[mask, "reply_filed_date"] = reply_date_str.strip()
    df.to_csv(notice_csv, index=False)
    logger.info(
        "[NOTICE REPLY LOGGED] Ref: %s -> Reply ARN: %s (%s)",
        notice_ref_id.strip().upper(), reply_arn.strip().upper(), reply_date_str,
    )

def log_arn_entry(gstin: str, period: str, return_type: str, arn: str, filed_date: str) -> None:
    fy = financial_year(period.strip())
    reg_path = report_paths.annual_report(fy, f"filing_register_{fy}.csv")
    if not reg_path.exists():
        raise FileNotFoundError(f"Open the filing tracker for {period} first to create {reg_path.name}.")

    df = pd.read_csv(reg_path, dtype=str).fillna("")
    mask = (
        (df["gstin"].str.upper() == gstin.strip().upper())
        & (df["period"].str.strip() == period.strip())
        & (df["return_type"].str.upper() == return_type.strip().upper())
    )
    if not mask.any():
        raise ValueError(f"No matching entry in {reg_path.name} for {gstin} | {period} | {return_type}")

    df.loc[mask, "arn"] = arn.strip().upper()
    df.loc[mask, "filed_date"] = filed_date.strip()
    df.to_csv(reg_path, index=False)
    logger.info("[ARN LOGGED] %s | %s | %s -> ARN: %s (Filed: %s)", gstin, period, return_type, arn.strip().upper(), filed_date)


def _number(value: object) -> float:
    try:
        return float(str(value).replace(",", "").strip() or 0)
    except ValueError:
        return 0.0


def clean_arn(arn: str) -> str:
    """An acknowledgement number as stored: upper case, letters and digits only. Raises ValueError when blank."""
    cleaned = arn.strip().upper()
    if not cleaned or not cleaned.isalnum():
        raise ValueError("Enter the ARN: letters and digits only, as shown on the GST portal acknowledgement.")
    return cleaned


def _read_clients() -> list[dict[str, str]]:
    if not MASTER_CSV.exists():
        raise FileNotFoundError(f"Missing {MASTER_CSV}. Ensure client_master.csv exists.")
    with open(MASTER_CSV, encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def notice_alerts(fy: str) -> list[NoticeAlert]:
    """What emailing the partners now would report: the urgent notices not yet reported at their level."""
    return plan_notice_alerts(sync_and_evaluate_notices(_read_clients(), fy), fy)


def email_notice_alerts(fy: str) -> int:
    """Email the partners about those notices. Returns how many notices the email reported."""
    return send_partner_notice_sla_alerts(sync_and_evaluate_notices(_read_clients(), fy), fy=fy)


def _notice_rows(notices_df: pd.DataFrame) -> list[NoticeRow]:
    return [
        NoticeRow(
            ref_id=str(r["notice_ref_id"]), client_code=str(r["client_code"]), legal_name=str(r["legal_name"]),
            gstin=str(r["gstin"]), form_type=str(r["form_type"]), reply_due=str(r["reply_due_date"]),
            days_remaining=int(_number(r["days_remaining"])), status=str(r["sla_status"]), demand=_number(r["demand_amount_rs"]),
            reply_arn=str(r["reply_arn"]), remarks=str(r["remarks"]),
        )
        for _, r in notices_df.iterrows()
    ]


def load_notices(fy: str) -> list[NoticeRow]:
    """The financial year's notices with their deadlines brought up to date."""
    return _notice_rows(sync_and_evaluate_notices(_read_clients(), fy))


def load_tracker(period: str) -> TrackerSnapshot:
    """Bring the period's filing register and the notices register up to date and return them for display."""
    clients = _read_clients()
    fy = financial_year(period)
    reg_df = sync_filing_register(clients, [period], fy)
    notices_df = sync_and_evaluate_notices(clients, fy)

    filings = [
        FilingRow(
            client_code=str(r["client_code"]), legal_name=str(r["legal_name"]), gstin=str(r["gstin"]), period=str(r["period"]),
            return_type=str(r["return_type"]), due_date=str(r["due_date"]), status=str(r["filing_status"]),
            arn=str(r["arn"]), filed_date=str(r["filed_date"]), late_fee=_number(r["late_fee_rs"]),
        )
        for _, r in reg_df[reg_df["period"] == period].iterrows()
    ]
    notices = _notice_rows(notices_df)
    choices = [
        ClientChoice(c.get("client_code", "").strip().upper(), c.get("legal_name", "").strip(), c.get("gstin", "").strip().upper())
        for c in clients
        if c.get("gstin", "").strip()
    ]
    registers = report_paths.annual_report(fy, f"filing_register_{fy}.csv").parent
    return TrackerSnapshot(period, fy, filings, notices, choices, registers)

def generate_annual_gstr9_audit(
    clients: list[dict[str, str]], reg_df: pd.DataFrame, notices_df: pd.DataFrame, fy: str | None = None
) -> tuple[pd.DataFrame, Path]:
    fy = fy or current_financial_year()
    annual_rows: list[AnnualAuditRow] = []
    for c in clients:
        code = c.get("client_code", "").strip().upper()
        name = c.get("legal_name", "").strip()
        gstin = c.get("gstin", "").strip().upper()

        tot_books_sales = 0.0
        tot_g1_filed = 0.0
        tot_books_itc = 0.0
        tot_3b_itc = 0.0
        tot_cash_due = 0.0

        for p in fy_periods(fy):
            m = load_period_metrics(code, gstin, p)
            tot_books_sales += m["books_sales_tax"]
            tot_g1_filed += m["gstr1_filed_tax"]
            tot_books_itc += m["books_purch_itc"]
            tot_3b_itc += m["gstr3b_itc_claimed"]
            tot_cash_due += m["net_cash_due"]

        c_reg = reg_df[reg_df["gstin"] == gstin]
        filed_cnt = int(c_reg["filing_status"].str.startswith("FILED").sum())
        pending_cnt = int(c_reg["filing_status"].apply(is_unfiled).sum())
        tot_late_fee = round(pd.to_numeric(c_reg["late_fee_rs"], errors="coerce").fillna(0).sum(), 2)
        tot_interest = round(pd.to_numeric(c_reg["interest_rs"], errors="coerce").fillna(0).sum(), 2)
        open_notices = int((notices_df["gstin"] == gstin).sum() - ((notices_df["gstin"] == gstin) & (notices_df["sla_status"] == "REPLIED_CLOSED")).sum()) if not notices_df.empty else 0

        outward_var = round(tot_books_sales - tot_g1_filed, 2)
        itc_var = round(tot_books_itc - tot_3b_itc, 2)
        audit_flag = "TALLIED_FOR_GSTR9" if (abs(outward_var) <= 1.0 and abs(itc_var) <= 1.0) else "VARIANCE_REVIEW_NEEDED"

        annual_rows.append({
            "client_code": code,
            "legal_name": name,
            "gstin": gstin,
            "returns_filed": filed_cnt,
            "returns_pending": pending_cnt,
            "open_notices": open_notices,
            "fy_books_outward_tax": round(tot_books_sales, 2),
            "fy_gstr1_outward_tax": round(tot_g1_filed, 2),
            "outward_variance_9c": outward_var,
            "fy_books_inward_itc": round(tot_books_itc, 2),
            "fy_gstr3b_claimed_itc": round(tot_3b_itc, 2),
            "itc_variance_9c": itc_var,
            "fy_net_cash_payable": round(tot_cash_due, 2),
            "accrued_late_fee_rs": tot_late_fee,
            "accrued_interest_rs": tot_interest,
            "gstr9_readiness": audit_flag,
        })

    annual_df = pd.DataFrame(annual_rows)
    xlsx_out = report_paths.annual_report(fy, f"GSTR9_Annual_Audit_{fy}.xlsx")
    with pd.ExcelWriter(xlsx_out, engine="openpyxl") as writer:
        annual_df.to_excel(writer, sheet_name="GSTR9_9C_Annual_Rollup", index=False)
        reg_df.to_excel(writer, sheet_name="Monthly_ARN_Register", index=False)
        notices_df.to_excel(writer, sheet_name="Portal_Notices_Tracker", index=False)
    return annual_df, xlsx_out

def run_step11(
    period: str | None = None,
    run_annual: bool = False,
    send_alerts: bool = False,
    dry_run: bool = False,
) -> None:
    if not MASTER_CSV.exists():
        raise FileNotFoundError(f"Missing {MASTER_CSV}. Ensure client_master.csv exists.")

    period = period or app_settings.default_period()
    with open(MASTER_CSV, encoding="utf-8-sig") as f:
        clients = list(csv.DictReader(f))

    fy = financial_year(period)
    periods_to_sync = fy_periods(fy) if run_annual else [period]
    reg_df = sync_filing_register(clients, periods_to_sync, fy)
    notices_df = sync_and_evaluate_notices(clients, fy)

    p_view = reg_df[reg_df["period"] == period].copy()
    p_view["legal_name"] = p_view["legal_name"].str[:18]
    logger.info(
        "=== STEP 11-N FILING & ARN TRACKER | Period: %s ===\n%s",
        period,
        p_view[["client_code", "legal_name", "return_type", "due_date", "filing_status", "arn", "late_fee_rs", "interest_rs"]]
        .to_string(index=False),
    )

    if not notices_df.empty:
        open_n = notices_df[notices_df["sla_status"] != "REPLIED_CLOSED"].copy()
        if not open_n.empty:
            open_n["legal_name"] = open_n["legal_name"].str[:18]
            logger.info(
                "=== ACTIVE PORTAL NOTICES / DRC-01 / ASMT-10 (%s Open) ===\n%s",
                len(open_n),
                open_n[["client_code", "legal_name", "form_type", "notice_ref_id", "reply_due_date", "sla_status", "demand_amount_rs"]]
                .to_string(index=False),
            )
        else:
            logger.info("=== ACTIVE PORTAL NOTICES / DRC-01 / ASMT-10 (0 Open) ===\nAll logged portal notices are closed with reply ARNs.")

    if send_alerts or dry_run:
        send_partner_notice_sla_alerts(notices_df, dry_run=dry_run, fy=fy)

    if run_annual:
        annual_df, xlsx_out = generate_annual_gstr9_audit(clients, reg_df, notices_df, fy)
        disp = annual_df[["client_code", "legal_name", "returns_filed", "open_notices", "outward_variance_9c", "itc_variance_9c", "gstr9_readiness"]].copy()
        disp["legal_name"] = disp["legal_name"].str[:18]
        logger.info(
            "=== ANNUAL GSTR-9 / 9C BOOKS-VS-FILED SUMMARY (%s) ===\n%s\n\n[Saved] Annual GSTR-9/9C Audit Workbook: %s",
            fy, disp.to_string(index=False), xlsx_out,
        )
    else:
        logger.info(
            "[Saved] Filing Register: %s | Notices Register: %s",
            report_paths.annual_report(fy, f"filing_register_{fy}.csv"),
            report_paths.annual_report(fy, f"gst_notices_register_{fy}.csv"),
        )

def main() -> None:
    setup_logging()
    if "--log-arn" in sys.argv:
        idx = sys.argv.index("--log-arn")
        gstin_arg = sys.argv[idx + 1]
        period_arg = sys.argv[idx + 2]
        rtype_arg = sys.argv[idx + 3]
        arn_arg = sys.argv[idx + 4]
        fdate_arg = sys.argv[idx + 5] if len(sys.argv) > idx + 5 and not sys.argv[idx + 5].startswith("--") else date.today().strftime("%Y-%m-%d")
        log_arn_entry(gstin_arg, period_arg, rtype_arg, arn_arg, fdate_arg)
        run_step11(period=period_arg, run_annual="--annual-gstr9" in sys.argv)
    elif "--log-notice" in sys.argv:
        idx = sys.argv.index("--log-notice")
        gstin_arg = sys.argv[idx + 1]
        form_arg = sys.argv[idx + 2]
        ref_arg = sys.argv[idx + 3]
        issue_arg = sys.argv[idx + 4]
        demand_arg = float(sys.argv[idx + 5]) if len(sys.argv) > idx + 5 and not sys.argv[idx + 5].startswith("--") else 0.0
        due_arg = sys.argv[idx + 6] if len(sys.argv) > idx + 6 and not sys.argv[idx + 6].startswith("--") else ""
        log_portal_notice(gstin_arg, form_arg, ref_arg, issue_arg, demand_rs=demand_arg, due_date_str=due_arg)
    elif "--log-notice-reply" in sys.argv:
        idx = sys.argv.index("--log-notice-reply")
        ref_arg = sys.argv[idx + 1]
        rarn_arg = sys.argv[idx + 2]
        rdate_arg = sys.argv[idx + 3] if len(sys.argv) > idx + 3 and not sys.argv[idx + 3].startswith("--") else date.today().strftime("%Y-%m-%d")
        log_notice_reply(ref_arg, rarn_arg, rdate_arg)
        run_step11(run_annual="--annual-gstr9" in sys.argv)
    else:
        target_period = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("--") else None
        run_step11(
            period=target_period,
            run_annual="--annual-gstr9" in sys.argv,
            send_alerts="--send-notice-alerts" in sys.argv,
            dry_run="--dry-run" in sys.argv,
        )


if __name__ == "__main__":
    main()
