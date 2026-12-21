"""PySide6 desktop GUI for raw bill processing and operator review."""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pymupdf
from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal, Slot
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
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

from gst_auto.core.log_config import setup_logging
from gst_auto.core.secrets import load_phase_secrets
from gst_auto.pipeline import bill_review, intake, tally_export

if getattr(sys, "frozen", False) and not os.environ.get("GST_AUTO_HOME"):
    os.environ["GST_AUTO_HOME"] = str(Path(sys.executable).resolve().parent)

if TYPE_CHECKING:
    from collections.abc import Callable

LANGUAGE_TEXTS = {
    "en": {
        "window_title": "Raw Bill Processing & Tally Export",
        "period": "Period",
        "operator": "Operator",
        "language": "Language",
        "process": "Process Raw Bills",
        "retry": "Retry Failed",
        "refresh": "Queue / Refresh",
        "export": "Export Approved to Tally",
        "preview_prompt": "Select a pending bill to preview its original.",
        "rejection_reason": "Rejection reason",
        "approve": "Approve",
        "reject": "Reject",
        "ready": "Ready",
        "error": "Error",
        "error_title": "Raw Bill Processing Error",
        "processing": "Processing raw bills...",
        "retrying": "Retrying failed bills...",
        "queueing": "Queueing processed bills...",
        "exporting": "Exporting approved bills...",
        "export_title": "Tally Export",
        "exported": "Exported {count} Tally XML file(s)",
        "export_success": "Exported {count} approved-bill XML file(s).",
        "export_empty": "No approved bills were available.",
        "no_bill_title": "No Bill Selected",
        "no_bill": "Select a pending bill first.",
        "reason_title": "Rejection Reason Required",
        "reason_required": "Enter a rejection reason.",
        "queued_not_found": "The queued bill could not be found.",
        "approved_bill": "Approved bill...",
        "rejected_bill": "Rejected bill...",
        "pending_count": "{count} pending bill(s)",
        "no_pending": "No pending bills.",
        "preview_unavailable": "Preview unavailable.\n{path}",
        "no_items": "No item details available.",
        "items": "Items:",
        "client": "Client",
        "invoice": "Invoice",
        "date": "Date",
        "direction": "Direction",
        "sales": "SALES",
        "purchase": "PURCHASE",
        "party": "Party",
        "party_gstin": "Party GSTIN",
        "state": "State",
        "hsn_sac": "HSN/SAC",
        "taxable": "Taxable",
        "cgst": "CGST",
        "sgst": "SGST",
        "igst": "IGST",
        "cess": "CESS",
        "grand_total": "Grand Total",
        "status": "Status",
        "pending": "PENDING",
        "approved": "APPROVED",
        "rejected": "REJECTED",
        "qty": "qty",
        "rate": "rate",
        "gst": "GST",
    },
    "ta": {
        "window_title": "மூல பில் செயலாக்கம் & Tally ஏற்றுமதி",
        "period": "காலம்",
        "operator": "ஆபரேட்டர்",
        "language": "மொழி",
        "process": "மூல பில்களை செயலாக்கு",
        "retry": "தோல்வியடைந்ததை மீண்டும் முயற்சி",
        "refresh": "வரிசை / புதுப்பி",
        "export": "அங்கீகரிக்கப்பட்டதை Tally-க்கு ஏற்று",
        "preview_prompt": "மூல பில் முன்னோட்டத்திற்கு பில்களைத் தேர்ந்தெடுக்கவும்.",
        "rejection_reason": "நிராகரிப்பு காரணம்",
        "approve": "அங்கீகரி",
        "reject": "நிராகரி",
        "ready": "தயார்",
        "error": "பிழை",
        "error_title": "மூல பில் செயலாக்கப் பிழை",
        "processing": "மூல பில்கள் செயலாக்கப்படுகின்றன...",
        "retrying": "தோல்வியடைந்த பில்கள் மீண்டும் முயற்சிக்கப்படுகின்றன...",
        "queueing": "செயலாக்கப்பட்ட பில்கள் வரிசைப்படுத்தப்படுகின்றன...",
        "exporting": "அங்கீகரிக்கப்பட்ட பில்கள் Tally-க்கு ஏற்றப்படுகின்றன...",
        "export_title": "Tally ஏற்றுமதி",
        "exported": "{count} Tally XML கோப்பு(கள்) ஏற்றுமதி செய்யப்பட்டது",
        "export_success": "{count} அங்கீகரிக்கப்பட்ட பில் XML கோப்பு(கள்) ஏற்றுமதி செய்யப்பட்டது.",
        "export_empty": "அங்கீகரிக்கப்பட்ட பில்கள் இல்லை.",
        "no_bill_title": "பில் தேர்ந்தெடுக்கப்படவில்லை",
        "no_bill": "முதலில் ஒரு நிலுவையில் உள்ள பில்களைத் தேர்ந்தெடுக்கவும்.",
        "reason_title": "நிராகரிப்பு காரணம் தேவை",
        "reason_required": "நிராகரிப்பு காரணத்தை உள்ளிடவும்.",
        "queued_not_found": "வரிசையில் உள்ள பில் கிடைக்கவில்லை.",
        "approved_bill": "பில் அங்கீகரிக்கப்படுகிறது...",
        "rejected_bill": "பில் நிராகரிக்கப்படுகிறது...",
        "pending_count": "{count} நிலுவையில் உள்ள பில்(கள்)",
        "no_pending": "நிலுவையில் உள்ள பில்கள் இல்லை.",
        "preview_unavailable": "முன்னோட்டம் கிடைக்கவில்லை.\n{path}",
        "no_items": "பொருள் விவரங்கள் இல்லை.",
        "items": "பொருட்கள்:",
        "client": "வாடிக்கையாளர்",
        "invoice": "விலைப்பட்டியல்",
        "date": "தேதி",
        "direction": "திசை",
        "sales": "விற்பனை",
        "purchase": "கொள்முதல்",
        "party": "தரப்பினர்",
        "party_gstin": "தரப்பினர் GSTIN",
        "state": "மாநிலம்",
        "hsn_sac": "HSN/SAC",
        "taxable": "வரி விதிக்கக்கூடியது",
        "cgst": "CGST",
        "sgst": "SGST",
        "igst": "IGST",
        "cess": "CESS",
        "grand_total": "மொத்த தொகை",
        "status": "நிலை",
        "pending": "நிலுவை",
        "approved": "அங்கீகரிக்கப்பட்டது",
        "rejected": "நிராகரிக்கப்பட்டது",
        "qty": "அளவு",
        "rate": "விலை",
        "gst": "GST",
    },
}


