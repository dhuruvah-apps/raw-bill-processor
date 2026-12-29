import csv
import logging
import re
from pathlib import Path

from gst_auto.core import app_settings, data_paths
from gst_auto.core.log_config import setup_logging
from gst_auto.core.periods import financial_year, fy_periods
from gst_auto.core.workspace import CLIENTS_DIR

BASE_DIR = CLIENTS_DIR
logger = logging.getLogger(__name__)
MASTER_CSV = data_paths.data_file("client_master.csv")
SUBFOLDERS = ["01_Raw_Uploads", "02_Processed", "03_Exceptions"]

GSTIN_REGEX = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1}$")


def sanitize_code(code: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "", code.strip().upper())


def generate_folders(fy: str | None = None) -> None:
    """Create every client's folders for the twelve months of a financial year: `fy`, or the one the default period
    (Settings > Defaults) falls in."""
    if not MASTER_CSV.exists():
        raise FileNotFoundError(f"Missing {MASTER_CSV}. Create it with your 20 clients first.")

    fy = fy or financial_year(app_settings.default_period())
    periods = fy_periods(fy)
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
            for period in periods:
                for sub in SUBFOLDERS:
                    target_dir = client_root / fy / period / sub
                    target_dir.mkdir(parents=True, exist_ok=True)

            created_clients += 1
            logger.info("[OK] %s_%s (%s) -> %s periods ready", code, gstin, name, len(periods))

    logger.info("Summary: Provisioned folders for %s clients under %s", created_clients, BASE_DIR)
    if skipped_rows:
        logger.warning("Skipped invalid rows:")
        for item in skipped_rows:
            logger.warning("  Row %s: %s | %s -> %s", *item)


def main() -> None:
    setup_logging()
    generate_folders()


if __name__ == "__main__":
    main()
