"""Export canonical bill rows as Tally Prime voucher-import XML."""
from __future__ import annotations

import csv
import logging
import sys
from typing import TYPE_CHECKING, Any, cast

import pandas as pd

from gst_auto.core import app_settings, data_paths
from gst_auto.core.log_config import audit, setup_logging
from gst_auto.core.periods import financial_year
from gst_auto.core.workspace import CLIENTS_DIR
from gst_auto.pipeline.bill_review import approved_bill_hashes
from gst_auto.pipeline.tally_xml import build_tally_xml

if TYPE_CHECKING:
    from pathlib import Path

BASE_DIR = CLIENTS_DIR
logger = logging.getLogger(__name__)
MASTER_CSV = data_paths.data_file("client_master.csv")


def export_tally_xml(period: str | None = None, include_unapproved: bool = False) -> list[Path]:
    if not MASTER_CSV.exists():
        raise FileNotFoundError(f"Missing {MASTER_CSV}. Ensure client_master.csv exists.")

    period = period or app_settings.default_period()
    fy = financial_year(period)
    output_paths: list[Path] = []
    with open(MASTER_CSV, encoding="utf-8-sig") as f:
        clients = list(csv.DictReader(f))

    for client in clients:
        code = client.get("client_code", "").strip()
        gstin = client.get("gstin", "").strip().upper()
        name = client.get("legal_name", "").strip()
        if not code or not gstin:
            continue

        processed_dir = BASE_DIR / f"{code}_{gstin}" / fy / period / "02_Processed"
        canonical_path = processed_dir / "canonical_ready.csv"
        output_path = processed_dir / f"tally_import_{period}.xml"
        if not canonical_path.exists():
            output_path.unlink(missing_ok=True)
            continue

        df = pd.read_csv(canonical_path, dtype=str, keep_default_na=False)
        if df.empty:
            continue
        if not include_unapproved:
            approved_hashes = approved_bill_hashes(processed_dir)
            df = df[df["record_hash"].isin(approved_hashes)]
            if df.empty:
                output_path.unlink(missing_ok=True)
                logger.info("[Tally XML] %s | %s | no approved bills", code, period)
                continue
        rows = [cast("dict[str, Any]", row) for row in df.to_dict(orient="records")]
        xml = build_tally_xml(rows, name)
        output_path.write_text(xml, encoding="utf-8")
        output_paths.append(output_path)
        logger.info("[Tally XML] %s | %s | %s vouchers -> %s", code, period, len(df), output_path)

    if not output_paths:
        logger.info("No canonical bill rows found for period %s.", period)
    audit("tally export", period=period, files=len(output_paths), include_unapproved=include_unapproved)
    return output_paths


def main(argv: list[str] | None = None) -> int:
    setup_logging()
    args = list(sys.argv[1:] if argv is None else argv)
    period = args[0] if args and not args[0].startswith("--") else None
    export_tally_xml(period, include_unapproved="--include-unapproved" in args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