def text(key: str, language: str = "en", **kwargs: object) -> str:
    value = LANGUAGE_TEXTS.get(language, LANGUAGE_TEXTS["en"]).get(key, LANGUAGE_TEXTS["en"].get(key, key))
    return value.format(**kwargs)


def data_text(field: str, value: object, language: str = "en") -> str:
    clean = str(value).strip()
    if field == "supply_direction":
        return text(clean.lower(), language) if clean.upper() in {"SALES", "PURCHASE"} else clean
    if field == "approval_status":
        return text(clean.lower(), language) if clean.upper() in {"PENDING", "APPROVED", "REJECTED"} else clean
    return clean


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
        items = json.loads(str(items_json))
    except (json.JSONDecodeError, TypeError):
        return text("no_items", language)
    if not isinstance(items, list):
        return text("no_items", language)

    lines: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        lines.append(
            f"{item.get('item_description', '')} | "
            f"{text('qty', language)}={item.get('quantity', '')} | "
            f"{text('rate', language)}={item.get('rate', '')} | "
            f"{text('taxable', language)}={item.get('taxable_value', '')} | "
            f"{text('gst', language)}={item.get('tax_rate', '')}%"
        )
    return "\n".join(lines) or text("no_items", language)


def source_file_path(period_dir: object, source_file: object) -> Path:
    return Path(str(period_dir)) / "02_Processed" / "raw_archive" / str(source_file)


