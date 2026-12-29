"""Table columns, bill detail formatting and source-file previews."""
from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any, cast

import pymupdf
from PySide6.QtGui import QPixmap

from gst_auto.ui.translations import text

TABLE_COLUMN_KEYS = [
    "client", "invoice", "direction", "party", "party_gstin", "state",
    "hsn_sac", "taxable", "cgst", "sgst", "igst", "cess", "grand_total", "status",
]
ROW_FIELDS = [
    "client_code",
    "invoice_no",
    "supply_direction",
    "counterparty_name",
    "counterparty_gstin",
    "pos_state_code",
    "hsn_sac",
    "taxable_value",
    "cgst",
    "sgst",
    "igst",
    "cess",
    "grand_total",
    "approval_status",
]


def format_items(items_json: object, language: str = "en") -> str:
    try:
        loaded: object = json.loads(str(items_json))
    except (json.JSONDecodeError, TypeError):
        return text("no_items", language)
    if not isinstance(loaded, list):
        return text("no_items", language)

    lines: list[str] = []
    for item in cast("list[object]", loaded):
        if not isinstance(item, dict):
            continue
        detail = cast("dict[str, Any]", item)
        lines.append(
            f"{detail.get('item_description', '')} | "
            f"{text('qty', language)}={detail.get('quantity', '')} | "
            f"{text('rate', language)}={detail.get('rate', '')} | "
            f"{text('taxable', language)}={detail.get('taxable_value', '')} | "
            f"{text('gst', language)}={detail.get('tax_rate', '')}%"
        )
    return "\n".join(lines) or text("no_items", language)


def source_file_path(period_dir: object, source_file: object) -> Path:
    return Path(str(period_dir)) / "02_Processed" / "raw_archive" / str(source_file)


def render_preview(path: Path) -> QPixmap | None:
    if not path.exists():
        return None
    if path.suffix.lower() != ".pdf":
        pixmap = QPixmap(str(path))
        return pixmap if not pixmap.isNull() else None

    temp_path: Path | None = None
    try:
        with pymupdf.open(path) as document:
            if len(document) == 0:
                return None
            page_pixmap = document[0].get_pixmap(dpi=120)
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as temp:
                temp_path = Path(temp.name)
            page_pixmap.save(str(temp_path))
        preview = QPixmap(str(temp_path))
        return preview if not preview.isNull() else None
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
