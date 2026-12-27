"""Tests for GUI helpers and backend wiring."""
from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtWidgets import QApplication, QMessageBox

from gst_auto.core.secrets import missing_required_secrets
from gst_auto.pipeline import master_data
from gst_auto.ui import formatting, translations
from gst_auto.ui.main_window import MainWindow
from gst_auto.ui.master_data_manager import ManageDialog, RecordDialog
from tests.sample_clients import DEMO_CLIENT

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

    from tests.sample_clients import Workspace


def test_actions_are_disabled_with_banner_until_settings_are_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "pw")

    window = MainWindow()
    assert not window.setup_banner.isHidden()
    assert "Gemini API Key" in window.setup_banner_label.text()
    assert not window.process_button.isEnabled()
    assert not window.export_button.isEnabled()
    assert window.import_clients_action.isEnabled()  # master data does not need API keys
    assert window.template_clients_action.isEnabled()

    monkeypatch.setenv("GEMINI_API_KEY", "key")
    window.missing_settings = missing_required_secrets()
    window._refresh_actions()
    assert window.setup_banner.isHidden()
    assert window.process_button.isEnabled()
    window.close()
    assert app is not None


def test_format_items_handles_json() -> None:
    value = '[{"item_description":"Cake","quantity":2,"rate":850,"taxable_value":1700,"tax_rate":5}]'
    text = formatting.format_items(value)
    assert "Cake" in text
    assert "qty=2" in text
    assert "GST=5%"


def test_format_items_handles_invalid_json() -> None:
    assert formatting.format_items("bad json") == "No item details available."


def test_translation_supports_tamil() -> None:
    assert translations.text("approve", "ta") == "அங்கீகரி"
    assert translations.text("pending_count", "ta", count=3) == "3 நிலுவையில் உள்ள பில்(கள்)"
    assert translations.data_text("supply_direction", "SALES", "ta") == "விற்பனை"
    assert translations.data_text("approval_status", "APPROVED", "ta") == "அங்கீகரிக்கப்பட்டது"


def test_format_items_uses_tamil_labels() -> None:
    value = '[{"item_description":"Cake","quantity":2,"rate":850,"taxable_value":1700,"tax_rate":5}]'
    text = formatting.format_items(value, "ta")
    assert "அளவு=2" in text
    assert "GST=5%" in text


def test_source_file_path_uses_raw_archive(tmp_path: Path) -> None:
    path = formatting.source_file_path(tmp_path, "bill1.png")
    assert path == tmp_path / "02_Processed" / "raw_archive" / "bill1.png"


def test_manage_dialog_lists_searches_and_edits_records(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    other = {**DEMO_CLIENT, "client_code": "C2", "legal_name": "Other Traders", "gstin": "27AAPFU0939F1ZV"}
    workspace.write_master(DEMO_CLIENT, other)

    dialog = ManageDialog(master_data.CLIENTS, "en")
    assert dialog.table.rowCount() == 2
    assert dialog.count_label.text() == "2 of 2 record(s)"

    dialog.search.setText("other")
    assert dialog.table.rowCount() == 1
    name_item = dialog.table.item(0, 1)
    assert name_item is not None
    assert name_item.text() == "Other Traders"

    dialog.table.selectRow(0)
    record = dialog._selected()
    assert record is not None
    form = RecordDialog(master_data.CLIENTS, "en", record)
    assert not form.inputs["gstin"].isEnabled()  # locked on an existing record
    assert form.inputs["legal_name"].isEnabled()
    form.inputs["legal_name"].setText("Other Traders Renamed")  # type: ignore[union-attr]
    form.accept()
    dialog._reload()

    assert {r["legal_name"] for r in master_data.list_records(master_data.CLIENTS)} == {
        DEMO_CLIENT["legal_name"],
        "Other Traders Renamed",
    }
    dialog.search.setText("")
    dialog.table.selectRow(0)
    asked: list[str] = []

    def confirm(_parent: object, _title: str, message: str) -> QMessageBox.StandardButton:
        asked.append(message)
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", confirm)
    dialog._delete()

    assert "stay on disk" in asked[0]  # clients warn that folders are kept
    assert [r["client_code"] for r in master_data.list_records(master_data.CLIENTS)] == ["C2"]
    dialog.close()
    assert app is not None