def _render_preview(path: Path) -> QPixmap | None:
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


class WorkerSignals(QObject):
    finished = Signal(object)
    error = Signal(str)


class Worker(QRunnable):
    def __init__(self, function: Callable[..., object], *args: object, **kwargs: object) -> None:
        super().__init__()
        self.function = function
        self.args = args
        self.kwargs = kwargs
        self.signals = WorkerSignals()

    def run(self) -> None:
        try:
            result = self.function(*self.args, **self.kwargs)
        except Exception as exc:
            self.signals.error.emit(f"{type(exc).__name__}: {exc}")
        else:
            self.signals.finished.emit(result)


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.pool = QThreadPool.globalInstance()
        self.rows: list[dict[str, str]] = []
        self._finished_callback: Callable[[object], None] | None = None
        self.language = "en"
        self._build_ui()

    def _build_ui(self) -> None:
        self.setWindowTitle(text("window_title", self.language))
        self.resize(1260, 760)

        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)

        controls = QHBoxLayout()
        self.period_label = QLabel()
        controls.addWidget(self.period_label)
        self.period_input = QLineEdit("11-2026")
        self.period_input.setMaximumWidth(130)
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
        self.approve_button = QPushButton()
        self.reject_button = QPushButton()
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
        self.approve_button.clicked.connect(lambda: self._decide("APPROVED"))
        self.reject_button.clicked.connect(lambda: self._decide("REJECTED"))

    def _change_language(self, index: int) -> None:
        language = self.language_combo.itemData(index)
        if isinstance(language, str):
            self.language = language
            self._apply_language()

    def _apply_language(self) -> None:
        self.setWindowTitle(text("window_title", self.language))
        self.period_label.setText(text("period", self.language))
        self.operator_label.setText(text("operator", self.language))
        self.language_label.setText(text("language", self.language))
        self.process_button.setText(text("process", self.language))
        self.retry_button.setText(text("retry", self.language))
        self.refresh_button.setText(text("refresh", self.language))
        self.export_button.setText(text("export", self.language))
        self.rejection_label.setText(text("rejection_reason", self.language))
        self.approve_button.setText(text("approve", self.language))
        self.reject_button.setText(text("reject", self.language))
        self.table.setHorizontalHeaderLabels(
            [text(key, self.language) for key in TABLE_COLUMN_KEYS]
        )
        if self.table.currentRow() >= 0:
            self._show_selected(self.table.currentRow())
        elif not self.rows:
            self.preview_label.setText(text("preview_prompt", self.language))
        self.status_bar.showMessage(text("ready", self.language))

    def _period(self) -> str:
        return self.period_input.text().strip() or bill_review.DEFAULT_PERIOD

    def _operator(self) -> str:
        return self.operator_input.text().strip() or text("operator", self.language).lower()

    def _set_busy(self, busy: bool) -> None:
        for button in [
            self.process_button,
            self.retry_button,
            self.refresh_button,
            self.export_button,
            self.approve_button,
            self.reject_button,
        ]:
            button.setEnabled(not busy)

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
        self.rows = cast("list[dict[str, str]]", result)
        self.table.setRowCount(0)
        for row_data in self.rows:
            row_index = self.table.rowCount()
            self.table.insertRow(row_index)
            for column, field in enumerate(ROW_FIELDS):
                item = QTableWidgetItem(data_text(field, row_data.get(field, ""), self.language))
                item.setData(Qt.ItemDataRole.UserRole, row_data)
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
        lines = [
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
        preview = _render_preview(path)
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


def main(argv: list[str] | None = None) -> int:
    setup_logging()
    load_phase_secrets()
    app = QApplication(sys.argv if argv is None else argv)
    app.setOrganizationName("Dhuruvah Apps")
    app.setApplicationName("Raw Bill Processing")
    app.setStyle("Fusion")
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
