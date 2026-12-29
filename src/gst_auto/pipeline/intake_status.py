import csv
import logging
import sys
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

import pandas as pd

from gst_auto.core import app_settings, data_paths, report_paths
from gst_auto.core.exceptions_util import clear_report_csv
from gst_auto.core.log_config import setup_logging
from gst_auto.core.periods import financial_year
from gst_auto.core.workspace import CLIENTS_DIR
from gst_auto.models import ClientUpload, UploadStatusReport

BASE_DIR = CLIENTS_DIR
logger = logging.getLogger(__name__)
MASTER_CSV = data_paths.data_file("client_master.csv")

# Where a client's period stands
FOLDER_MISSING = "FOLDER_MISSING"
PENDING_UPLOAD = "PENDING_UPLOAD"
IN_QUEUE = "IN_QUEUE"
NEEDS_REVIEW = "NEEDS_REVIEW"
READY = "READY_FOR_STEP3"


def pending_uploads(report: UploadStatusReport) -> list[ClientUpload]:
    """The clients who have not uploaded anything for the period."""
    return [client for client in report.clients if client.status == PENDING_UPLOAD]


def count_csv_rows(csv_path: Path) -> int:
    if not csv_path.exists():
        return 0
    try:
        df = pd.read_csv(csv_path)
        return len(df)
    except Exception:
        logger.warning("Could not count the rows of %s", csv_path, exc_info=True)
        return 0


def count_files(folder: Path) -> int:
    if not folder.exists():
        return 0
    return sum(1 for f in folder.iterdir() if f.is_file() and not f.name.startswith("."))


def build_reminder_message(legal_name: str, gstin: str, period: str) -> str:
    return (
        f"Dear {legal_name}, gentle reminder to share your GST sales/purchase bills "
        f"and bank/export sheets for GSTIN {gstin} (Period: {period}) so we can complete "
        f"reconciliation and timely return filing."
    )


class UploadState(NamedTuple):
    status: str
    received: int  # files received: waiting, archived or failed
    clean: int  # bills read without problems
    exceptions: int  # held bills and failed files


def upload_state(period_dir: Path) -> UploadState:
    """Where one client's uploads for the period stand. Only reads."""
    raw_dir = period_dir / "01_Raw_Uploads"
    proc_dir = period_dir / "02_Processed"
    exc_dir = period_dir / "03_Exceptions"

    queued_files = count_files(raw_dir)
    archived_files = count_files(proc_dir / "raw_archive")
    clean_rows = count_csv_rows(proc_dir / "canonical_ready.csv")
    exception_rows = count_csv_rows(exc_dir / "intake_exceptions.csv")
    failed_files = sum(1 for x in exc_dir.glob("FAILED_*") if x.is_file()) if exc_dir.exists() else 0
    total_received = queued_files + archived_files + failed_files

    if not period_dir.exists():
        status = FOLDER_MISSING
    elif total_received == 0:
        status = PENDING_UPLOAD
    elif queued_files > 0:
        status = IN_QUEUE
    elif exception_rows > 0 or failed_files > 0:
        status = NEEDS_REVIEW
    else:
        status = READY
    return UploadState(status, total_received, clean_rows, exception_rows + failed_files)


def scan_intake_status(period: str | None = None) -> UploadStatusReport:
    if not MASTER_CSV.exists():
        raise FileNotFoundError(f"Missing {MASTER_CSV}. Ensure client_master.csv exists.")

    period = period or app_settings.default_period()
    clients: list[ClientUpload] = []
    pending_reminders: list[dict[str, str]] = []

    with open(MASTER_CSV, encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for client in reader:
            code = client.get("client_code", "").strip().upper()
            name = client.get("legal_name", "").strip()
            gstin = client.get("gstin", "").strip().upper()
            freq = client.get("filing_frequency", "Monthly").strip()
            email = client.get("client_email", "").strip()
            whatsapp = client.get("client_whatsapp", "").strip()

            period_dir = BASE_DIR / f"{code}_{gstin}" / financial_year(period) / period
            state = upload_state(period_dir)

            clients.append(ClientUpload(
                code, name, gstin, freq, state.received, state.clean, state.exceptions, state.status, email,
            ))

            if state.status == PENDING_UPLOAD:
                pending_reminders.append({
                    "client_code": code,
                    "legal_name": name,
                    "gstin": gstin,
                    "period": period,
                    "client_email": email,
                    "client_whatsapp": whatsapp,
                    "reminder_text": build_reminder_message(name, gstin, period),
                })

    report_df = pd.DataFrame([
        {
            "Code": c.code, "Client": c.name[:24], "GSTIN": c.gstin, "Freq": c.frequency, "Files": c.files,
            "Clean": c.clean, "Exceptions": c.exceptions, "Status": c.status,
        }
        for c in clients
    ])

    if report_df.empty:
        logger.info("=== GST INTAKE DASHBOARD | Period: %s | Run: %s ===", period, f"{datetime.now():%Y-%m-%d %H:%M}")
        logger.warning("No clients found in client_master.csv.")
        return UploadStatusReport(period, [], None)

    summary = report_df["Status"].value_counts().to_dict()
    counts = "\n".join(f"  {k}: {v} client(s)" for k, v in summary.items())
    logger.info(
        "=== GST INTAKE DASHBOARD | Period: %s | Run: %s ===\n%s\n\n--- Summary ---\n%s",
        period, f"{datetime.now():%Y-%m-%d %H:%M}", report_df.to_string(index=False), counts,
    )

    out_csv = report_paths.period_report(period, report_paths.INTAKE, f"pending_reminders_{period}.csv")
    if pending_reminders:
        pd.DataFrame(pending_reminders).to_csv(out_csv, index=False)
        logger.warning(
            "[Action Needed] %s client(s) have 0 uploads. Saved follow-up list with reminder messages to: %s",
            len(pending_reminders), out_csv,
        )
    else:
        clear_report_csv(out_csv)
        logger.info("[All Clear] Every client has uploaded files for this period.")
    return UploadStatusReport(period, clients, out_csv if pending_reminders else None)


def main() -> None:
    setup_logging()
    target_period = sys.argv[1] if len(sys.argv) > 1 else None
    scan_intake_status(target_period)


if __name__ == "__main__":
    main()
