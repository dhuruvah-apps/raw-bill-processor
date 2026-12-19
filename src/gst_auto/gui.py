"""PySide6 desktop GUI for raw bill processing and operator review."""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pymupdf
from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal, Slot
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QApplication,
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

if TYPE_CHECKING:
    from collections.abc import Callable

TABLE_COLUMNS = [
    "Client",
    "Invoice",
    "Direction",
    "Party",
    "GSTIN",
    "State",
    "HSN/SAC",
    "Taxable",
    "CGST",
    "SGST",
    "IGST",
    "CESS",
    "Grand Total",
    "Status",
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


def format_items(items_json: object) -> str:
    try:
        items = json.loads(str(items_json))
    except (json.JSONDecodeError, TypeError):
        return "No item details available."
    if not isinstance(items, list):
        return "No item details available."

    lines: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        lines.append(
            f"{item.get('item_description', '')} | "
            f"qty={item.get('quantity', '')} | "
            f"rate={item.get('rate', '')} | "
            f"taxable={item.get('taxable_value', '')} | "
            f"GST={item.get('tax_rate', '')}%"
        )
    return "\n".join(lines) or "No item details available."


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
        self._build_ui()

    def _build_ui(self) -> None:
        self.setWindowTitle("Raw Bill Processing & Tally Export")
        self.resize(1260, 760)

        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)

        controls = QHBoxLayout()
        controls.addWidget(QLabel("Period"))
        self.period_input = QLineEdit("11-2026")
        self.period_input.setMaximumWidth(130)
        controls.addWidget(self.period_input)
        controls.addWidget(QLabel("Operator"))
        self.operator_input = QLineEdit()
        self.operator_input.setMaximumWidth(180)
        controls.addWidget(self.operator_input)
        controls.addStretch()

        self.process_button = QPushButton("Process Raw Bills")
        self.retry_button = QPushButton("Retry Failed")
        self.refresh_button = QPushButton("Queue / Refresh")
        self.export_button = QPushButton("Export Approved to Tally")
        for button in [
            self.process_button,
            self.retry_button,
            self.refresh_button,
            self.export_button,
        ]:
            controls.addWidget(button)
        main_layout.addLayout(controls)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.table = QTableWidget(0, len(TABLE_COLUMNS))
        self.table.setHorizontalHeaderLabels(TABLE_COLUMNS)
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

        self.preview_label = QLabel("Select a pending bill to preview its original.")
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_label.setMinimumSize(420, 320)
        preview_scroll = QScrollArea()
        preview_scroll.setWidgetResizable(True)
        preview_scroll.setWidget(self.preview_label)
        detail_layout.addWidget(preview_scroll)

        decision_layout = QFormLayout()
        self.rejection_reason = QLineEdit()
        decision_layout.addRow("Rejection reason", self.rejection_reason)
        detail_layout.addLayout(decision_layout)

        decision_buttons = QHBoxLayout()
        self.approve_button = QPushButton("Approve")
        self.reject_button = QPushButton("Reject")
        decision_buttons.addWidget(self.approve_button)
        decision_buttons.addWidget(self.reject_button)
        detail_layout.addLayout(decision_buttons)
        splitter.addWidget(detail_widget)
        splitter.setSizes([760, 500])
        main_layout.addWidget(splitter)

        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        self.status_bar.showMessage("Ready")

        self.process_button.clicked.connect(self._process_bills)
        self.retry_button.clicked.connect(self._retry_bills)
        self.refresh_button.clicked.connect(self._queue_and_refresh)
        self.export_button.clicked.connect(self._export_tally)
        self.approve_button.clicked.connect(lambda: self._decide("APPROVED"))
        self.reject_button.clicked.connect(lambda: self._decide("REJECTED"))

    def _period(self) -> str:
        return self.period_input.text().strip() or bill_review.DEFAULT_PERIOD

    def _operator(self) -> str:
        return self.operator_input.text().strip() or "operator"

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
        self.status_bar.showMessage("Error")
        QMessageBox.critical(self, "Raw Bill Processing Error", message)

    def _process_bills(self) -> None:
        def process() -> list[dict[str, str]]:
            intake.sweep_existing_backlog()
            bill_review.queue_processed_bills(self._period())
            return bill_review.pending_bill_rows(self._period())

        self._run_worker("Processing raw bills...", process, self._show_rows)

    def _retry_bills(self) -> None:
        def retry() -> list[dict[str, str]]:
            intake.retry_failed_files()
            bill_review.queue_processed_bills(self._period())
            return bill_review.pending_bill_rows(self._period())

        self._run_worker("Retrying failed bills...", retry, self._show_rows)

    def _queue_and_refresh(self) -> None:
        def queue() -> list[dict[str, str]]:
            bill_review.queue_processed_bills(self._period())
            return bill_review.pending_bill_rows(self._period())

        self._run_worker("Queueing processed bills...", queue, self._show_rows)

    def _export_tally(self) -> None:
        def export() -> list[Path]:
            return tally_export.export_tally_xml(self._period())

        def complete(paths: object) -> None:
            output_paths = cast("list[Path]", paths)
            self._set_busy(False)
            count = len(output_paths)
            self.status_bar.showMessage(f"Exported {count} Tally XML file(s)")
            QMessageBox.information(
                self,
                "Tally Export",
                f"Exported {count} approved-bill XML file(s)." if count else "No approved bills were available.",
            )

        self._run_worker("Exporting approved bills...", export, complete)

    def _decide(self, status: str) -> None:
        row = self._selected_row()
        if row is None:
            QMessageBox.warning(self, "No Bill Selected", "Select a pending bill first.")
            return
        reason = self.rejection_reason.text().strip()
        if status == "REJECTED" and not reason:
            QMessageBox.warning(self, "Rejection Reason Required", "Enter a rejection reason.")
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
                raise RuntimeError("The queued bill could not be found.")
            return bill_review.pending_bill_rows(self._period())

        self._run_worker(f"{status.title()} bill...", decide, self._show_rows)

    def _show_rows(self, result: object) -> None:
        self._set_busy(False)
        self.rows = cast("list[dict[str, str]]", result)
        self.table.setRowCount(0)
        for row_data in self.rows:
            row_index = self.table.rowCount()
            self.table.insertRow(row_index)
            for column, field in enumerate(ROW_FIELDS):
                item = QTableWidgetItem(row_data.get(field, ""))
                item.setData(Qt.ItemDataRole.UserRole, row_data)
                self.table.setItem(row_index, column, item)
        self.table.resizeColumnsToContents()
        self.status_bar.showMessage(f"{len(self.rows)} pending bill(s)")
        if self.rows:
            self.table.selectRow(0)
        else:
            self.details.clear()
            self.preview_label.clear()
            self.preview_label.setText("No pending bills.")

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
            f"Client: {row.get('client_code', '')} / {row.get('client_gstin', '')}",
            f"Invoice: {row.get('invoice_no', '')}",
            f"Date: {row.get('invoice_date', '')}",
            f"Direction: {row.get('supply_direction', '')}",
            f"Party: {row.get('counterparty_name', '')}",
            f"Party GSTIN: {row.get('counterparty_gstin', '')}",
            f"State: {row.get('pos_state_code', '')}",
            f"HSN/SAC: {row.get('hsn_sac', '')}",
            f"Taxable: {row.get('taxable_value', '')}",
            f"CGST: {row.get('cgst', '')}",
            f"SGST: {row.get('sgst', '')}",
            f"IGST: {row.get('igst', '')}",
            f"CESS: {row.get('cess', '')}",
            f"Grand Total: {row.get('grand_total', '')}",
            "",
            "Items:",
            format_items(row.get("items_json", "")),
        ]
        self.details.setPlainText("\n".join(lines))

        path = source_file_path(row.get("period_dir", ""), row.get("source_file", ""))
        preview = _render_preview(path)
        if preview is None:
            self.preview_label.clear()
            self.preview_label.setText(f"Preview unavailable.\n{path}")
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
    app.setApplicationName("Raw Bill Processing")
    app.setStyle("Fusion")
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
