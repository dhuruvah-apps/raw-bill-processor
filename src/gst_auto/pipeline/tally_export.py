"""Export canonical bill rows as Tally Prime voucher-import XML."""
from __future__ import annotations

import csv
import logging
import sys
from typing import TYPE_CHECKING, Any, cast
from xml.etree import ElementTree as ET

import pandas as pd

from gst_auto.core import app_settings, data_paths
from gst_auto.core.log_config import audit, setup_logging
from gst_auto.core.periods import financial_year
from gst_auto.core.workspace import CLIENTS_DIR
from gst_auto.models import TallyFile
from gst_auto.pipeline.bill_review import approved_bill_hashes
from gst_auto.pipeline.tally_xml import build_tally_xml

if TYPE_CHECKING:
    from pathlib import Path

BASE_DIR = CLIENTS_DIR
logger = logging.getLogger(__name__)
MASTER_CSV = data_paths.data_file("client_master.csv")


def _read_clients() -> list[dict[str, str]]:
    if not MASTER_CSV.exists():
        raise FileNotFoundError(f"Missing {MASTER_CSV}. Ensure client_master.csv exists.")
    with open(MASTER_CSV, encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def tally_folder(code: str, gstin: str, period: str) -> Path:
    """The folder a client's Tally file for the period is written to."""
    return BASE_DIR / f"{code}_{gstin}" / financial_year(period) / period / "02_Processed"


def tally_file_name(period: str) -> str:
    return f"tally_import_{period}.xml"


def export_tally_files(period: str | None = None, include_unapproved: bool = False) -> list[TallyFile]:
    """Write each client's Tally voucher file from its approved bills and return what was written. A client with no
    approved bills gets no file, and a file left from an earlier export is removed."""
    clients = _read_clients()
    period = period or app_settings.default_period()
    written: list[TallyFile] = []

    for client in clients:
        code = client.get("client_code", "").strip()
        gstin = client.get("gstin", "").strip().upper()
        name = client.get("legal_name", "").strip()
        if not code or not gstin:
            continue

        processed_dir = tally_folder(code, gstin, period)
        canonical_path = processed_dir / "canonical_ready.csv"
        output_path = processed_dir / tally_file_name(period)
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
        written.append(TallyFile(code, name, output_path, len(df)))
        logger.info("[Tally XML] %s | %s | %s vouchers -> %s", code, period, len(df), output_path)

    if not written:
        logger.info("No canonical bill rows found for period %s.", period)
    audit("tally export", period=period, files=len(written), include_unapproved=include_unapproved)
    return written


def export_tally_xml(period: str | None = None, include_unapproved: bool = False) -> list[Path]:
    return [file.path for file in export_tally_files(period, include_unapproved)]


def list_tally_files(period: str) -> list[TallyFile]:
    """The Tally files the last export left for the period, with how many vouchers each holds. Writes nothing."""
    found: list[TallyFile] = []
    for client in _read_clients():
        code = client.get("client_code", "").strip()
        gstin = client.get("gstin", "").strip().upper()
        if not code or not gstin:
            continue
        path = tally_folder(code, gstin, period) / tally_file_name(period)
        if not path.is_file():
            continue
        try:
            vouchers = len(ET.parse(path).getroot().findall(".//VOUCHER"))
        except ET.ParseError:
            logger.warning("[Tally XML] %s | %s is not readable XML; export again", code, path.name)
            continue
        found.append(TallyFile(code, client.get("legal_name", "").strip(), path, vouchers))
    return found


def main(argv: list[str] | None = None) -> int:
    setup_logging()
    args = list(sys.argv[1:] if argv is None else argv)
    period = args[0] if args and not args[0].startswith("--") else None
    export_tally_xml(period, include_unapproved="--include-unapproved" in args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
