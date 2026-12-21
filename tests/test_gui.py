"""Tests for GUI helpers and backend wiring."""
from __future__ import annotations

from typing import TYPE_CHECKING

from gst_auto import gui

if TYPE_CHECKING:
    from pathlib import Path


def test_format_items_handles_json() -> None:
    value = '[{"item_description":"Cake","quantity":2,"rate":850,"taxable_value":1700,"tax_rate":5}]'
    text = gui.format_items(value)
    assert "Cake" in text
    assert "qty=2" in text
    assert "GST=5%"


def test_format_items_handles_invalid_json() -> None:
    assert gui.format_items("bad json") == "No item details available."


def test_translation_supports_tamil() -> None:
    assert gui.text("approve", "ta") == "அங்கீகரி"
    assert gui.text("pending_count", "ta", count=3) == "3 நிலுவையில் உள்ள பில்(கள்)"
    assert gui.data_text("supply_direction", "SALES", "ta") == "விற்பனை"
    assert gui.data_text("approval_status", "APPROVED", "ta") == "அங்கீகரிக்கப்பட்டது"


def test_format_items_uses_tamil_labels() -> None:
    value = '[{"item_description":"Cake","quantity":2,"rate":850,"taxable_value":1700,"tax_rate":5}]'
    text = gui.format_items(value, "ta")
    assert "அளவு=2" in text
    assert "GST=5%" in text


def test_source_file_path_uses_raw_archive(tmp_path: Path) -> None:
    path = gui.source_file_path(tmp_path, "bill1.png")
    assert path == tmp_path / "02_Processed" / "raw_archive" / "bill1.png"
