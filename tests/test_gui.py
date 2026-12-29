"""Tests for GUI helpers and backend wiring."""
from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import pandas as pd
import pytest
from openpyxl import load_workbook
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QInputDialog, QLineEdit, QMessageBox, QTableWidget

from gst_auto.core import exceptions_util
from gst_auto.core.secrets import missing_required_secrets
from gst_auto.models import (
    Bill,
    ClientChoice,
    ClientHygiene,
    ClientOverview,
    ClientUpload,
    FetchResult,
    Gstr1Client,
    Gstr1Overview,
    HygieneReport,
    NewNotice,
    PracticeOverview,
    ReviewCounts,
    SeriesRange,
    UnmatchedEmail,
    UploadStatusReport,
)
from gst_auto.pipeline import (
    bill_review,
    filing_tracker_and_audit,
    gstr1_builder,
    hygiene,
    intake,
    intake_status,
    master_data,
    practice_overview,
    tally_export,
)
from gst_auto.ui import exceptions_dialog, formatting, main_window, translations
from gst_auto.ui.bill_edit_dialog import BillEditDialog
from gst_auto.ui.exceptions_dialog import ExceptionsDialog
from gst_auto.ui.filing_tracker_dialog import ArnDialog, FilingTrackerDialog, NoticeDialog
from gst_auto.ui.gmail_fetch_dialog import GmailFetchResultDialog
from gst_auto.ui.gstr1_dialog import Gstr1Dialog, next_step_text
from gst_auto.ui.hygiene_dialog import HygieneDialog
from gst_auto.ui.main_window import MainWindow
from gst_auto.ui.master_data_manager import ManageDialog, RecordDialog
from gst_auto.ui.practice_overview_dialog import PracticeOverviewDialog, headers
from gst_auto.ui.tones import ATTENTION, OVERDUE_COLOR, TONES, button_style, notice_style
from gst_auto.ui.upload_status_dialog import UploadStatusDialog
from tests.sample_clients import DEMO_CLIENT, SECOND_CLIENT, held_row, write_held

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from email.message import EmailMessage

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


def test_bills_with_review_notes_are_highlighted_and_explained(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    flagged = {"record_hash": "a", "invoice_no": "INV-1", "review_notes": "[DATE] late bill | [TOTALS] items differ"}
    clean = {"record_hash": "b", "invoice_no": "INV-2", "review_notes": ""}

    window._show_rows([flagged, clean])

    flagged_item, clean_item = window.table.item(0, 0), window.table.item(1, 0)
    assert flagged_item is not None
    assert clean_item is not None
    assert flagged_item.background().color().name() == "#fff4ce"
    assert flagged_item.foreground().color().name() == TONES[ATTENTION].text  # readable on a dark theme too
    assert flagged_item.toolTip() == "[DATE] late bill\n[TOTALS] items differ"
    assert clean_item.toolTip() == ""
    window.table.selectRow(0)
    assert window.details.toPlainText().startswith("REVIEW NOTES:\n[DATE] late bill\n[TOTALS] items differ")
    window.table.selectRow(1)
    assert "REVIEW NOTES" not in window.details.toPlainText()
    window.close()
    assert app is not None


def test_edit_dialog_saves_the_values_and_stays_open_on_a_rejected_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    warnings: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, message: warnings.append(message))
    saved: list[tuple[dict[str, str], list[dict[str, str]]]] = []

    def save(changes: dict[str, str], items: list[dict[str, str]]) -> None:
        if changes["counterparty_gstin"] == "BAD":
            raise ValueError("The GSTIN must be 15 characters")
        saved.append((changes, items))

    row = {"counterparty_gstin": "27AAPFU0939F1ZX", "counterparty_name": "Vendor", "invoice_no": "INV-1",
           "invoice_date": "2026-11-05", "review_notes": "[GSTIN] failed the check"}
    dialog = BillEditDialog(Bill.from_row(row), "en", save, notes=row["review_notes"])
    assert dialog.inputs["counterparty_gstin"].text() == "27AAPFU0939F1ZX"

    dialog.inputs["counterparty_gstin"].setText("BAD")
    dialog.accept()
    assert warnings == ["The GSTIN must be 15 characters"]
    assert dialog.result() == 0  # still open for another try

    dialog.inputs["counterparty_gstin"].setText(" 27AAPFU0939F1ZV ")
    dialog.accept()
    (changes, items), = saved
    assert changes["counterparty_gstin"] == "27AAPFU0939F1ZV"
    assert (changes["counterparty_name"], changes["invoice_no"], changes["invoice_date"]) == (
        "Vendor", "INV-1", "2026-11-05")
    assert items == []
    assert dialog.result() == 1
    assert app is not None


EDIT_BILL = Bill.from_row({
    "client_gstin": "33AABCT1234D1Z1", "supply_direction": "PURCHASE", "counterparty_gstin": "27AAPFU0939F1ZV",
    "taxable_value": "1000", "cgst": "0", "sgst": "0", "igst": "180", "cess": "0", "grand_total": "1180",
    "pos_state_code": "33", "hsn_sac": "998311",
    "items_json": '[{"item_description":"Widget","hsn_sac":"998311","quantity":2,"unit":"NOS","rate":500.0,'
                  '"taxable_value":1000.0,"tax_rate":18.0,"igst":180.0}]',
})


def test_edit_dialog_shows_the_amounts_and_line_items(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])

    dialog = BillEditDialog(EDIT_BILL, "en", lambda _c, _i: None)

    assert dialog.inputs["grand_total"].text() == "1180.00"
    assert dialog.inputs["pos_state_code"].text() == "33"
    assert dialog.items() == [{"item_description": "Widget", "hsn_sac": "998311", "quantity": "2", "unit": "NOS",
                               "rate": "500", "taxable_value": "1000", "tax_rate": "18"}]
    dialog._add_item_row({})  # a blank row is ignored when saving
    assert len(dialog.items()) == 1
    dialog.items_table.selectRow(0)
    dialog._delete_selected_items()
    assert dialog.items() == []
    assert app is not None


def test_edit_dialog_asks_the_operator_to_confirm_rates_and_codes_that_were_guessed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    guessed = replace(EDIT_BILL, review_notes="[INFERRED] The GST rate or HSN/SAC of Cake was guessed from the item name.")

    dialog = BillEditDialog(guessed, "en", lambda _c, _i: None, notes=guessed.review_notes)

    assert dialog.guess_box is not None
    assert dialog.guess_box.text() == "I checked the GST rates and HSN/SAC codes that were guessed from the item names"
    assert "confirm_guess" not in dialog.values()  # not ticked: nothing is confirmed
    dialog.guess_box.setChecked(True)
    assert dialog.values()["confirm_guess"] == "Y"
    assert BillEditDialog(EDIT_BILL, "en", lambda _c, _i: None).guess_box is None
    assert app is not None


def test_edit_dialog_asks_about_the_invoice_of_a_note_to_an_unregistered_buyer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    note = replace(EDIT_BILL, voucher_type="CRN", supply_direction="SALES", counterparty_gstin="", original_invoice_no="INV-7")
    saved: list[dict[str, str]] = []

    dialog = BillEditDialog(note, "en", lambda changes, _items: saved.append(changes))

    assert dialog.inputs["original_invoice_no"].text() == "INV-7"
    assert dialog.against_combo is not None
    assert [dialog.against_combo.itemText(i) for i in range(3)] == ["Not known yet", "Yes", "No"]
    assert dialog.values()["against_b2cl"] == ""
    dialog.against_combo.setCurrentIndex(dialog.against_combo.findData("Y"))
    assert dialog.values()["against_b2cl"] == "Y"
    tamil = BillEditDialog(note, "ta", lambda _c, _i: None)
    assert tamil.against_combo is not None and tamil.against_combo.itemText(1) == "ஆம்"

    registered = BillEditDialog(replace(note, counterparty_gstin="27AAPFU0939F1ZV"), "en", lambda _c, _i: None)
    assert "original_invoice_no" in registered.inputs and registered.against_combo is None  # the answer is not needed
    invoice = BillEditDialog(EDIT_BILL, "en", lambda _c, _i: None)
    assert "original_invoice_no" not in invoice.inputs and invoice.against_combo is None
    assert "against_b2cl" not in invoice.values()
    assert app is not None


