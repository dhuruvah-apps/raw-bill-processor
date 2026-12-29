"""Main window: queue, review, approve and export bills."""
from __future__ import annotations

import os
from typing import TYPE_CHECKING, cast

from PySide6.QtCore import Qt, QThreadPool, Slot
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QStatusBar,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from gst_auto.core import app_settings, log_config, periods
from gst_auto.core.mail import gmail_credentials
from gst_auto.core.secrets import missing_required_secrets, save_settings
from gst_auto.core.workspace import LOG_ROOT, WORKSPACE
from gst_auto.models import (
    Bill,
    FetchResult,
    Gstr1Overview,
    HygieneReport,
    PracticeOverview,
    ReminderResult,
    TrackerSnapshot,
    UploadStatusReport,
)
from gst_auto.notify import fetch_gmail_attachments, send_reminders
from gst_auto.pipeline import (
    bill_edit,
    bill_review,
    exception_review,
    filing_tracker_and_audit,
    gstr1_builder,
    hygiene,
    intake,
    intake_status,
    master_data,
    practice_overview,
    tally_export,
)
from gst_auto.pipeline.bill_checks import NOTE_SEPARATOR
from gst_auto.ui.bill_edit_dialog import BillEditDialog
from gst_auto.ui.desktop import open_path
from gst_auto.ui.exceptions_dialog import ExceptionsDialog
from gst_auto.ui.filing_tracker_dialog import FilingTrackerDialog
from gst_auto.ui.formatting import (
    ROW_FIELDS,
    TABLE_COLUMN_KEYS,
    format_items,
    render_preview,
    source_file_path,
)
from gst_auto.ui.gmail_fetch_dialog import GmailFetchResultDialog
from gst_auto.ui.gstr1_dialog import Gstr1Dialog
from gst_auto.ui.hygiene_dialog import HygieneDialog, reports_folder
from gst_auto.ui.master_data_actions import generate_template, import_master_data, open_data_folder
from gst_auto.ui.master_data_manager import ManageDialog
from gst_auto.ui.practice_overview_dialog import PracticeOverviewDialog
from gst_auto.ui.settings_dialog import SettingsDialog
from gst_auto.ui.theme import apply_theme, configured_theme
from gst_auto.ui.tones import ATTENTION, TONES, button_style, shade
from gst_auto.ui.translations import data_text, text
from gst_auto.ui.upload_status_dialog import UploadStatusDialog
from gst_auto.ui.workers import Worker

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.pool = QThreadPool.globalInstance()
        self.rows: list[dict[str, str]] = []
        self._finished_callback: Callable[[object], None] | None = None
        self._busy = False
        self.missing_settings = missing_required_secrets()
        self.language = "en"
        self._build_ui()

    def _build_ui(self) -> None:
        self.setWindowTitle(text("window_title", self.language))
        self.resize(1260, 760)

        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)

        self.file_menu = self.menuBar().addMenu("")
        self.master_menu = self.menuBar().addMenu("")
        self.compliance_menu = self.menuBar().addMenu("")
        self.settings_menu = self.menuBar().addMenu("")
        self.help_menu = self.menuBar().addMenu("")
        self.exit_action = self.file_menu.addAction("")
        self.exit_action.triggered.connect(self.close)
        self.manage_clients_action = self.master_menu.addAction("")
        self.manage_clients_action.triggered.connect(
            lambda: ManageDialog(master_data.CLIENTS, self.language, self).exec()
        )
        self.manage_vendors_action = self.master_menu.addAction("")
        self.manage_vendors_action.triggered.connect(
            lambda: ManageDialog(master_data.VENDORS, self.language, self).exec()
        )
        self.master_menu.addSeparator()
        self.import_clients_action = self.master_menu.addAction("")
        self.import_clients_action.triggered.connect(
            lambda: import_master_data(self, master_data.CLIENTS, self.language)
        )
        self.import_vendors_action = self.master_menu.addAction("")
        self.import_vendors_action.triggered.connect(
            lambda: import_master_data(self, master_data.VENDORS, self.language)
        )
        self.master_menu.addSeparator()
        self.template_clients_action = self.master_menu.addAction("")
        self.template_clients_action.triggered.connect(
            lambda: generate_template(self, master_data.CLIENTS, self.language)
        )
        self.template_vendors_action = self.master_menu.addAction("")
        self.template_vendors_action.triggered.connect(
            lambda: generate_template(self, master_data.VENDORS, self.language)
        )
        self.master_menu.addSeparator()
        self.open_data_action = self.master_menu.addAction("")
        self.open_data_action.triggered.connect(open_data_folder)
        self.overview_action = self.compliance_menu.addAction("")
        self.overview_action.triggered.connect(self._show_practice_overview)
        self.compliance_menu.addSeparator()
        self.fetch_gmail_action = self.compliance_menu.addAction("")
        self.fetch_gmail_action.triggered.connect(self._fetch_from_gmail)
        self.upload_status_action = self.compliance_menu.addAction("")
        self.upload_status_action.triggered.connect(self._show_upload_status)
        self.compliance_menu.addSeparator()
        self.hygiene_action = self.compliance_menu.addAction("")
        self.hygiene_action.triggered.connect(self._check_gst_errors)
        self.gstr1_action = self.compliance_menu.addAction("")
        self.gstr1_action.triggered.connect(self._prepare_gstr1)
        self.filing_tracker_action = self.compliance_menu.addAction("")
        self.filing_tracker_action.triggered.connect(self._show_filing_tracker)
        self.compliance_menu.addSeparator()
        self.reports_action = self.compliance_menu.addAction("")
        self.reports_action.triggered.connect(self._open_reports_folder)
        self.settings_action = self.settings_menu.addAction("")
        self.settings_action.triggered.connect(self._open_settings)
        self.license_action = self.help_menu.addAction("")
        self.license_action.triggered.connect(self._show_license)
        self.open_logs_action = self.help_menu.addAction("")
        self.open_logs_action.triggered.connect(self._open_logs_folder)

        self.setup_banner = QFrame()
        self.setup_banner.setStyleSheet(
            "QFrame { background: " + TONES[ATTENTION].background + "; border: 1px solid " + TONES[ATTENTION].border
            + "; border-radius: 4px; } QLabel { border: none; color: " + TONES[ATTENTION].text + "; }"
        )
        banner_layout = QHBoxLayout(self.setup_banner)
        self.setup_banner_label = QLabel()
        self.setup_banner_label.setWordWrap(True)
        banner_layout.addWidget(self.setup_banner_label, 1)
        self.setup_banner_button = QPushButton()
        self.setup_banner_button.clicked.connect(self._open_settings)
        banner_layout.addWidget(self.setup_banner_button)
        main_layout.addWidget(self.setup_banner)

        controls = QHBoxLayout()
        self.period_label = QLabel()
        controls.addWidget(self.period_label)
        self.period_input = QLineEdit(app_settings.default_period())
        self.period_input.setMaximumWidth(130)
        self.period_input.editingFinished.connect(self._update_exceptions_button)
        controls.addWidget(self.period_input)
        self.operator_label = QLabel()
        controls.addWidget(self.operator_label)
        self.operator_input = QLineEdit()
        self.operator_input.setMaximumWidth(180)
        controls.addWidget(self.operator_input)
        controls.addStretch()

        self.language_label = QLabel()
        controls.addWidget(self.language_label)
        self.language_combo = QComboBox()
        self.language_combo.addItem("English", "en")
        self.language_combo.addItem("தமிழ்", "ta")
        configured_language = os.environ.get("GST_AUTO_LANGUAGE", "en").strip().lower()
        self.language = configured_language if configured_language in {"en", "ta"} else "en"
        self.language_combo.setCurrentIndex(0 if self.language == "en" else 1)
        self.language_combo.currentIndexChanged.connect(self._change_language)
        controls.addWidget(self.language_combo)

        self.process_button = QPushButton()
        self.retry_button = QPushButton()
        self.refresh_button = QPushButton()
        self.export_button = QPushButton()
        for button in [
            self.process_button,
            self.retry_button,
            self.refresh_button,
            self.export_button,
        ]:
            controls.addWidget(button)
        self.exceptions_button = QPushButton()
        self.exceptions_button.clicked.connect(self._open_exceptions)
        controls.addWidget(self.exceptions_button)
        main_layout.addLayout(controls)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.table = QTableWidget(0, len(TABLE_COLUMN_KEYS))
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.currentCellChanged.connect(self._show_selected)
        splitter.addWidget(self.table)

        detail_widget = QWidget()
        detail_layout = QVBoxLayout(detail_widget)
        self.details = QTextEdit()
        self.details.setReadOnly(True)
        detail_layout.addWidget(self.details)

        self.preview_label = QLabel()
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_label.setMinimumSize(420, 320)
        preview_scroll = QScrollArea()
        preview_scroll.setWidgetResizable(True)
        preview_scroll.setWidget(self.preview_label)
        detail_layout.addWidget(preview_scroll)

        decision_layout = QFormLayout()
        self.rejection_reason = QLineEdit()
        self.rejection_label = QLabel()
        decision_layout.addRow(self.rejection_label, self.rejection_reason)
        detail_layout.addLayout(decision_layout)

        decision_buttons = QHBoxLayout()
        self.edit_button = QPushButton()
        self.approve_button = QPushButton()
        self.reject_button = QPushButton()
        decision_buttons.addWidget(self.edit_button)
        decision_buttons.addWidget(self.approve_button)
        decision_buttons.addWidget(self.reject_button)
        detail_layout.addLayout(decision_buttons)
        splitter.addWidget(detail_widget)
        splitter.setSizes([760, 500])
        main_layout.addWidget(splitter)

        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        self._apply_language()

        self.process_button.clicked.connect(self._process_bills)
        self.retry_button.clicked.connect(self._retry_bills)
        self.refresh_button.clicked.connect(self._queue_and_refresh)
        self.export_button.clicked.connect(self._export_tally)
        self.edit_button.clicked.connect(self._edit_bill)
        self.approve_button.clicked.connect(lambda: self._decide("APPROVED"))
        self.reject_button.clicked.connect(lambda: self._decide("REJECTED"))

    def _change_language(self, index: int) -> None:
        language = self.language_combo.itemData(index)
        if isinstance(language, str):
            self.language = language
            self._apply_language()

    def _apply_language(self) -> None:
        self.setWindowTitle(text("window_title", self.language))
        self.file_menu.setTitle(text("file_menu", self.language))
        self.master_menu.setTitle(text("master_menu", self.language))
        self.manage_clients_action.setText(text("manage_clients", self.language))
        self.manage_vendors_action.setText(text("manage_vendors", self.language))
        self.import_clients_action.setText(text("import_clients", self.language))
        self.import_vendors_action.setText(text("import_vendors", self.language))
        self.template_clients_action.setText(text("template_clients", self.language))
        self.template_vendors_action.setText(text("template_vendors", self.language))
        self.open_data_action.setText(text("open_data_folder", self.language))
        self.compliance_menu.setTitle(text("compliance_menu", self.language))
        self.overview_action.setText(text("po_action", self.language))
        self.fetch_gmail_action.setText(text("gm_action", self.language))
        self.upload_status_action.setText(text("us_action", self.language))
        self.hygiene_action.setText(text("hy_action", self.language))
        self.gstr1_action.setText(text("g1_action", self.language))
        self.filing_tracker_action.setText(text("ft_action", self.language))
        self.reports_action.setText(text("open_reports_folder", self.language))
        self.settings_menu.setTitle(text("settings_menu", self.language))
        self.help_menu.setTitle(text("help_menu", self.language))
        self.exit_action.setText(text("exit", self.language))
        self.settings_action.setText(text("settings_action", self.language))
        self.license_action.setText(text("license_action", self.language))
        self.open_logs_action.setText(text("open_logs_folder", self.language))
        self.setup_banner_button.setText(text("banner_button", self.language))
        self.period_label.setText(text("period", self.language))
        self.operator_label.setText(text("operator", self.language))
        self.language_label.setText(text("language", self.language))
        self.process_button.setText(text("process", self.language))
        self.retry_button.setText(text("retry", self.language))
        self.refresh_button.setText(text("refresh", self.language))
        self.export_button.setText(text("export", self.language))
        self.rejection_label.setText(text("rejection_reason", self.language))
        self.edit_button.setText(text("edit_bill", self.language))
        self.approve_button.setText(text("approve", self.language))
        self.reject_button.setText(text("reject", self.language))
        self.table.setHorizontalHeaderLabels(
            [text(key, self.language) for key in TABLE_COLUMN_KEYS]
        )
        if self.table.currentRow() >= 0:
            self._show_selected(self.table.currentRow())
        elif not self.rows:
            self.preview_label.setText(text("preview_prompt", self.language))
        self._update_exceptions_button()
        self._refresh_actions()
        self.status_bar.showMessage(text("ready", self.language))

    def _open_exception_count(self) -> int:
        """How many held bills and failed files wait for the period (zero when that cannot be told yet)."""
        try:
            return exception_review.count_open(self._period())
        except (OSError, ValueError):  # no master data yet, or a period that is not MM-YYYY
            return 0

    def _update_exceptions_button(self) -> None:
        """Show how many held bills and failed files wait for the period, so they are never overlooked."""
        count = self._open_exception_count()
        self.exceptions_button.setText(text("exceptions_button", self.language, count=count))
        self.exceptions_button.setStyleSheet(button_style() if count else "")

    def _open_exceptions(self) -> None:
        self._open_exceptions_for("")

    def _open_exceptions_for(self, client_code: str) -> None:
        """The Exceptions screen, with the client's first held bill selected when a client is given."""
        try:
            dialog = ExceptionsDialog(
                self._period(), self.language, self._operator(), not self.missing_settings, self,
                client_code=client_code,
            )
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, text("action_error_title", self.language), str(exc))
            return
        dialog.exec()
        if dialog.changed:  # bills were released or moved: show them in the review queue
            bill_review.queue_processed_bills(self._period())
            self._show_rows(bill_review.pending_bill_rows(self._period()))
        self._update_exceptions_button()
        if dialog.retry_requested:
            self._retry_bills()

    def _valid_period(self) -> str | None:
        """The period typed in, or None (after telling the operator) when it is not MM-YYYY."""
        period = self._period()
        if periods.is_period(period):
            return period
        QMessageBox.warning(self, text("action_error_title", self.language), text("period_invalid", self.language))
        return None

    def _gmail_ready(self) -> bool:
        """True when the Gmail sender and App Password are set; otherwise tells the operator where to enter them."""
        sender, password = gmail_credentials()
        if sender and password:
            return True
        QMessageBox.warning(self, text("gm_title", self.language), text("needs_gmail", self.language))
        return False

    def _show_upload_status(self) -> None:
        period = self._valid_period()
        if period is None:
            return

        def scan() -> UploadStatusReport:
            return intake_status.scan_intake_status(period)

        def complete(report: object) -> None:
            self._set_busy(False)
            self.status_bar.showMessage(text("ready", self.language))
            sender, password = gmail_credentials()
            dialog = UploadStatusDialog(
                cast("UploadStatusReport", report), self.language, bool(sender and password), self
            )
            dialog.exec()
            if dialog.send_requested:
                self._send_reminders(period)

        self._run_worker(text("us_running", self.language), scan, complete)

    def _send_reminders(self, period: str) -> None:
        def send() -> ReminderResult:
            return send_reminders.send_batch_reminders(period)

        def complete(result: object) -> None:
            self._set_busy(False)
            self.status_bar.showMessage(text("ready", self.language))
            sent = cast("ReminderResult", result)
            message = text("us_sent", self.language, sent=sent.sent, skipped=sent.skipped)
            if sent.failed:
                details = "\n".join(f"{client}: {why}" for client, why in sent.failed)
                message += text("us_failed", self.language, count=len(sent.failed), details=details)
            QMessageBox.information(self, text("us_send_title", self.language), message)

        self._run_worker(text("us_sending", self.language), send, complete)

    def _fetch_from_gmail(self) -> None:
        period = self._valid_period()
        if period is None or not self._gmail_ready():
            return
        box = QMessageBox(
            QMessageBox.Icon.Question, text("gm_title", self.language), text("gm_confirm", self.language, period=period),
            QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel, self,
        )
        include_read = QCheckBox(text("gm_include_read", self.language))
        box.setCheckBox(include_read)
        if box.exec() != QMessageBox.StandardButton.Ok:
            return
        unread_only = not include_read.isChecked()

        def fetch() -> FetchResult:
            return fetch_gmail_attachments.fetch_attachments_and_approvals(period, unread_only=unread_only)

        def complete(result: object) -> None:
            self._set_busy(False)
            self.status_bar.showMessage(text("ready", self.language))
            dialog = GmailFetchResultDialog(
                cast("FetchResult", result), self.language, not self.missing_settings, self
            )
            dialog.exec()
            if dialog.process_requested:
                self._process_bills()

        self._run_worker(text("gm_running", self.language), fetch, complete)

    def _show_filing_tracker(self) -> None:
        period = self._valid_period()
        if period is None:
            return

        def load() -> TrackerSnapshot:
            return filing_tracker_and_audit.load_tracker(period)

        def complete(snapshot: object) -> None:
            self._set_busy(False)
            self.status_bar.showMessage(text("ready", self.language))
            sender, password = gmail_credentials()
            dialog = FilingTrackerDialog(
                cast("TrackerSnapshot", snapshot), self.language, bool(sender and password), load, self
            )
            dialog.exec()

        self._run_worker(text("ft_running", self.language), load, complete)

    def _show_practice_overview(self) -> None:
        period = self._valid_period()
        if period is None:
            return

        def load() -> PracticeOverview:
            return practice_overview.build_overview(period)

        def complete(overview: object) -> None:
            self._set_busy(False)
            self.status_bar.showMessage(text("ready", self.language))
            dialog = PracticeOverviewDialog(cast("PracticeOverview", overview), self.language, load, self)
            dialog.exec()
            if dialog.exceptions_for:
                self._open_exceptions_for(dialog.exceptions_for)

        self._run_worker(text("po_running", self.language), load, complete)

    def _prepare_gstr1(self) -> None:
        period = self._valid_period()
        if period is None:
            return
        operator = self._operator()

        def refresh() -> Gstr1Overview:
            return gstr1_builder.prepare_gstr1(period)

        def prepare(freeze: list[str], nil: list[str], gaps: list[str]) -> Gstr1Overview:
            return gstr1_builder.prepare_gstr1(
                period, freeze_codes=freeze, nil_codes=nil, gaps_confirmed=gaps, operator=operator, confirmed=True,
            )

        def answer(code: str, answers: dict[tuple[str, str], str]) -> Gstr1Overview:
            return gstr1_builder.answer_notes(period, code, answers)

        def import_iff(code: str, source: Path) -> Gstr1Overview:
            return gstr1_builder.import_iff(period, code, source)

        def complete(overview: object) -> None:
            self._set_busy(False)
            self.status_bar.showMessage(text("ready", self.language))
            Gstr1Dialog(
                cast("Gstr1Overview", overview), self.language, refresh, prepare, self, answer=answer, import_iff=import_iff,
            ).exec()

        self._run_worker(text("g1_running", self.language), refresh, complete)

    def _check_gst_errors(self) -> None:
        period = self._valid_period()
        if period is None:
            return

        def check() -> HygieneReport:
            return hygiene.run_hygiene_for_period(period, approved_only=True)

        def complete(report: object) -> None:
            self._set_busy(False)
            self.status_bar.showMessage(text("ready", self.language))
            HygieneDialog(cast("HygieneReport", report), self.language, self).exec()

        self._run_worker(text("hy_running", self.language), check, complete)

    def _open_reports_folder(self) -> None:
        folder = reports_folder(self._period())
        if not open_path(folder):
            QMessageBox.warning(
                self, text("action_error_title", self.language), text("open_failed", self.language, path=folder)
            )

    def _open_logs_folder(self) -> None:
        folder = log_config.log_directory() or LOG_ROOT
        folder.mkdir(parents=True, exist_ok=True)
        if not open_path(folder):
            QMessageBox.warning(
                self, text("action_error_title", self.language), text("open_failed", self.language, path=folder)
            )

    def _period(self) -> str:
        return self.period_input.text().strip() or app_settings.default_period()

    def _operator(self) -> str:
        return self.operator_input.text().strip() or text("operator", self.language).lower()

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._refresh_actions()

    def _refresh_actions(self) -> None:
        """Enable actions only when idle and every required setting is configured."""
        enabled = not self._busy and not self.missing_settings
        self.setup_banner.setVisible(bool(self.missing_settings))
        if self.missing_settings:
            names = ", ".join(text(f"{key.lower()}_name", self.language) for key in self.missing_settings)
            self.setup_banner_label.setText(text("banner_missing", self.language, missing=names))
        for button in [
            self.process_button,
            self.retry_button,
            self.refresh_button,
            self.export_button,
            self.edit_button,
            self.approve_button,
            self.reject_button,
        ]:
            button.setEnabled(enabled)
        self.exceptions_button.setEnabled(not self._busy)  # held bills need no API keys
        self.hygiene_action.setEnabled(not self._busy)  # checks local files only
        self.gstr1_action.setEnabled(not self._busy)  # local files only
        self.overview_action.setEnabled(not self._busy)  # local files and registers only
        self.filing_tracker_action.setEnabled(not self._busy)  # local registers; asks for Gmail itself
        self.upload_status_action.setEnabled(not self._busy)
        self.fetch_gmail_action.setEnabled(not self._busy)  # asks for the Gmail settings itself

    def _open_settings(self) -> None:
        dialog = SettingsDialog(self.language, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        values = dialog.values()
        try:
            save_settings(values)
            app_settings.save(dialog.app_values())
        except (OSError, ValueError) as exc:
            QMessageBox.critical(self, text("settings_error", self.language), str(exc))
            return
        self.missing_settings = missing_required_secrets()
        log_config.set_level()
        apply_theme(configured_theme())
        index = self.language_combo.findData(values["GST_AUTO_LANGUAGE"])
        if index >= 0 and index != self.language_combo.currentIndex():
            self.language_combo.setCurrentIndex(index)  # triggers _apply_language
        self._refresh_actions()
        self.status_bar.showMessage(text("settings_saved", self.language))

    def _show_license(self) -> None:
        license_file = WORKSPACE / "LICENSE.txt"
        if not license_file.is_file():
            QMessageBox.warning(
                self, text("license_title", self.language), text("license_missing", self.language)
            )
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(text("license_title", self.language))
        dialog.resize(760, 560)
        layout = QVBoxLayout(dialog)
        viewer = QPlainTextEdit(license_file.read_text(encoding="utf-8"))
        viewer.setReadOnly(True)
        layout.addWidget(viewer)
        dialog.exec()

    def _run_worker(
        self,
        message: str,
        function: Callable[..., object],
        callback: Callable[[object], None],
        *args: object,
    ) -> None:
        self._set_busy(True)
        self.status_bar.showMessage(message)
        worker = Worker(function, *args)
        self._finished_callback = callback
        worker.signals.finished.connect(self._worker_finished)
        worker.signals.error.connect(self._worker_error)
        self.pool.start(worker)

    @Slot(object)
    def _worker_finished(self, result: object) -> None:
        callback = self._finished_callback
        self._finished_callback = None
        if callback is not None:
            callback(result)

    @Slot(str)
    def _worker_error(self, message: str) -> None:
        self._set_busy(False)
        self.status_bar.showMessage(text("error", self.language))
        log_folder = log_config.log_directory()
        if log_folder is not None:
            message += "\n\n" + text("error_see_log", self.language, path=log_folder)
        QMessageBox.critical(self, text("error_title", self.language), message)

    def _process_bills(self) -> None:
        def process() -> list[dict[str, str]]:
            intake.sweep_existing_backlog()
            bill_review.queue_processed_bills(self._period())
            return bill_review.pending_bill_rows(self._period())

        self._run_worker(text("processing", self.language), process, self._show_rows)

    def _retry_bills(self) -> None:
        def retry() -> list[dict[str, str]]:
            intake.retry_failed_files()
            bill_review.queue_processed_bills(self._period())
            return bill_review.pending_bill_rows(self._period())

        self._run_worker(text("retrying", self.language), retry, self._show_rows)

    def _queue_and_refresh(self) -> None:
        def queue() -> list[dict[str, str]]:
            bill_review.queue_processed_bills(self._period())
            return bill_review.pending_bill_rows(self._period())

        self._run_worker(text("queueing", self.language), queue, self._show_rows)

    def _export_tally(self) -> None:
        waiting = self._open_exception_count()
        if waiting:
            # Bills held in Exceptions are not in the approved set, so exporting now would drop them from Tally unnoticed.
            question = text("export_blocked", self.language, count=waiting, period=self._period())
            if QMessageBox.question(self, text("export_title", self.language), question) == QMessageBox.StandardButton.Yes:
                self._open_exceptions()
            return

        def export() -> list[Path]:
            return tally_export.export_tally_xml(self._period())

        def complete(paths: object) -> None:
            output_paths = cast("list[Path]", paths)
            self._set_busy(False)
            count = len(output_paths)
            self.status_bar.showMessage(text("exported", self.language, count=count))
            QMessageBox.information(
                self,
                text("export_title", self.language),
                text("export_success", self.language, count=count) if count else text("export_empty", self.language),
            )

        self._run_worker(text("exporting", self.language), export, complete)

    def _edit_bill(self) -> None:
        row = self._selected_row()
        if row is None:
            QMessageBox.warning(self, text("no_bill_title", self.language), text("no_bill", self.language))
            return

        bill = Bill.from_row(row)
        saved_hash: list[str] = []

        def save(changes: dict[str, str], items: list[dict[str, str]]) -> None:
            saved_hash.append(
                bill_edit.update_bill(self._period(), bill.record_hash, changes, self._operator(), items)
            )

        if BillEditDialog(bill, self.language, save, self, notes=bill.review_notes).exec() != QDialog.DialogCode.Accepted:
            return
        self._show_rows(bill_review.pending_bill_rows(self._period()))
        for index, pending in enumerate(self.rows):
            if pending["record_hash"] == saved_hash[-1]:
                self.table.selectRow(index)
                break
        self.status_bar.showMessage(text("edit_saved", self.language))

    def _decide(self, status: str) -> None:
        row = self._selected_row()
        if row is None:
            QMessageBox.warning(self, text("no_bill_title", self.language), text("no_bill", self.language))
            return
        reason = self.rejection_reason.text().strip()
        if status == "REJECTED" and not reason:
            QMessageBox.warning(
                self,
                text("reason_title", self.language),
                text("reason_required", self.language),
            )
            return

        def decide() -> list[dict[str, str]]:
            changed = bill_review.decide_bill(
                self._period(),
                row["record_hash"],
                status,
                self._operator(),
                reason,
            )
            if not changed:
                raise RuntimeError(text("queued_not_found", self.language))
            return bill_review.pending_bill_rows(self._period())

        message_key = "approved_bill" if status == "APPROVED" else "rejected_bill"
        self._run_worker(text(message_key, self.language), decide, self._show_rows)

    def _show_rows(self, result: object) -> None:
        self._set_busy(False)
        self._update_exceptions_button()
        self.rows = cast("list[dict[str, str]]", result)
        self.table.setRowCount(0)
        for row_data in self.rows:
            row_index = self.table.rowCount()
            self.table.insertRow(row_index)
            for column, field in enumerate(ROW_FIELDS):
                item = QTableWidgetItem(data_text(field, row_data.get(field, ""), self.language))
                item.setData(Qt.ItemDataRole.UserRole, row_data)
                if row_data.get("review_notes"):
                    shade(item, ATTENTION)
                    item.setToolTip(row_data["review_notes"].replace(NOTE_SEPARATOR, "\n"))
                self.table.setItem(row_index, column, item)
        self.table.resizeColumnsToContents()
        self.status_bar.showMessage(text("pending_count", self.language, count=len(self.rows)))
        if self.rows:
            self.table.selectRow(0)
        else:
            self.details.clear()
            self.preview_label.clear()
            self.preview_label.setText(text("no_pending", self.language))

    def _selected_row(self) -> dict[str, str] | None:
        row_index = self.table.currentRow()
        if row_index < 0:
            return None
        item = self.table.item(row_index, 0)
        if item is None:
            return None
        return cast("dict[str, str]", item.data(Qt.ItemDataRole.UserRole))

    def _show_selected(self, row_index: int, *_: object) -> None:
        if row_index < 0:
            return
        item = self.table.item(row_index, 0)
        if item is None:
            return
        row = cast("dict[str, str]", item.data(Qt.ItemDataRole.UserRole))
        notes = [note for note in row.get("review_notes", "").split(NOTE_SEPARATOR) if note]
        lines = [
            *([text("review_notes", self.language).upper() + ":", *notes, ""] if notes else []),
            f"{text('client', self.language)}: {row.get('client_code', '')} / {row.get('client_gstin', '')}",
            f"{text('invoice', self.language)}: {row.get('invoice_no', '')}",
            f"{text('date', self.language)}: {row.get('invoice_date', '')}",
            f"{text('direction', self.language)}: "
            f"{data_text('supply_direction', row.get('supply_direction', ''), self.language)}",
            f"{text('party', self.language)}: {row.get('counterparty_name', '')}",
            f"{text('party_gstin', self.language)}: {row.get('counterparty_gstin', '')}",
            f"{text('state', self.language)}: {row.get('pos_state_code', '')}",
            f"{text('hsn_sac', self.language)}: {row.get('hsn_sac', '')}",
            f"{text('taxable', self.language)}: {row.get('taxable_value', '')}",
            f"{text('cgst', self.language)}: {row.get('cgst', '')}",
            f"{text('sgst', self.language)}: {row.get('sgst', '')}",
            f"{text('igst', self.language)}: {row.get('igst', '')}",
            f"{text('cess', self.language)}: {row.get('cess', '')}",
            f"{text('grand_total', self.language)}: {row.get('grand_total', '')}",
            "",
            text("items", self.language),
            format_items(row.get("items_json", ""), self.language),
        ]
        self.details.setPlainText("\n".join(lines))

        path = source_file_path(row.get("period_dir", ""), row.get("source_file", ""))
        preview = render_preview(path)
        if preview is None:
            self.preview_label.clear()
            self.preview_label.setText(text("preview_unavailable", self.language, path=path))
        else:
            self.preview_label.setPixmap(
                preview.scaled(
                    self.preview_label.size(),
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
