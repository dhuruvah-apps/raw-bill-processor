"""Export canonical bill rows as Tally Prime voucher-import XML."""
from __future__ import annotations

import csv
import sys
from typing import TYPE_CHECKING, Any, cast

import pandas as pd

from gst_auto.core import data_paths
from gst_auto.core.log_config import setup_logging
from gst_auto.core.workspace import CLIENTS_DIR
from gst_auto.pipeline.bill_review import approved_bill_hashes
from gst_auto.pipeline.tally_xml import build_tally_xml

if TYPE_CHECKING:
    from pathlib import Path

BASE_DIR = CLIENTS_DIR
MASTER_CSV = data_paths.data_file("client_master.csv")
DEFAULT_PERIOD = "11-2026"


def financial_year(period: str) -> str:
    month, year = (int(part) for part in period.split("-", 1))
    if month >= 4:
        return f"{year}-{str(year + 1)[-2:]}"
    return f"{year - 1}-{str(year)[-2:]}"


def export_tally_xml(period: str = DEFAULT_PERIOD, include_unapproved: bool = False) -> list[Path]:
    if not MASTER_CSV.exists():
        raise FileNotFoundError(f"Missing {MASTER_CSV}. Ensure client_master.csv exists.")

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
                print(f"[Tally XML] {code} | {period} | no approved bills")
                continue
        rows = [cast("dict[str, Any]", row) for row in df.to_dict(orient="records")]
        xml = build_tally_xml(rows, name)
        output_path.write_text(xml, encoding="utf-8")
        output_paths.append(output_path)
        print(f"[Tally XML] {code} | {period} | {len(df)} vouchers -> {output_path}")

    if not output_paths:
        print(f"No canonical bill rows found for period {period}.")
    return output_paths


def main(argv: list[str] | None = None) -> int:
    setup_logging()
    args = list(sys.argv[1:] if argv is None else argv)
    period = args[0] if args and not args[0].startswith("--") else DEFAULT_PERIOD
    export_tally_xml(period, include_unapproved="--include-unapproved" in args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