def test_edit_dialog_recalculates_a_wrong_total_once_then_lets_the_save_refuse_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    shown: list[str] = []
    refused: list[str] = []
    monkeypatch.setattr(QMessageBox, "information", lambda _p, _t, message: shown.append(message))
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, message: refused.append(message))
    saves: list[str] = []

    def save(changes: dict[str, str], _items: list[dict[str, str]]) -> None:
        if abs(float(changes["grand_total"]) - 1580) > 1.5:  # stands in for the backend's total check
            raise ValueError("The total does not equal the taxable value plus taxes")
        saves.append(changes["grand_total"])

    dialog = BillEditDialog(EDIT_BILL, "en", save)
    dialog.inputs["taxable_value"].setText("1400")  # total (1180) no longer matches 1400 + 180

    dialog.accept()  # first try: the total is recalculated for the operator to check
    assert dialog.inputs["grand_total"].text() == "1580.00"
    assert "recalculated to 1580.00" in shown[0]
    assert saves == [] and dialog.result() == 0

    dialog.inputs["grand_total"].setText("9999")  # the operator overrides it with a wrong figure
    dialog.accept()  # second try: no more recalculation, the save is refused
    assert len(shown) == 1
    assert refused == ["The total does not equal the taxable value plus taxes"]
    assert dialog.result() == 0

    dialog.inputs["grand_total"].setText("1580")
    dialog.accept()
    assert saves == ["1580"] and dialog.result() == 1
    assert app is not None


