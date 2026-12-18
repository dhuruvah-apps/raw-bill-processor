import csv
import re
from pathlib import Path

from gst_auto.core import data_paths
from gst_auto.core.log_config import setup_logging
from gst_auto.core.workspace import CLIENTS_DIR

BASE_DIR = CLIENTS_DIR
MASTER_CSV = data_paths.data_file("client_master.csv")

# Configure the Financial Year and periods you want pre-created
FINANCIAL_YEAR = "2026-27"
PERIODS = [
    "04-2026", "05-2026", "06-2026", "07-2026", "08-2026", "09-2026",
    "10-2026", "11-2026", "12-2026", "01-2027", "02-2027", "03-2027"
]
SUBFOLDERS = ["01_Raw_Uploads", "02_Processed", "03_Exceptions"]

GSTIN_REGEX = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1}$")


def sanitize_code(code: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "", code.strip().upper())


def generate_folders() -> None:
    if not MASTER_CSV.exists():
        raise FileNotFoundError(f"Missing {MASTER_CSV}. Create it with your 20 clients first.")

    created_clients = 0
    skipped_rows: list[tuple[int, str, str, str]] = []

    with open(MASTER_CSV, encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row_num, row in enumerate(reader, start=2):
            code = sanitize_code(row.get("client_code", ""))
            gstin = row.get("gstin", "").strip().upper()
            name = row.get("legal_name", "").strip()

            if not code or not GSTIN_REGEX.match(gstin):
                skipped_rows.append((row_num, code, gstin, "Invalid client_code or 15-digit GSTIN"))
                continue

            client_root = BASE_DIR / f"{code}_{gstin}"
            for period in PERIODS:
                for sub in SUBFOLDERS:
                    target_dir = client_root / FINANCIAL_YEAR / period / sub
                    target_dir.mkdir(parents=True, exist_ok=True)

            created_clients += 1
            print(f"[OK] {code}_{gstin} ({name}) -> {len(PERIODS)} periods ready")

    print(f"\nSummary: Provisioned folders for {created_clients} clients under {BASE_DIR}")
    if skipped_rows:
        print("Skipped invalid rows:")
        for item in skipped_rows:
            print(f"  Row {item[0]}: {item[1]} | {item[2]} -> {item[3]}")


def main() -> None:
    setup_logging()
    generate_folders()


if __name__ == "__main__":
    main()
