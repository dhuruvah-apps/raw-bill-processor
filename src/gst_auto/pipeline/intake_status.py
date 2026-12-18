import csv
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

from gst_auto.core import data_paths, report_paths
from gst_auto.core.exceptions_util import clear_report_csv
from gst_auto.core.log_config import setup_logging
from gst_auto.core.workspace import CLIENTS_DIR

BASE_DIR = CLIENTS_DIR
MASTER_CSV = data_paths.data_file("client_master.csv")
FINANCIAL_YEAR = "2026-27"
DEFAULT_PERIOD = "11-2026"


def count_csv_rows(csv_path: Path) -> int:
    if not csv_path.exists():
        return 0
    try:
        df = pd.read_csv(csv_path)
        return len(df)
    except Exception:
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


def scan_intake_status(period: str = DEFAULT_PERIOD) -> None:
    if not MASTER_CSV.exists():
        raise FileNotFoundError(f"Missing {MASTER_CSV}. Ensure client_master.csv exists.")

    rows: list[dict[str, str | int]] = []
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

            period_dir = BASE_DIR / f"{code}_{gstin}" / FINANCIAL_YEAR / period
            raw_dir = period_dir / "01_Raw_Uploads"
            proc_dir = period_dir / "02_Processed"
            exc_dir = period_dir / "03_Exceptions"
            archive_dir = proc_dir / "raw_archive"

            queued_files = count_files(raw_dir)
            archived_files = count_files(archive_dir)
            clean_rows = count_csv_rows(proc_dir / "canonical_ready.csv")
            exception_rows = count_csv_rows(exc_dir / "intake_exceptions.csv")
            failed_files = sum(
                1 for x in exc_dir.glob("FAILED_*") if x.is_file()
            ) if exc_dir.exists() else 0

            total_received = queued_files + archived_files + failed_files

            if not period_dir.exists():
                status = "FOLDER_MISSING"
            elif total_received == 0:
                status = "PENDING_UPLOAD"
            elif queued_files > 0:
                status = "IN_QUEUE"
            elif exception_rows > 0 or failed_files > 0:
                status = "NEEDS_REVIEW"
            else:
                status = "READY_FOR_STEP3"

            rows.append({
                "Code": code,
                "Client": name[:24],
                "GSTIN": gstin,
                "Freq": freq,
                "Files": total_received,
                "Clean": clean_rows,
                "Exceptions": exception_rows + failed_files,
                "Status": status,
            })

            if status == "PENDING_UPLOAD":
                pending_reminders.append({
                    "client_code": code,
                    "legal_name": name,
                    "gstin": gstin,
                    "period": period,
                    "client_email": email,
                    "client_whatsapp": whatsapp,
                    "reminder_text": build_reminder_message(name, gstin, period),
                })

    report_df = pd.DataFrame(rows)

    print(f"\n=== GST INTAKE DASHBOARD | Period: {period} | Run: {datetime.now():%Y-%m-%d %H:%M} ===\n")
    if report_df.empty:
        print("No clients found in client_master.csv.")
        return

    print(report_df.to_string(index=False))

    summary = report_df["Status"].value_counts().to_dict()
    print("\n--- Summary ---")
    for k, v in summary.items():
        print(f"  {k}: {v} client(s)")

    if pending_reminders:
        out_csv = report_paths.period_report(period, report_paths.INTAKE, f"pending_reminders_{period}.csv")
        pd.DataFrame(pending_reminders).to_csv(out_csv, index=False)
        print(f"\n[Action Needed] {len(pending_reminders)} client(s) have 0 uploads.")
        print(f"Saved follow-up list with reminder messages to: {out_csv}\n")
    else:
        clear_report_csv(report_paths.period_report(period, report_paths.INTAKE, f"pending_reminders_{period}.csv"))
        print("\n[All Clear] Every client has uploaded files for this period.\n")


def main() -> None:
    setup_logging()
    target_period = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_PERIOD
    scan_intake_status(target_period)


if __name__ == "__main__":
    main()