def test_edit_dialog_recalculates_amounts_from_the_items(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    dialog = BillEditDialog(EDIT_BILL, "en", lambda _c, _i: None)
    taxable_cell = dialog.items_table.item(0, 5)  # the item's taxable value
    assert taxable_cell is not None
    taxable_cell.setText("2000")

    dialog._recalculate_from_items()  # supplier in 27, place of supply 33: inter-state, so IGST

    assert {k: dialog.inputs[k].text() for k in ("taxable_value", "cgst", "sgst", "igst", "grand_total")} == {
        "taxable_value": "2000.00", "cgst": "0.00", "sgst": "0.00", "igst": "360.00", "grand_total": "2360.00"}

    dialog.inputs["pos_state_code"].setText("27")  # now within the supplier's state: CGST + SGST
    dialog._recalculate_from_items()
    assert (dialog.inputs["cgst"].text(), dialog.inputs["sgst"].text(), dialog.inputs["igst"].text()) == (
        "180.00", "180.00", "0.00")
    assert app is not None


def _cell(table: QTableWidget, row: int, column: int) -> str:
    item = table.item(row, column)
    assert item is not None
    return item.text()


def test_compliance_menu_needs_no_api_keys_and_follows_the_language(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    window = MainWindow()

    assert window.compliance_menu.title() == "Compliance"
    assert window.hygiene_action.isEnabled()  # it only reads local files
    window.language_combo.setCurrentIndex(window.language_combo.findData("ta"))
    assert window.compliance_menu.title() == "இணக்கம்"
    window._set_busy(True)
    assert not window.hygiene_action.isEnabled()
    window.close()
    assert app is not None


def test_the_error_check_refuses_a_period_that_is_not_mm_yyyy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    warnings: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, message: warnings.append(message))
    window = MainWindow()
    window.period_input.setText("2026-11")

    window._check_gst_errors()

    assert warnings == ["Enter the period as MM-YYYY, for example 11-2026."]
    assert not window._busy
    window.close()
    assert app is not None


def test_the_error_check_dialog_shows_each_client_and_points_to_the_details(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    clients = [
        ClientHygiene("C1", "Demo Ltd", 4, 2, 0, 0, hygiene.READY),
        ClientHygiene("C2", "Other Ltd", 1, 0, 3, 2, hygiene.NEEDS_REVIEW),
    ]

    problems = HygieneDialog(HygieneReport("11-2026", clients, tmp_path / "errors.csv"), "en")

    assert [_cell(problems.table, 1, column) for column in range(6)] == [
        "C2 - Other Ltd", "1", "0", "3", "2", "Needs review"]
    assert "3 of 10 approved bill(s) have GST errors" in problems.summary.text()
    assert "2 bill(s) are not checked" in problems.summary.text()
    assert problems.errors_button.isEnabled()

    clear = HygieneDialog(HygieneReport("11-2026", clients[:1], None), "en")
    assert clear.summary.text() == "All clear: none of the 6 approved bill(s) has a GST error."
    assert not clear.errors_button.isEnabled()
    nothing = HygieneDialog(HygieneReport("11-2026", [], None), "ta")
    assert "ஒப்புதல் பெற்ற பில்கள் இல்லை" in nothing.summary.text()
    assert app is not None


def test_the_upload_dialog_confirms_who_gets_an_email_before_anything_is_sent(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    pending = workspace.reports / "11-2026" / "01_Intake" / "pending_reminders_11-2026.csv"
    pending.parent.mkdir(parents=True)
    pending.write_text(
        "client_code,legal_name,gstin,client_email,reminder_text\n"
        "C001,One Ltd,G1,c1@example.com,Please send\nC002,Two Ltd,G2,,Please send\n",
        encoding="utf-8",
    )
    clients = [
        ClientUpload("C001", "One Ltd", "G1", "Monthly", 0, 0, 0, intake_status.PENDING_UPLOAD, "c1@example.com"),
        ClientUpload("C002", "Two Ltd", "G2", "Monthly", 0, 0, 0, intake_status.PENDING_UPLOAD, ""),
        ClientUpload("C004", "Four Ltd", "G4", "Monthly", 2, 5, 0, intake_status.READY, "c4@example.com"),
    ]
    report = UploadStatusReport("11-2026", clients, pending)
    asked: list[str] = []
    answer = [QMessageBox.StandardButton.No]

    def exec_box(box: QMessageBox) -> QMessageBox.StandardButton:
        asked.append(box.text() + "|" + box.detailedText())
        return answer[0]

    monkeypatch.setattr(QMessageBox, "exec", exec_box)
    dialog = UploadStatusDialog(report, "en", can_email=True)

    assert dialog.summary.text() == "2 of 3 client(s) have not uploaded anything for this period."
    assert [_cell(dialog.table, 0, column) for column in range(5)] == [
        "C001 - One Ltd", "0", "0", "0", "Nothing uploaded"]
    assert dialog.send_button.isEnabled()

    dialog._send()  # the operator says No
    assert not dialog.send_requested
    assert "Email a reminder to 1 client(s)" in asked[0]
    assert "1 with no valid email address" in asked[0]
    assert "C001 - One Ltd <c1@example.com>" in asked[0]

    answer[0] = QMessageBox.StandardButton.Yes
    confirmed = UploadStatusDialog(report, "en", can_email=True)
    confirmed._send()
    assert confirmed.send_requested
    assert app is not None


def test_the_upload_dialog_sends_nothing_without_gmail_settings_or_anyone_to_email(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    told: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, message: told.append(message))
    monkeypatch.setattr(QMessageBox, "information", lambda _p, _t, message: told.append(message))
    pending = workspace.reports / "11-2026" / "01_Intake" / "pending_reminders_11-2026.csv"
    pending.parent.mkdir(parents=True)
    pending.write_text("client_code,legal_name,gstin,client_email,reminder_text\nC002,Two Ltd,G2,,x\n", encoding="utf-8")
    waiting = ClientUpload("C002", "Two Ltd", "G2", "Monthly", 0, 0, 0, intake_status.PENDING_UPLOAD, "")
    report = UploadStatusReport("11-2026", [waiting], pending)

    UploadStatusDialog(report, "en", can_email=False)._send()
    nobody = UploadStatusDialog(report, "en", can_email=True)
    nobody._send()

    assert "Gmail sender address and App Password in Settings" in told[0]
    assert told[1].startswith("No reminder can be sent.")
    assert not nobody.send_requested
    all_in = UploadStatusDialog(UploadStatusReport("11-2026", [], None), "en", can_email=True)
    assert all_in.summary.text() == "No clients found. Add clients under Master Data first."
    assert not all_in.send_button.isEnabled()
    assert app is not None


def test_the_gmail_result_offers_to_process_what_was_saved(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    fetched = FetchResult(3, ["C001", "C002"], 0, [UnmatchedEmail("a@example.com", "Bills", 2)])

    dialog = GmailFetchResultDialog(fetched, "en", can_process=True)

    assert "Saved 3 file(s) for 2 client(s): C001, C002." in dialog.summary.text()
    assert "a@example.com - Bills (2)" in dialog.unmatched.toPlainText()
    assert not dialog.process_button.isHidden()
    dialog._process()
    assert dialog.process_requested

    assert not GmailFetchResultDialog(fetched, "en", can_process=False).process_button.isEnabled()
    nothing = GmailFetchResultDialog(FetchResult(0, [], 0), "en", can_process=True)
    assert nothing.summary.text() == "No new bills were found."
    assert nothing.process_button.isHidden()
    assert app is not None


def test_fetching_from_gmail_asks_for_the_gmail_settings_first(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    monkeypatch.delenv("GMAIL_SENDER", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    warnings: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, message: warnings.append(message))
    window = MainWindow()

    assert window.fetch_gmail_action.isEnabled()
    assert window.upload_status_action.isEnabled()
    window._fetch_from_gmail()

    assert "Gmail sender address and App Password in Settings" in warnings[0]
    assert not window._busy
    window._set_busy(True)
    assert not window.fetch_gmail_action.isEnabled()
    assert not window.upload_status_action.isEnabled()
    window.close()
    assert app is not None


GSTIN_DEMO = DEMO_CLIENT["gstin"]


def _day(offset: int) -> str:
    return (date.today() + timedelta(days=offset)).isoformat()


def _tracker_dialog(workspace: Workspace, period: str = "04-2020", *, can_email: bool = False) -> FilingTrackerDialog:
    """A filing tracker for DEMO_CLIENT. Period 04-2020 is long past, so its returns are overdue whatever today is."""
    workspace.bind(filing_tracker_and_audit)
    workspace.write_master()
    return FilingTrackerDialog(
        filing_tracker_and_audit.load_tracker(period), "en", can_email, lambda: filing_tracker_and_audit.load_tracker(period)
    )


def _answer_arn(monkeypatch: pytest.MonkeyPatch, arn: str, filed: str) -> None:
    monkeypatch.setattr(ArnDialog, "exec", lambda _self: QDialog.DialogCode.Accepted)
    monkeypatch.setattr(ArnDialog, "values", lambda _self: (arn, filed))


def _answer_notice(monkeypatch: pytest.MonkeyPatch, notice: NewNotice) -> None:
    monkeypatch.setattr(NoticeDialog, "exec", lambda _self: QDialog.DialogCode.Accepted)
    monkeypatch.setattr(NoticeDialog, "notice", lambda _self: notice)


def _demo_notice(ref: str = "ZD-1", *, issued: int = -10, due: str = "", demand: float = 1500.0) -> NewNotice:
    return NewNotice(GSTIN_DEMO, "ASMT-10", ref, _day(issued), due, demand, "", "")


def test_the_filing_tracker_lists_each_return_and_records_its_arn(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    dialog = _tracker_dialog(workspace)

    assert dialog.windowTitle() == "Filing Tracker & Notices - 04-2020 (FY 2020-21)"
    assert dialog.summary.text() == (
        "2 return(s) still to file for this period, 2 of them overdue. 0 open notice(s), 0 needing attention now.")
    assert [_cell(dialog.returns_table, row, 1) for row in range(2)] == ["GSTR-1", "GSTR-3B"]
    assert [_cell(dialog.returns_table, 0, column) for column in (0, 2, 3, 4)] == [
        "C999 - Demo Engineering Pvt Ltd", "2020-05-11", "Overdue", ""]

    dialog.returns_table.selectRow(0)
    _answer_arn(monkeypatch, "AA0420000001", "2020-05-08")
    dialog._record_filing()

    assert [_cell(dialog.returns_table, 0, column) for column in (3, 4, 5, 6)] == [
        "Filed on time", "AA0420000001", "2020-05-08", "0.00"]
    assert dialog.summary.text().startswith("1 return(s) still to file for this period, 1 of them overdue.")
    assert dialog.returns_table.currentRow() == 0  # the selection survives the refresh
    assert app is not None


def test_the_filing_tracker_explains_the_late_fee_and_applies_the_clients_cap(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    dialog = _tracker_dialog(workspace)  # the demo client is "Up to 1.5 crore"; both returns are years late

    assert [_cell(dialog.returns_table, row, 6) for row in range(2)] == ["2,000.00", "2,000.00"]
    header = dialog.returns_table.horizontalHeaderItem(6)
    assert header is not None and "confirm with your CA" in header.toolTip()
    gstr1, gstr3b = dialog.returns_table.item(0, 6), dialog.returns_table.item(1, 6)
    assert gstr1 is not None and gstr3b is not None
    assert "Interest is worked out only for GSTR-3B" in gstr1.toolTip() and gstr3b.toolTip() == ""
    assert app is not None


def test_the_filing_tracker_asks_for_a_selection_and_reports_a_refusal(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    told: list[str] = []
    monkeypatch.setattr(QMessageBox, "information", lambda _p, _t, message: told.append(message))
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, message: told.append(message))
    dialog = _tracker_dialog(workspace)

    dialog._record_filing()
    dialog._record_reply()

    assert told == ["Select a return in the list first.", "Select a notice in the list first."]
    dialog.returns_table.selectRow(1)
    filing_register = workspace.reports / "annual" / "2020-21" / "filing_register_2020-21.csv"
    filing_register.unlink()  # the register disappears behind the dialog's back
    _answer_arn(monkeypatch, "AA0420000002", "2020-05-18")
    dialog._record_filing()
    assert told[-1].startswith("Open the filing tracker for 04-2020 first")  # a refusal is shown, not raised
    assert app is not None


def test_a_notice_is_added_replied_to_and_replaced_only_when_confirmed(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    dialog = _tracker_dialog(workspace)

    _answer_notice(monkeypatch, _demo_notice())
    dialog._add_notice()

    assert dialog.tabs.currentIndex() == 1
    assert [_cell(dialog.notices_table, 0, column) for column in (1, 2, 4, 5)] == [
        "ASMT-10", "ZD-1", "Open: 20 day(s) left", "1,500.00"]
    assert dialog.summary.text().endswith("1 open notice(s), 0 needing attention now.")
    assert dialog.record_reply_button.isEnabled()

    answers = [QMessageBox.StandardButton.No]
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: answers[0])
    _answer_notice(monkeypatch, _demo_notice("zd-1", demand=9.0))
    dialog._add_notice()  # same reference, operator says no
    assert _cell(dialog.notices_table, 0, 5) == "1,500.00"
    answers[0] = QMessageBox.StandardButton.Yes
    dialog._add_notice()
    assert dialog.notices_table.rowCount() == 1
    assert _cell(dialog.notices_table, 0, 5) == "9.00"

    dialog.notices_table.selectRow(0)
    _answer_arn(monkeypatch, "AA2020000009", _day(0))
    dialog._record_reply()

    assert [_cell(dialog.notices_table, 0, column) for column in (4, 6)] == ["Replied", "AA2020000009"]
    assert dialog.summary.text().endswith("0 open notice(s), 0 needing attention now.")
    assert not dialog.record_reply_button.isEnabled()
    assert not dialog.alerts_button.isEnabled()
    assert app is not None


def test_an_overdue_or_urgent_notice_says_so(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    dialog = _tracker_dialog(workspace)
    for ref, due in (("LATE", -3), ("SOON", 5), ("FAR", 40)):
        _answer_notice(monkeypatch, _demo_notice(ref, due=_day(due)))
        dialog._add_notice()

    shown = {_cell(dialog.notices_table, row, 2): _cell(dialog.notices_table, row, 4) for row in range(3)}

    assert shown == {"LATE": "Overdue by 3 day(s)", "SOON": "Urgent: 5 day(s) left", "FAR": "Open: 40 day(s) left"}
    assert dialog.summary.text().endswith("3 open notice(s), 2 needing attention now.")
    assert app is not None


def test_the_notice_form_checks_what_it_is_given(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    warned: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, message: warned.append(message))
    form = NoticeDialog([ClientChoice("C999", "Demo", GSTIN_DEMO)], "en")

    form.accept()  # no reference yet
    form.reference_input.setText(" ZD-7 ")
    form.demand_input.setText("abc")
    form.accept()
    form.demand_input.setText("1,500.50")
    form.accept()

    assert warned == ["Enter the notice's reference ID.", "The demand amount must be a number."]
    assert form.result() == 1
    standard = form.notice()
    assert (standard.gstin, standard.form_type, standard.ref_id, standard.demand, standard.due_date) == (
        GSTIN_DEMO, "ASMT-10", "ZD-7", 1500.5, "")
    form.standard_due.setChecked(False)
    assert form.notice().due_date == _day(30)
    assert app is not None


def test_an_arn_form_refuses_a_blank_or_malformed_arn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    warned: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, message: warned.append(message))
    form = ArnDialog("Record Filing", "heading", "Filed on", "en")

    for bad in ("", "AA 12", "AA-12"):
        form.arn_input.setText(bad)
        form.accept()
    assert len(warned) == 3
    assert form.result() == 0
    form.arn_input.setText(" aa1234 ")
    form.accept()

    assert form.result() == 1
    assert form.values() == ("AA1234", _day(0))
    assert app is not None


class _Outbox:
    def __init__(self) -> None:
        self.sent: list[EmailMessage] = []

    def send_message(self, msg: EmailMessage) -> None:
        self.sent.append(msg)

    def quit(self) -> None:
        pass


def test_partner_alerts_are_previewed_confirmed_and_not_repeated(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    told: list[str] = []
    monkeypatch.setattr(QMessageBox, "information", lambda _p, _t, message: told.append(message))
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, message: told.append(message))
    asked: list[str] = []

    def answer_yes(box: QMessageBox) -> QMessageBox.StandardButton:
        asked.append(box.text() + "|" + box.detailedText())
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "exec", answer_yes)
    outbox = _Outbox()
    monkeypatch.setattr(filing_tracker_and_audit, "open_smtp", lambda _sender, _password: outbox)
    for name in ("GMAIL_SENDER", "GMAIL_APP_PASSWORD", "PARTNER_ALERT_EMAILS"):
        monkeypatch.delenv(name, raising=False)
    dialog = _tracker_dialog(workspace, can_email=False)
    _answer_notice(monkeypatch, _demo_notice("SOON", due=_day(1)))
    dialog._add_notice()

    dialog._email_alerts()  # no Gmail settings
    assert "Gmail sender address and App Password in Settings" in told[-1]

    dialog.can_email = True
    dialog._email_alerts()  # Gmail is set, but nobody to tell
    assert told[-1].startswith("No one to email")

    monkeypatch.setenv("GMAIL_SENDER", "firm@example.com")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "pw")
    monkeypatch.setenv("PARTNER_ALERT_EMAILS", "partner@example.com")
    dialog._email_alerts()

    assert asked == ["Email 1 urgent notice(s) to partner@example.com?|[CRITICAL_48H] C999 - ASMT-10 SOON (" + _day(1) + ")"]
    (message,) = outbox.sent
    assert message["To"] == "partner@example.com"
    assert told[-1] == "The partners were emailed about 1 notice(s)."
    dialog._email_alerts()
    assert told[-1].startswith("No new alerts")
    assert len(outbox.sent) == 1
    assert app is not None


def test_the_filing_tracker_menu_item_works_without_api_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    window = MainWindow()

    assert window.filing_tracker_action.isEnabled()
    window.language_combo.setCurrentIndex(window.language_combo.findData("ta"))
    assert window.filing_tracker_action.text() == "தாக்கல் கண்காணிப்பு & அறிவிப்புகள்..."
    window._set_busy(True)
    assert not window.filing_tracker_action.isEnabled()
    window.close()
    assert app is not None


@pytest.fixture
def held(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> Workspace:
    """Three clients, with room for held bills: DEMO_CLIENT (C999), a third (C300) and SECOND_CLIENT (C200)."""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    workspace.bind(bill_review)
    workspace.bind(intake)
    third = {**DEMO_CLIENT, "client_code": "C300", "legal_name": "Third Ltd", "gstin": "07AAACR5055K1Z4"}
    workspace.write_master(DEMO_CLIENT, third, SECOND_CLIENT)
    workspace.period_dir(SECOND_CLIENT)
    return workspace


def test_the_tally_export_is_held_while_bills_wait_in_exceptions(held: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    app = QApplication.instance() or QApplication([])
    write_held(held, DEMO_CLIENT, held_row("INV-1"), held_row("INV-2"))
    exceptions_util.record_intake_failure(held.period_dir(DEMO_CLIENT) / "03_Exceptions", "scan.pdf", "429 rate limit")
    questions: list[str] = []
    answer = [QMessageBox.StandardButton.No]

    def ask(_parent: object, _title: str, message: str) -> QMessageBox.StandardButton:
        questions.append(message)
        return answer[0]

    def must_not_export(*_args: object, **_kwargs: object) -> list[Path]:
        raise AssertionError("exported while bills were held")

    monkeypatch.setattr(QMessageBox, "question", ask)
    monkeypatch.setattr(tally_export, "export_tally_xml", must_not_export)
    opened: list[bool] = []
    window = MainWindow()
    monkeypatch.setattr(window, "_open_exceptions", lambda: opened.append(True))
    monkeypatch.setattr(window, "_run_worker", lambda *_args: (_ for _ in ()).throw(AssertionError("started the export")))

    window._export_tally()  # the operator declines to open Exceptions

    assert "3 held bill(s) or unreadable file(s) for 11-2026 are still in Exceptions" in questions[0]
    assert opened == []
    assert not window._busy
    answer[0] = QMessageBox.StandardButton.Yes
    window._export_tally()
    assert opened == [True]
    window.close()
    assert app is not None


def test_the_tally_export_runs_when_nothing_waits_in_exceptions(held: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    app = QApplication.instance() or QApplication([])
    started: list[str] = []
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: (_ for _ in ()).throw(AssertionError("asked")))
    window = MainWindow()
    monkeypatch.setattr(window, "_run_worker", lambda message, *_args: started.append(message))

    window._export_tally()

    assert started == ["Exporting approved bills..."]
    window.close()
    assert app is not None


def test_exceptions_dialog_lists_held_bills_and_failed_files(held: Workspace) -> None:
    app = QApplication.instance() or QApplication([])
    write_held(held, DEMO_CLIENT, held_row("INV-1"), held_row("INV-2", exception_reason="INVALID_DATE"))
    folder = held.period_dir(DEMO_CLIENT) / "03_Exceptions"
    (folder / "FAILED_scan.pdf").write_bytes(b"x")
    exceptions_util.record_intake_failure(folder, "scan.pdf", "429 rate limit")

    dialog = ExceptionsDialog("11-2026", "en", "Op", can_retry=True)

    assert dialog.bills_table.rowCount() == 2
    assert "2 held bill(s) and 1 failed file(s)" in dialog.summary.text()
    reason = dialog.bills_table.item(0, 5)
    assert reason is not None
    assert (reason.text(), reason.toolTip()) == ("The invoice number is missing", "MISSING_INVOICE_NO")
    assert [_cell(dialog.files_table, 0, c) for c in (0, 1, 3)] == ["C999", "scan.pdf", "429 rate limit"]
    assert dialog.retry_button.isEnabled()
    assert not ExceptionsDialog("11-2026", "en", "Op", can_retry=False).retry_button.isEnabled()
    assert app is not None


def test_moving_a_bill_asks_for_confirmation_and_preselects_the_client_on_the_bill(
    held: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = QApplication.instance() or QApplication([])
    write_held(held, DEMO_CLIENT, held_row("W-1", buyer_gstin=SECOND_CLIENT["gstin"], exception_reason="WRONG_CLIENT(x)"))
    offered: list[tuple[list[str], int]] = []
    asked: list[str] = []
    told: list[str] = []

    def get_item(_p: object, _t: str, _l: str, items: list[str], current: int = 0, _e: bool = True) -> tuple[str, bool]:
        offered.append((items, current))
        return items[current], True

    def question(_p: object, _t: str, message: str) -> QMessageBox.StandardButton:
        asked.append(message)
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QInputDialog, "getItem", get_item)
    monkeypatch.setattr(QMessageBox, "question", question)
    monkeypatch.setattr(QMessageBox, "information", lambda _p, _t, message: told.append(message))
    dialog = ExceptionsDialog("11-2026", "en", "Op", can_retry=True)
    dialog.bills_table.selectRow(0)

    dialog._move()

    (items, current), = offered
    assert items[current].startswith("C200")  # the client whose GSTIN is on the bill, not just the first one
    assert "Move invoice W-1 from C999 to C200" in asked[0]
    assert "buyer GSTIN on the bill is C200's" in asked[0]
    assert told == ["Moved to C200. It is now in their review queue."]
    assert dialog.changed
    assert dialog.bills_table.rowCount() == 0
    moved = pd.read_csv(held.period_dir(SECOND_CLIENT) / "02_Processed" / "canonical_ready.csv", dtype=str)
    assert moved["invoice_no"].tolist() == ["W-1"]
    assert app is not None


def test_declining_the_move_confirmation_changes_nothing(held: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    app = QApplication.instance() or QApplication([])
    write_held(held, DEMO_CLIENT, held_row("W-1", buyer_gstin=SECOND_CLIENT["gstin"], exception_reason="WRONG_CLIENT(x)"))
    monkeypatch.setattr(QInputDialog, "getItem", lambda _p, _t, _l, items, current=0, _e=True: (items[current], True))
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.No)
    dialog = ExceptionsDialog("11-2026", "en", "Op", can_retry=True)
    dialog.bills_table.selectRow(0)

    dialog._move()

    assert not dialog.changed
    assert dialog.bills_table.rowCount() == 1
    assert app is not None


def test_discarding_needs_a_reason_and_cancelling_keeps_the_bill(held: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    app = QApplication.instance() or QApplication([])
    write_held(held, DEMO_CLIENT, held_row("D-1"))
    dialog = ExceptionsDialog("11-2026", "en", "Op", can_retry=True)
    dialog.bills_table.selectRow(0)

    monkeypatch.setattr(QInputDialog, "getText", lambda *_: ("", False))  # cancelled
    dialog._discard_bill()
    assert dialog.bills_table.rowCount() == 1

    shown: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, message: shown.append(message))
    monkeypatch.setattr(QInputDialog, "getText", lambda *_: ("  ", True))  # no reason typed
    dialog._discard_bill()
    assert shown == ["Enter a reason for discarding the bill."]
    assert dialog.bills_table.rowCount() == 1

    monkeypatch.setattr(QInputDialog, "getText", lambda *_: ("Delivery note, not an invoice", True))
    dialog._discard_bill()
    assert dialog.bills_table.rowCount() == 0
    log = pd.read_csv(held.period_dir(DEMO_CLIENT) / "03_Exceptions" / "exception_actions.csv", dtype=str)
    assert log["note"].tolist() == ["Delivery note, not an invoice"]
    assert app is not None


def test_fix_and_release_opens_the_edit_form_for_a_held_bill(held: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    app = QApplication.instance() or QApplication([])
    write_held(held, DEMO_CLIENT, held_row(""))
    seen: list[tuple[str, bool]] = []
    told: list[str] = []

    class FakeEdit:
        def __init__(
            self, _bill: Bill, _language: str, save: Callable[..., None], _parent: object, *, notes: str, held: bool
        ) -> None:
            seen.append((notes, held))
            self.save = save

        def exec(self) -> QDialog.DialogCode:
            self.save({"invoice_no": "INV-5"}, [])  # what the form does when the operator presses Save
            return QDialog.DialogCode.Accepted

    monkeypatch.setattr(exceptions_dialog, "BillEditDialog", FakeEdit)
    monkeypatch.setattr(QMessageBox, "information", lambda _p, _t, message: told.append(message))
    dialog = ExceptionsDialog("11-2026", "en", "Op", can_retry=True)
    dialog.bills_table.selectRow(0)

    dialog._release()

    assert seen == [("The invoice number is missing", True)]  # the form explains why it was held
    assert told == ["The bill was released to the review queue."]
    assert dialog.changed
    assert dialog.bills_table.rowCount() == 0
    released = pd.read_csv(held.period_dir(DEMO_CLIENT) / "02_Processed" / "canonical_ready.csv", dtype=str)
    assert released["invoice_no"].tolist() == ["INV-5"]
    assert app is not None


def test_retry_hands_the_work_back_to_the_main_window(held: Workspace) -> None:
    app = QApplication.instance() or QApplication([])
    dialog = ExceptionsDialog("11-2026", "en", "Op", can_retry=True)

    dialog._retry()

    assert dialog.retry_requested
    assert dialog.result() == 1
    assert app is not None


def test_edit_form_for_a_held_bill_asks_for_the_direction(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    bill = replace(EDIT_BILL, supply_direction="UNKNOWN")

    held_form = BillEditDialog(bill, "en", lambda _c, _i: None, notes="Could not tell whether this is a sale", held=True)
    review_form = BillEditDialog(bill, "en", lambda _c, _i: None)

    assert held_form.direction_combo.currentText() == ""  # not guessed
    assert "supply_direction" not in held_form.values()  # so the save would still report it
    held_form.direction_combo.setCurrentText("PURCHASE")
    assert held_form.values()["supply_direction"] == "PURCHASE"
    assert not hasattr(review_form, "direction_combo")
    assert "supply_direction" not in review_form.values()
    assert app is not None


def test_main_window_button_counts_what_waits_for_the_period(held: Workspace) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    assert window.exceptions_button.text() == "Exceptions (0)"
    assert window.exceptions_button.styleSheet() == ""

    write_held(held, DEMO_CLIENT, held_row("A-1"))
    window._update_exceptions_button()

    assert window.exceptions_button.text() == "Exceptions (1)"
    assert window.exceptions_button.styleSheet() != ""
    assert window.exceptions_button.isEnabled()  # held bills need no API keys
    window.period_input.setText("12-2026")
    window._update_exceptions_button()
    assert window.exceptions_button.text() == "Exceptions (0)"
    window.close()
    assert app is not None


def test_closing_the_exceptions_screen_refreshes_the_queue_and_can_start_a_retry(
    held: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    retried: list[bool] = []
    monkeypatch.setattr(window, "_retry_bills", lambda: retried.append(True))

    class FakeScreen:
        changed = True
        retry_requested = True

        def __init__(self, *_: object, **__: object) -> None:
            pass

        def exec(self) -> int:
            write_held(held, DEMO_CLIENT, held_row("B-1"))  # what the operator did meanwhile
            return 0

    monkeypatch.setattr(main_window, "ExceptionsDialog", FakeScreen)

    window._open_exceptions()

    assert retried == [True]
    assert window.exceptions_button.text() == "Exceptions (1)"
    window.close()
    assert app is not None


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
    name_field = form.inputs["legal_name"]
    assert isinstance(name_field, QLineEdit)  # the filing frequency is the only drop-down
    name_field.setText("Other Traders Renamed")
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


def test_the_turnover_band_is_chosen_from_a_list_and_saved(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    workspace.write_master({**DEMO_CLIENT, "turnover_band": ""})
    record = master_data.list_records(master_data.CLIENTS)[0]

    form = RecordDialog(master_data.CLIENTS, "en", record)
    band = form.inputs["turnover_band"]

    assert isinstance(band, QComboBox)
    assert [band.itemText(i) for i in range(band.count())] == ["", "Up to 1.5 crore", "1.5 to 5 crore", "Above 5 crore"]
    assert band.currentText() == ""  # not set yet
    band.setCurrentText("Above 5 crore")
    form.accept()
    assert master_data.list_records(master_data.CLIENTS)[0]["turnover_band"] == "Above 5 crore"
    assert RecordDialog(master_data.CLIENTS, "ta").windowTitle() and app is not None


# ---------- practice overview ----------
def _client_row(
    code: str, name: str, priority: str, action: str, folder: Path, count: int = 0, *, held: int = 0,
    upload: str = intake_status.READY, gstr1: str = "PENDING", gstr3b: str = "", notices: int = 0,
) -> ClientOverview:
    return ClientOverview(
        code, name, f"GSTIN-{code}", "Monthly", upload, ReviewCounts(2, 5, 0), held, gstr1, gstr3b, notices, priority,
        action, count, folder,
    )


def _overview(folder: Path) -> PracticeOverview:
    return PracticeOverview("11-2026", "2026-27", [
        _client_row("C200", "Second Ltd", practice_overview.URGENT, practice_overview.REPLY_NOTICE, folder, 2,
                    gstr1="OVERDUE", notices=2),
        _client_row("C999", "Demo Ltd", practice_overview.ATTENTION, practice_overview.FIX_EXCEPTIONS, folder, 3, held=3,
                    upload=intake_status.NEEDS_REVIEW, gstr1="FILED_ON_TIME", gstr3b="PENDING"),
        _client_row("C300", "Third Ltd", practice_overview.DONE, practice_overview.NOTHING, folder,
                    gstr1="FILED_ON_TIME", gstr3b="FILED_LATE"),
    ])


def test_the_overview_shows_priority_next_step_and_counts_for_each_client(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    overview = _overview(tmp_path)

    dialog = PracticeOverviewDialog(overview, "en", lambda: overview)

    assert headers("en") == ["Priority", "Client", "Bills", "To review", "Approved", "Held", "GSTR-1", "GSTR-3B",
                             "Open notices", "Next step"]
    assert [_cell(dialog.table, 0, c) for c in range(10)] == [
        "▲ Urgent", "C200 - Second Ltd", "Ready", "2", "5", "0", "Overdue", "-", "2", "Reply to 2 notice(s) due now"]
    assert [_cell(dialog.table, 1, c) for c in (0, 2, 5, 6, 7, 9)] == [
        "● Attention", "Needs review", "3", "Filed on time", "Pending", "Fix 3 held bill(s)"]
    assert [_cell(dialog.table, 2, c) for c in (0, 7, 9)] == ["✔ Done", "Filed late", "Nothing to do"]
    assert dialog.summary.text() == "1 urgent, 1 need attention, 0 on track, 1 done. GSTR-1 filed: 2. GSTR-3B filed: 1."
    assert app is not None


def test_only_the_priority_cell_is_shaded_and_the_word_carries_the_meaning(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    overview = _overview(tmp_path)

    dialog = PracticeOverviewDialog(overview, "en", lambda: overview)

    def shade(row: int, column: int) -> object:
        item = dialog.table.item(row, column)
        assert item is not None
        brush = item.background()
        return brush.color().name() if brush.style() != Qt.BrushStyle.NoBrush else None

    assert shade(0, 0) == QColor(OVERDUE_COLOR).name()
    assert shade(1, 0) == QColor(ATTENTION).name()
    assert shade(2, 0) is None  # a finished client is not shaded
    assert [shade(0, column) for column in range(1, 10)] == [None] * 9  # the rest of the row stays plain
    assert app is not None


def test_the_overview_follows_the_language_and_copes_with_no_clients(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    overview = _overview(tmp_path)

    tamil = PracticeOverviewDialog(overview, "ta", lambda: overview)
    empty = PracticeOverviewDialog(PracticeOverview("11-2026", "2026-27", []), "en", lambda: overview)

    assert _cell(tamil.table, 0, 0) == "▲ அவசரம்"
    assert "அவசரம்" in tamil.summary.text()
    assert empty.table.rowCount() == 0
    assert empty.summary.text() == "No clients found. Add clients under Master Data first."
    assert not any(b.isEnabled() for b in (empty.export_button, empty.folder_button, empty.held_button))
    assert app is not None


def test_a_client_with_held_bills_can_be_opened_from_the_overview(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = QApplication.instance() or QApplication([])
    told: list[str] = []
    monkeypatch.setattr(QMessageBox, "information", lambda _p, _t, message: told.append(message))
    overview = _overview(tmp_path)
    dialog = PracticeOverviewDialog(overview, "en", lambda: overview)

    dialog._open_held()  # nobody selected yet
    dialog.table.selectRow(0)  # C200 has no held bills
    dialog._open_held()

    assert told == ["Select a client in the list first.", "This client has no held bills."]
    assert dialog.exceptions_for == ""
    dialog.table.selectRow(1)
    dialog.table.doubleClicked.emit(dialog.table.model().index(1, 0))
    assert dialog.exceptions_for == "C999"
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert app is not None


def test_the_clients_folder_is_opened_or_reported_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = QApplication.instance() or QApplication([])
    opened: list[Path] = []
    warned: list[str] = []
    answer = [True]

    def open_it(path: Path) -> bool:
        opened.append(path)
        return answer[0]

    monkeypatch.setattr("gst_auto.ui.practice_overview_dialog.open_path", open_it)
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, message: warned.append(message))
    overview = _overview(tmp_path)
    dialog = PracticeOverviewDialog(overview, "en", lambda: overview)
    dialog.table.selectRow(1)

    dialog._open_folder()
    answer[0] = False
    dialog._open_folder()

    assert opened == [tmp_path, tmp_path]
    assert warned == [str(tmp_path)]
    assert app is not None


def test_the_overview_is_saved_as_an_excel_sheet_with_the_words_on_screen(
    workspace: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = QApplication.instance() or QApplication([])
    told: list[str] = []
    warned: list[str] = []
    monkeypatch.setattr(QMessageBox, "information", lambda _p, _t, message: told.append(message))
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, message: warned.append(message))
    overview = _overview(tmp_path)
    dialog = PracticeOverviewDialog(overview, "en", lambda: overview)

    dialog._export()

    path = practice_overview.workbook_path("11-2026")
    assert told == [f"Saved {path}"]
    sheet = load_workbook(path).active
    assert sheet is not None
    rows = [list(row) for row in sheet.iter_rows(values_only=True)]
    assert rows[0] == headers("en")
    assert rows[1][:2] == ["▲ Urgent", "C200 - Second Ltd"]
    assert [row[9] for row in rows[1:]] == ["Reply to 2 notice(s) due now", "Fix 3 held bill(s)", "Nothing to do"]

    def locked(*_args: object) -> Path:
        raise PermissionError("Close the sheet in Excel first.")

    monkeypatch.setattr(practice_overview, "write_workbook", locked)
    dialog._export()
    assert warned == ["Close the sheet in Excel first."]
    assert app is not None


def test_refresh_shows_the_new_state_and_keeps_the_old_one_when_it_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = QApplication.instance() or QApplication([])
    warned: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, message: warned.append(message))
    overview = _overview(tmp_path)
    fresh = PracticeOverview("11-2026", "2026-27", overview.clients[2:])
    dialog = PracticeOverviewDialog(overview, "en", lambda: fresh)

    dialog._refresh()

    assert dialog.table.rowCount() == 1
    assert "0 urgent" in dialog.summary.text()

    def failing() -> PracticeOverview:
        raise ValueError("Missing client_master.csv")

    dialog._reload_overview = failing
    dialog._refresh()
    assert warned == ["Missing client_master.csv"]
    assert dialog.table.rowCount() == 1
    assert app is not None


def test_the_exceptions_screen_can_open_on_one_clients_bills_or_files(held: Workspace) -> None:
    app = QApplication.instance() or QApplication([])
    third = {**DEMO_CLIENT, "client_code": "C300", "gstin": "07AAACR5055K1Z4"}
    write_held(held, DEMO_CLIENT, held_row("D-1"))
    second_bill = {"client_gstin": SECOND_CLIENT["gstin"]}
    write_held(held, SECOND_CLIENT, held_row("S-1", **second_bill), held_row("S-2", **second_bill))
    folder = held.period_dir(third) / "03_Exceptions"
    folder.mkdir()
    exceptions_util.record_intake_failure(folder, "scan.pdf", "429 rate limit")

    on_bills = ExceptionsDialog("11-2026", "en", "Op", can_retry=False, client_code="C200")
    on_files = ExceptionsDialog("11-2026", "en", "Op", can_retry=False, client_code="C300")

    assert on_bills.tabs.currentIndex() == 0
    assert on_bills.bills[on_bills.bills_table.currentRow()].client_code == "C200"
    assert on_files.tabs.currentIndex() == 1
    assert on_files.files[on_files.files_table.currentRow()]["client_code"] == "C300"
    assert app is not None


def test_the_practice_overview_menu_item_works_without_api_keys_and_opens_a_clients_held_bills(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    window = MainWindow()

    assert window.overview_action.isEnabled()
    assert window.overview_action.text() == "Practice Overview..."
    window.language_combo.setCurrentIndex(window.language_combo.findData("ta"))
    assert window.overview_action.text() == "அலுவலக மேலோட்டம்..."
    window._set_busy(True)
    assert not window.overview_action.isEnabled()
    window._set_busy(False)

    overview = _overview(tmp_path)
    started: list[str] = []
    opened: list[str] = []

    class FakeDialog:
        exceptions_for = "C999"

        def __init__(self, shown: PracticeOverview, language: str, _reload: object, _parent: object) -> None:
            assert shown is overview
            assert language == "ta"

        def exec(self) -> int:
            return 0

    def run_now(message: str, function: Callable[[], object], callback: Callable[[object], None]) -> None:
        started.append(message)
        callback(function())

    monkeypatch.setattr("gst_auto.ui.main_window.PracticeOverviewDialog", FakeDialog)
    monkeypatch.setattr(window, "_open_exceptions_for", opened.append)
    monkeypatch.setattr(practice_overview, "build_overview", lambda period: overview)
    monkeypatch.setattr(window, "_run_worker", run_now)

    window._show_practice_overview()

    assert started == ["ஒவ்வொரு வாடிக்கையாளரின் நிலையையும் படிக்கிறது..."]
    assert opened == ["C999"]  # the dialog asked for that client's held bills
    window.close()
    assert app is not None


# ---------- prepare GSTR-1 ----------
def _g1_client(
    code: str, name: str, status: str, folder: Path, *, frequency: str = "Monthly", problem: str = "", bills: int = 2,
    taxable: float = 2000.0, igst: float = 360.0, held: int = 0, flagged: int = 0, waiting: int = 1,
    nil_return: bool = False, version: int = 0, frozen_at: str = "", json_file: str = "", review_file: str = "",
    gaps: tuple[SeriesRange, ...] = (),
) -> Gstr1Client:
    return Gstr1Client(
        code, name, f"GSTIN-{code}", frequency, status, problem, bills, taxable, igst, 0.0, 0.0, 0.0, held, flagged, waiting,
        nil_return, version, frozen_at, folder, json_file, review_file, gaps,
    )


def _g1_overview(folder: Path) -> Gstr1Overview:
    stamp = "2026-12-28 10:30:00"
    return Gstr1Overview("11-2026", "2026-27", [
        _g1_client("C1", "Blocked Ltd", gstr1_builder.BLOCKED, folder, held=2, flagged=1, bills=0, taxable=0.0, igst=0.0),
        _g1_client("C2", "Changed Ltd", gstr1_builder.CHANGED, folder, version=1, frozen_at=stamp,
                   json_file="GSTR1_x_v1.json", review_file="GSTR1_Review_x_v1.xlsx"),
        _g1_client("C3", "Empty Ltd", gstr1_builder.NO_SALES, folder, bills=0, taxable=0.0, igst=0.0, nil_return=True),
        _g1_client("C4", "Ready Ltd", gstr1_builder.READY, folder),
        _g1_client("C5", "Quarterly Ltd", gstr1_builder.QUARTERLY, folder, frequency="Quarterly"),
        _g1_client("C6", "Frozen Ltd", gstr1_builder.FROZEN, folder, version=2, frozen_at=stamp, nil_return=True),
    ])


class _G1Backend:
    """Stands in for the slow steps behind the screen and records what it was asked to do."""

    def __init__(self, overview: Gstr1Overview) -> None:
        self.overview = overview
        self.calls: list[tuple[list[str], list[str], list[str]]] = []
        self.refreshed = 0

    def refresh(self) -> Gstr1Overview:
        self.refreshed += 1
        return self.overview

    def prepare(self, freeze: list[str], nil: list[str], gaps: list[str]) -> Gstr1Overview:
        self.calls.append((freeze, nil, gaps))
        frozen = {*freeze, *nil}
        self.overview = replace(self.overview, clients=[
            replace(c, status=gstr1_builder.FROZEN, version=c.version + 1) if c.code in frozen else c
            for c in self.overview.clients
        ])
        return self.overview


def _g1_dialog(folder: Path) -> tuple[Gstr1Dialog, _G1Backend]:
    backend = _G1Backend(_g1_overview(folder))
    return Gstr1Dialog(backend.overview, "en", backend.refresh, backend.prepare), backend


def _confirm_with(monkeypatch: pytest.MonkeyPatch, *, tick: bool, button: QMessageBox.StandardButton) -> list[str]:
    """Answer the freeze confirmation: tick the box (or not) and press a button. Returns what was asked."""
    asked: list[str] = []

    def answer(box: QMessageBox) -> QMessageBox.StandardButton:
        checkbox = box.checkBox()
        assert checkbox is not None
        ok = box.button(QMessageBox.StandardButton.Ok)
        assert not ok.isEnabled()  # OK is not available until the box is ticked
        asked.append(box.text() + "\n" + checkbox.text())
        checkbox.setChecked(tick)
        assert ok.isEnabled() is tick
        return button

    monkeypatch.setattr(QMessageBox, "exec", answer)
    return asked


def test_the_gstr1_screen_shows_each_clients_state_and_what_to_do(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])

    dialog, _ = _g1_dialog(tmp_path)

    assert [_cell(dialog.table, 0, c) for c in range(10)] == [
        "C1 - Blocked Ltd", "Blocked", "-", "0", "0.00", "0.00", "2", "1", "1",
        "Fix 2 held bill(s) in Exceptions; Correct 1 bill(s) with GST errors"]
    assert [_cell(dialog.table, 1, c) for c in (1, 2, 4, 5, 9)] == [
        "Changed since frozen", "v1 (2026-12-28 10:30)", "2,000.00", "360.00", "The approved sales changed: freeze a new version"]
    assert [_cell(dialog.table, 2, c) for c in (1, 9)] == [
        "No approved sales", "Ask the client for the sales, or create a nil return if there were none"]
    assert [_cell(dialog.table, 3, c) for c in (1, 9)] == ["Ready to freeze", "Freeze it"]
    assert [_cell(dialog.table, 4, c) for c in (1, 9)] == [
        "Quarterly filer", "Quarterly filer: the return is prepared in the last month of the quarter, from all three months"]
    assert [_cell(dialog.table, 5, c) for c in (1, 2)] == ["Frozen", "v2 (2026-12-28 10:30) - nil"]
    assert dialog.summary.text() == "1 ready to freeze, 1 frozen, 1 changed since frozen, 1 blocked, 1 without approved sales."
    assert "offline tool" in dialog.notice.text() and "not included" in dialog.notice.text()
    assert app is not None


def test_notes_that_need_an_answer_are_asked_one_by_one_and_nothing_is_saved_on_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = QApplication.instance() or QApplication([])
    overview = _g1_overview(tmp_path)
    asking = replace(overview.clients[0], unplaced_notes=(("CRN", "CN-1"), ("DBN", "DN-2")))
    overview = replace(overview, clients=[asking, *overview.clients[1:]])
    backend = _G1Backend(overview)
    answered: list[tuple[str, dict[tuple[str, str], str]]] = []

    def answer(code: str, answers: dict[tuple[str, str], str]) -> Gstr1Overview:
        answered.append((code, answers))
        return replace(overview, clients=[replace(asking, unplaced_notes=()), *overview.clients[1:]])

    dialog = Gstr1Dialog(overview, "en", backend.refresh, backend.prepare, answer=answer)
    asked: list[str] = []
    replies = iter([QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No])

    def question(_parent: object, _title: str, message: str, *_rest: object) -> QMessageBox.StandardButton:
        asked.append(message)
        return next(replies)

    monkeypatch.setattr(QMessageBox, "question", question)
    assert dialog.notes_button.isEnabled()
    assert "Answer the question about 2 credit or debit note(s)" in _cell(dialog.table, 0, 9)

    dialog.table.selectRow(0)
    dialog._answer_notes()  # the second question is cancelled: nothing is saved
    assert answered == [] and "credit note CN-1" in asked[0]

    dialog._answer_notes()
    assert answered == [("C1", {("CRN", "CN-1"): "Y", ("DBN", "DN-2"): "N"})]
    assert "debit note DN-2" in asked[-1]
    assert not dialog.notes_button.isEnabled()  # nothing is left to answer
    assert app is not None


def test_a_large_b2b_bill_with_an_assumed_quantity_is_noted_in_the_freeze_confirmation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = QApplication.instance() or QApplication([])
    dialog, _ = _g1_dialog(tmp_path)
    ready = replace(dialog.overview.clients[3], quantity_check=("INV-1", "INV-2"))
    asked = _confirm_with(monkeypatch, tick=False, button=QMessageBox.StandardButton.Cancel)

    assert dialog._confirmed([ready]) is False

    assert "Check the bill first" in asked[0] and "INV-1, INV-2" in asked[0] and "above Rs 50,000" in asked[0]
    quiet = _confirm_with(monkeypatch, tick=False, button=QMessageBox.StandardButton.Cancel)
    dialog._confirmed([dialog.overview.clients[3]])
    assert "Check the bill first" not in quiet[0]  # nothing to check: no warning
    assert app is not None


def test_a_sales_file_that_cannot_be_read_is_explained_on_the_screen(tmp_path: Path) -> None:
    client = _g1_client("C1", "Broken Ltd", gstr1_builder.BLOCKED, tmp_path, problem="ValueError: bad date")

    assert next_step_text(client, "en") == "The sales file cannot be read: ValueError: bad date"


def test_a_client_without_a_turnover_band_is_told_where_to_set_it(tmp_path: Path) -> None:
    client = replace(_g1_client("C1", "No Band Ltd", gstr1_builder.BLOCKED, tmp_path), band_missing=True)

    assert next_step_text(client, "en") == "Set the client's turnover band in Master Data > Manage Clients"
    assert "விற்றுமுதல்" in next_step_text(client, "ta")


def test_only_the_status_cell_is_shaded_and_the_screen_follows_the_language(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    backend = _G1Backend(_g1_overview(tmp_path))

    dialog = Gstr1Dialog(backend.overview, "ta", backend.refresh, backend.prepare)

    def shade(row: int, column: int) -> str | None:
        item = dialog.table.item(row, column)
        assert item is not None
        return item.background().color().name() if item.background().style() != Qt.BrushStyle.NoBrush else None

    assert _cell(dialog.table, 0, 1) == "தடைப்பட்டது"
    assert shade(0, 1) == QColor(OVERDUE_COLOR).name()  # blocked
    assert shade(1, 1) == QColor(ATTENTION).name()  # changed
    assert shade(3, 1) is None and shade(5, 1) is None  # ready and frozen are not shaded
    assert [shade(0, c) for c in (0, 2, 3, 9)] == [None] * 4
    assert app is not None


def test_a_warning_always_sets_its_own_text_colour_so_it_is_readable_on_a_dark_theme(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    backend = _G1Backend(_g1_overview(tmp_path))

    dialog = Gstr1Dialog(backend.overview, "en", backend.refresh, backend.prepare)

    assert dialog.notice.styleSheet() == notice_style()
    for background, tone in TONES.items():
        assert tone.background == background
        assert f"color: {tone.text}" in notice_style(background) and f"color: {tone.text}" in button_style(background)
        assert QColor(tone.text).lightness() < 120 < QColor(tone.background).lightness()  # dark text on a pale ground
    blocked = dialog.table.item(0, 1)
    assert blocked is not None and blocked.foreground().color().name() == TONES[OVERDUE_COLOR].text
    assert app is not None


def test_nothing_is_frozen_until_the_box_is_ticked_and_ok_pressed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = QApplication.instance() or QApplication([])
    told: list[str] = []
    monkeypatch.setattr(QMessageBox, "information", lambda _p, _t, message: told.append(message))
    dialog, backend = _g1_dialog(tmp_path)
    dialog.table.selectRow(3)  # Ready Ltd

    asked = _confirm_with(monkeypatch, tick=False, button=QMessageBox.StandardButton.Ok)
    dialog._freeze_selected()  # OK pressed, but the box was never ticked
    _confirm_with(monkeypatch, tick=True, button=QMessageBox.StandardButton.Cancel)
    dialog._freeze_selected()  # ticked, but cancelled

    assert backend.calls == []
    assert told == []
    assert "Freeze GSTR-1 for 11-2026" in asked[0] and "Ready Ltd" in asked[0]
    assert "no exports, SEZ supplies, nil-rated or exempt supplies, reverse charge, advances received" in asked[0]
    assert "e-commerce operator" in asked[0]
    assert "delivery challans" in asked[0] and "receipt, payment or refund vouchers" in asked[0]
    assert app is not None


def test_a_confirmed_freeze_is_run_and_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = QApplication.instance() or QApplication([])
    told: list[str] = []
    monkeypatch.setattr(QMessageBox, "information", lambda _p, _t, message: told.append(message))
    dialog, backend = _g1_dialog(tmp_path)
    dialog.table.selectRow(1)  # Changed Ltd: a new version

    _confirm_with(monkeypatch, tick=True, button=QMessageBox.StandardButton.Ok)
    dialog._freeze_selected()

    assert backend.calls == [(["C2"], [], [])]
    assert told == ["Frozen GSTR-1 for 1 client(s). Check each JSON file, then upload it on the GST portal."]
    assert _cell(dialog.table, 1, 1) == "Frozen" and _cell(dialog.table, 1, 2).startswith("v2")
    assert app is not None


def test_missing_document_numbers_are_confirmed_as_cancelled_or_the_client_is_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(QMessageBox, "information", lambda *_args: QMessageBox.StandardButton.Ok)
    gap = SeriesRange(1, "INV-", "INV-001", "INV-005", 3, ("INV-002", "INV-004"))
    ready = _g1_client("C4", "Ready Ltd", gstr1_builder.READY, tmp_path, gaps=(gap,))
    backend = _G1Backend(Gstr1Overview("11-2026", "2026-27", [ready]))
    dialog = Gstr1Dialog(backend.overview, "en", backend.refresh, backend.prepare)
    asked: list[str] = []
    answer = [QMessageBox.StandardButton.No]

    def question(_p: object, _t: str, message: str, *_rest: object) -> QMessageBox.StandardButton:
        asked.append(message)
        return answer[0]

    monkeypatch.setattr(QMessageBox, "question", question)
    dialog.table.selectRow(0)

    assert _cell(dialog.table, 0, 9) == "Freeze it; confirm that 2 missing document number(s) were cancelled"
    _confirm_with(monkeypatch, tick=True, button=QMessageBox.StandardButton.Ok)
    dialog._freeze_selected()  # the missing numbers are not confirmed
    dialog.overview = Gstr1Overview("11-2026", "2026-27", [ready])  # as it was before the first attempt
    dialog._fill()
    dialog.table.selectRow(0)
    answer[0] = QMessageBox.StandardButton.Yes
    dialog._freeze_selected()

    assert "Ready Ltd: INV-001 to INV-005: 3 found, 2 missing (INV-002, INV-004)" in asked[0]
    assert "choose No and add the missing bills first" in asked[0]
    assert backend.calls == [(["C4"], [], []), (["C4"], [], ["C4"])]
    assert app is not None


def test_freeze_all_ready_leaves_out_changed_clients_and_those_that_cannot_be_frozen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = QApplication.instance() or QApplication([])
    told: list[str] = []
    monkeypatch.setattr(QMessageBox, "information", lambda _p, _t, message: told.append(message))
    dialog, backend = _g1_dialog(tmp_path)
    dialog.table.selectRow(0)  # a blocked client

    dialog._freeze_selected()
    _confirm_with(monkeypatch, tick=True, button=QMessageBox.StandardButton.Ok)
    dialog._freeze_ready()

    assert told[0] == "Only a client that is ready or has changed can be frozen."
    assert backend.calls == [(["C4"], [], [])]  # only Ready Ltd; Changed Ltd is a deliberate, separate step
    assert not dialog.freeze_ready_button.isEnabled()  # nothing is ready any more
    assert app is not None


def test_a_nil_return_needs_a_client_with_no_sales_and_a_yes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = QApplication.instance() or QApplication([])
    told: list[str] = []
    asked: list[str] = []
    answer = [QMessageBox.StandardButton.No]

    def question(_p: object, _t: str, message: str, *_rest: object) -> QMessageBox.StandardButton:
        asked.append(message)
        return answer[0]

    monkeypatch.setattr(QMessageBox, "information", lambda _p, _t, message: told.append(message))
    monkeypatch.setattr(QMessageBox, "question", question)
    dialog, backend = _g1_dialog(tmp_path)

    dialog.table.selectRow(3)  # a client who has sales
    dialog._create_nil()
    dialog.table.selectRow(2)  # Empty Ltd
    dialog._create_nil()  # answered No

    assert told == ["A nil return can only be created for a client with no approved sales."]
    assert backend.calls == []
    assert "NIL GSTR-1 for C3 - Empty Ltd for 11-2026" in asked[0]
    assert "Only do this if that is true" in asked[0] and "1 bill(s) are still waiting for approval" in asked[0]

    answer[0] = QMessageBox.StandardButton.Yes
    dialog._create_nil()

    assert backend.calls == [([], ["C3"], [])]
    assert _cell(dialog.table, 2, 1) == "Frozen"
    assert app is not None


def test_refresh_reads_again_and_a_failure_keeps_what_is_shown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = QApplication.instance() or QApplication([])
    warned: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, message: warned.append(message))
    dialog, backend = _g1_dialog(tmp_path)

    dialog._refresh()

    assert backend.refreshed == 1

    def failing() -> Gstr1Overview:
        raise ValueError("Missing client_master.csv")

    dialog._refresh_overview = failing
    dialog._refresh()
    assert warned == ["Missing client_master.csv"]
    assert dialog.table.rowCount() == 6
    assert app is not None


def test_the_review_workbook_and_the_folder_can_be_opened(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = QApplication.instance() or QApplication([])
    opened: list[Path] = []
    told: list[str] = []
    warned: list[str] = []
    answer = [True]

    def open_it(path: Path) -> bool:
        opened.append(path)
        return answer[0]

    monkeypatch.setattr("gst_auto.ui.gstr1_dialog.open_path", open_it)
    monkeypatch.setattr(QMessageBox, "information", lambda _p, _t, message: told.append(message))
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, message: warned.append(message))
    dialog, _ = _g1_dialog(tmp_path)

    dialog.table.selectRow(3)  # nothing frozen yet: no workbook
    dialog._open_review()
    dialog.table.selectRow(1)
    dialog._open_review()
    dialog._open_folder()
    answer[0] = False
    dialog._open_folder()

    assert told == ["This client has no frozen file yet."]
    assert opened == [tmp_path / "GSTR1_Review_x_v1.xlsx", tmp_path, tmp_path]
    assert warned == [str(tmp_path)]
    assert app is not None


def test_the_gstr1_menu_item_works_without_api_keys_and_passes_the_operators_choices_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    window = MainWindow()

    assert window.gstr1_action.isEnabled()
    assert window.gstr1_action.text() == "Prepare GSTR-1..."
    window.language_combo.setCurrentIndex(window.language_combo.findData("ta"))
    assert window.gstr1_action.text() == "GSTR-1 தயாரிப்பு..."
    window._set_busy(True)
    assert not window.gstr1_action.isEnabled()
    window._set_busy(False)

    overview = _g1_overview(tmp_path)
    calls: list[tuple[str, list[str], list[str], list[str], str, bool]] = []
    seen: list[str] = []

    def backend(
        period: str, *, freeze_codes: Sequence[str] = (), nil_codes: Sequence[str] = (), gaps_confirmed: Sequence[str] = (),
        operator: str = "", confirmed: bool = False,
    ) -> Gstr1Overview:
        calls.append((period, list(freeze_codes), list(nil_codes), list(gaps_confirmed), operator, confirmed))
        return overview

    class FakeDialog:
        def __init__(self, shown: Gstr1Overview, language: str, refresh: Callable[[], Gstr1Overview],
                     prepare: Callable[[list[str], list[str], list[str]], Gstr1Overview], _parent: object, *,
                     answer: Callable[[str, dict[tuple[str, str], str]], Gstr1Overview],
                     import_iff: Callable[[str, Path], Gstr1Overview]) -> None:
            assert shown is overview and language == "ta"
            refresh()
            prepare(["C4"], [], ["C4"])
            prepare([], ["C3"], [])
            answer("C2", {("CRN", "CN-1"): "Y"})
            import_iff("C5", Path("iff.json"))

        def exec(self) -> int:
            return 0

    def run_now(message: str, function: Callable[[], object], callback: Callable[[object], None]) -> None:
        seen.append(message)
        callback(function())

    answered: list[tuple[str, str, dict[tuple[str, str], str]]] = []

    def answer_notes(period: str, code: str, answers: dict[tuple[str, str], str]) -> Gstr1Overview:
        answered.append((period, code, answers))
        return overview

    monkeypatch.setattr(gstr1_builder, "prepare_gstr1", backend)
    monkeypatch.setattr(gstr1_builder, "answer_notes", answer_notes)
    imported: list[tuple[str, str, Path]] = []

    def import_iff(period: str, code: str, source: Path) -> Gstr1Overview:
        imported.append((period, code, source))
        return overview

    monkeypatch.setattr(gstr1_builder, "import_iff", import_iff)
    monkeypatch.setattr("gst_auto.ui.main_window.Gstr1Dialog", FakeDialog)
    monkeypatch.setattr(window, "_operator", lambda: "Asha")
    monkeypatch.setattr(window, "_run_worker", run_now)

    window._prepare_gstr1()

    period = window._period()
    assert seen == ["அங்கீகரிக்கப்பட்ட பில்களில் GST பிழைகளைச் சரிபார்க்கிறது..."]
    assert calls == [
        (period, [], [], [], "", False),  # opening the screen checks the bills and changes nothing
        (period, [], [], [], "", False),  # Check Bills & Refresh does the same
        (period, ["C4"], [], ["C4"], "Asha", True),
        (period, [], ["C3"], [], "Asha", True),
    ]
    assert answered == [(period, "C2", {("CRN", "CN-1"): "Y"})]
    assert imported == [(period, "C5", Path("iff.json"))]
    window.close()
    assert app is not None
