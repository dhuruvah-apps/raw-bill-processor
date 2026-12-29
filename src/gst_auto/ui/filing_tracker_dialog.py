"""Filing tracker and notices: which returns are due or late, who filed what, and the GST notices that need a reply.

The returns tab lists the period's returns for every client with their due date and status, and records the ARN
once a return is filed. The notices tab keeps the portal notices (ASMT-10, DRC-01 and the like) with their reply
deadline, records the reply, and emails the partners about the urgent ones after the operator confirms.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QDate, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from gst_auto.core import app_settings
from gst_auto.models import ClientChoice, FilingRow, NewNotice, NoticeRow, TrackerSnapshot
from gst_auto.pipeline import filing_tracker_and_audit as tracker
from gst_auto.ui.desktop import open_path
from gst_auto.ui.tones import ATTENTION, OVERDUE_COLOR, shade
from gst_auto.ui.translations import text

if TYPE_CHECKING:
    from collections.abc import Callable

RETURN_COLUMNS = ("client", "ft_return", "ft_due", "ft_status", "ft_arn", "ft_filed_on", "ft_late_fee")
NOTICE_COLUMNS = ("client", "ft_form", "ft_reference", "ft_reply_due", "ft_status", "ft_demand", "ft_reply_arn")
RETURN_NAMES = {"GSTR1": "GSTR-1", "GSTR3B": "GSTR-3B", "IFF": "IFF", "PMT06": "PMT-06"}
FILING_STATUS_KEYS = {
    "PENDING": "ft_st_pending",
    "OVERDUE": "ft_st_overdue",
    "FILED_ON_TIME": "ft_st_on_time",
    "FILED_LATE": "ft_st_late",
    "READY_CLIENT_APPROVED": "ft_st_ready",
    "READY_SNAPSHOT_FROZEN": "ft_st_ready",
    "OPTIONAL": "ft_st_optional",
    "PAY_IF_DUE": "ft_st_pay_if_due",
}
DATE_FORMAT = "yyyy-MM-dd"


def urgent_days() -> int:
    """A notice is urgent when its reply is due within this many days (Settings > Timing)."""
    return app_settings.integer("notice_urgent_days")


def notice_status_text(notice: NoticeRow, language: str) -> str:
    if not notice.is_open:
        return text("ft_n_replied", language)
    if notice.days_remaining < 0:
        return text("ft_n_overdue", language, days=abs(notice.days_remaining))
    key = "ft_n_urgent" if notice.days_remaining <= urgent_days() else "ft_n_open"
    return text(key, language, days=notice.days_remaining)


def _date_edit(initial: str = "", *, latest_today: bool = True) -> QDateEdit:
    edit = QDateEdit()
    edit.setCalendarPopup(True)
    edit.setDisplayFormat(DATE_FORMAT)
    if latest_today:
        edit.setMaximumDate(QDate.currentDate())  # a filing or reply cannot be dated in the future
    parsed = QDate.fromString(initial, DATE_FORMAT)
    edit.setDate(parsed if parsed.isValid() else QDate.currentDate())
    return edit


class ArnDialog(QDialog):
    """Asks for an acknowledgement number and the date it was filed. Used for a return and for a notice reply."""

    def __init__(
        self, title: str, heading: str, date_label: str, language: str, parent: QWidget | None = None,
        *, arn: str = "", filed: str = "",
    ) -> None:
        super().__init__(parent)
        self.language = language
        self.setWindowTitle(title)
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)
        intro = QLabel(heading)
        intro.setWordWrap(True)
        layout.addWidget(intro)
        form = QFormLayout()
        self.arn_input = QLineEdit(arn)
        self.date_input = _date_edit(filed)
        form.addRow(text("ft_arn_label", language), self.arn_input)
        form.addRow(date_label, self.date_input)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(text("save", language))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(text("cancel", language))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self) -> tuple[str, str]:
        """The ARN (cleaned) and the date as YYYY-MM-DD."""
        return tracker.clean_arn(self.arn_input.text()), self.date_input.date().toString(DATE_FORMAT)

    def accept(self) -> None:
        try:
            tracker.clean_arn(self.arn_input.text())
        except ValueError as exc:
            QMessageBox.warning(self, self.windowTitle(), str(exc))
            return
        super().accept()


class NoticeDialog(QDialog):
    """Form for a notice received on the GST portal."""

    def __init__(self, clients: list[ClientChoice], language: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.language = language
        self.clients = clients
        self.setWindowTitle(text("ft_notice_title", language))
        self.setMinimumWidth(520)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.client_combo = QComboBox()
        for choice in clients:
            self.client_combo.addItem(f"{choice.code} - {choice.name}", choice.gstin)
        self.form_combo = QComboBox()
        self.form_combo.setEditable(True)
        self.form_combo.addItems(list(tracker.notice_sla_days()))
        self.reference_input = QLineEdit()
        self.issue_input = _date_edit()
        self.standard_due = QCheckBox(text("ft_notice_standard", language))
        self.standard_due.setChecked(True)
        self.due_input = _date_edit(latest_today=False)
        self.due_input.setDate(QDate.currentDate().addDays(30))
        self.due_input.setEnabled(False)
        self.standard_due.toggled.connect(lambda standard: self.due_input.setEnabled(not standard))
        self.demand_input = QLineEdit()
        self.section_input = QLineEdit()
        self.remarks_input = QLineEdit()
        form.addRow(text("ft_notice_client", language), self.client_combo)
        form.addRow(text("ft_notice_form", language), self.form_combo)
        form.addRow(text("ft_notice_ref", language), self.reference_input)
        form.addRow(text("ft_notice_issued", language), self.issue_input)
        form.addRow("", self.standard_due)
        form.addRow(text("ft_notice_due", language), self.due_input)
        form.addRow(text("ft_notice_demand", language), self.demand_input)
        form.addRow(text("ft_notice_section", language), self.section_input)
        form.addRow(text("ft_notice_remarks", language), self.remarks_input)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(text("save", language))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(text("cancel", language))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _demand(self) -> float:
        raw = self.demand_input.text().replace(",", "").strip()
        if not raw:
            return 0.0
        try:
            amount = float(raw)
        except ValueError:
            raise ValueError(text("ft_bad_amount", self.language)) from None
        if amount < 0 or amount != amount:
            raise ValueError(text("ft_bad_amount", self.language))
        return amount

    def notice(self) -> NewNotice:
        """The notice as typed. Raises ValueError (with a message for the operator) when it is not acceptable."""
        reference = self.reference_input.text().strip()
        if not reference:
            raise ValueError(text("ft_need_ref", self.language))
        gstin = self.client_combo.currentData()
        return NewNotice(
            gstin=str(gstin), form_type=self.form_combo.currentText().strip().upper(), ref_id=reference,
            issue_date=self.issue_input.date().toString(DATE_FORMAT),
            due_date="" if self.standard_due.isChecked() else self.due_input.date().toString(DATE_FORMAT),
            demand=self._demand(), section=self.section_input.text().strip(), remarks=self.remarks_input.text().strip(),
        )

    def accept(self) -> None:
        try:
            self.notice()
        except ValueError as exc:
            QMessageBox.warning(self, self.windowTitle(), str(exc))
            return
        super().accept()


class FilingTrackerDialog(QDialog):
    """The period's returns and the year's notices. `reload` gives a fresh snapshot after each change."""

    def __init__(
        self,
        snapshot: TrackerSnapshot,
        language: str,
        can_email: bool,
        reload: Callable[[], TrackerSnapshot],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.snapshot = snapshot
        self.language = language
        self.can_email = can_email
        self._reload_snapshot = reload
        self.setWindowTitle(text("ft_title", language, period=snapshot.period, fy=snapshot.fy))
        self.resize(1120, 540)

        layout = QVBoxLayout(self)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)

        self.tabs = QTabWidget()
        self.returns_table = self._table(RETURN_COLUMNS)
        self.notices_table = self._table(NOTICE_COLUMNS)
        self.tabs.addTab(self._tab(self.returns_table, self._return_buttons()), text("ft_tab_returns", language))
        self.tabs.addTab(self._tab(self.notices_table, self._notice_buttons()), text("ft_tab_notices", language))
        layout.addWidget(self.tabs, 1)

        footer = QHBoxLayout()
        folder = QPushButton(text("ft_open_folder", language))
        folder.clicked.connect(self._open_folder)
        close = QPushButton(text("close", language))
        close.clicked.connect(self.accept)
        footer.addWidget(folder)
        footer.addStretch()
        footer.addWidget(close)
        layout.addLayout(footer)
        self._fill()

    # ----- building -----
    def _table(self, columns: tuple[str, ...]) -> QTableWidget:
        table = QTableWidget(0, len(columns))
        table.setHorizontalHeaderLabels([text(key, self.language) for key in columns])
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        table.horizontalHeader().setStretchLastSection(True)
        return table

    def _tab(self, table: QTableWidget, buttons: list[QPushButton]) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.addWidget(table, 1)
        row = QHBoxLayout()
        for button in buttons:
            row.addWidget(button)
        row.addStretch()
        layout.addLayout(row)
        return tab

    def _button(self, key: str, handler: Callable[[], None]) -> QPushButton:
        button = QPushButton(text(key, self.language))
        button.clicked.connect(handler)
        return button

    def _return_buttons(self) -> list[QPushButton]:
        self.record_filing_button = self._button("ft_record_filing", self._record_filing)
        return [self.record_filing_button]

    def _notice_buttons(self) -> list[QPushButton]:
        self.add_notice_button = self._button("ft_add_notice", self._add_notice)
        self.record_reply_button = self._button("ft_record_reply", self._record_reply)
        self.alerts_button = self._button("ft_email_alerts", self._email_alerts)
        return [self.add_notice_button, self.record_reply_button, self.alerts_button]

    # ----- showing -----
    def _put(self, table: QTableWidget, rows: list[list[str]], colors: list[str | None]) -> None:
        table.setRowCount(len(rows))
        for row, (cells, color) in enumerate(zip(rows, colors, strict=True)):
            for column, value in enumerate(cells):
                item = QTableWidgetItem(value)
                if color:
                    shade(item, color)
                table.setItem(row, column, item)
        table.resizeColumnsToContents()

    def _fill(self) -> None:
        snapshot, language = self.snapshot, self.language
        filings, notices = snapshot.filings, snapshot.notices
        self._put(
            self.returns_table,
            [
                [
                    f"{f.client_code} - {f.legal_name}", RETURN_NAMES.get(f.return_type, f.return_type), f.due_date,
                    text(FILING_STATUS_KEYS[f.status], language) if f.status in FILING_STATUS_KEYS else f.status,
                    f.arn, f.filed_date, f"{f.late_fee:,.2f}",
                ]
                for f in filings
            ],
            [OVERDUE_COLOR if f.status == "OVERDUE" else None for f in filings],
        )
        late_column = RETURN_COLUMNS.index("ft_late_fee")
        header = self.returns_table.horizontalHeaderItem(late_column)
        if header is not None:
            header.setToolTip(text("ft_late_fee_tip", language))
        for row, f in enumerate(filings):
            cell = self.returns_table.item(row, late_column)
            if cell is not None and f.return_type == "GSTR1":
                cell.setToolTip(text("ft_late_fee_gstr1_tip", language))
        self._put(
            self.notices_table,
            [
                [
                    f"{n.client_code} - {n.legal_name}", n.form_type, n.ref_id, n.reply_due, notice_status_text(n, language),
                    f"{n.demand:,.2f}", n.reply_arn,
                ]
                for n in notices
            ],
            [
                None if not n.is_open else OVERDUE_COLOR if n.days_remaining < 0 else ATTENTION if n.days_remaining <= urgent_days() else None
                for n in notices
            ],
        )
        open_notices = [n for n in notices if n.is_open]
        to_file = [f for f in filings if tracker.is_unfiled(f.status)]
        self.summary.setText(text(
            "ft_summary", language, pending=len(to_file), overdue=sum(f.status == "OVERDUE" for f in filings),
            open=len(open_notices), urgent=sum(n.days_remaining <= urgent_days() for n in open_notices),
        ))
        self.record_reply_button.setEnabled(bool(open_notices))
        self.alerts_button.setEnabled(bool(open_notices))

    def _refresh(self) -> bool:
        """Read the registers again after a change. False (after telling the operator) when that failed."""
        try:
            self.snapshot = self._reload_snapshot()
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, self.windowTitle(), str(exc))
            return False
        returns_row, notices_row = self.returns_table.currentRow(), self.notices_table.currentRow()
        self._fill()
        for table, row in ((self.returns_table, returns_row), (self.notices_table, notices_row)):
            if 0 <= row < table.rowCount():
                table.selectRow(row)
        return True

    def _apply(self, action: Callable[[], object]) -> bool:
        """Make a change to the registers and show the result. False when it was refused."""
        try:
            action()
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, self.windowTitle(), str(exc))
            return False
        return self._refresh()

    # ----- returns -----
    def _selected_filing(self) -> FilingRow | None:
        row = self.returns_table.currentRow()
        if 0 <= row < len(self.snapshot.filings):
            return self.snapshot.filings[row]
        QMessageBox.information(self, self.windowTitle(), text("ft_select_return", self.language))
        return None

    def _record_filing(self) -> None:
        filing = self._selected_filing()
        if filing is None:
            return
        heading = text(
            "ft_filing_heading", self.language, client=f"{filing.client_code} - {filing.legal_name}",
            kind=RETURN_NAMES.get(filing.return_type, filing.return_type), period=filing.period,
        )
        dialog = ArnDialog(
            text("ft_filing_title", self.language), heading, text("ft_filed_date", self.language), self.language, self,
            arn=filing.arn, filed=filing.filed_date,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        arn, filed = dialog.values()
        self._apply(lambda: tracker.log_arn_entry(filing.gstin, filing.period, filing.return_type, arn, filed))

    # ----- notices -----
    def _selected_notice(self) -> NoticeRow | None:
        row = self.notices_table.currentRow()
        if 0 <= row < len(self.snapshot.notices):
            return self.snapshot.notices[row]
        QMessageBox.information(self, self.windowTitle(), text("ft_select_notice", self.language))
        return None

    def _add_notice(self) -> None:
        dialog = NoticeDialog(self.snapshot.clients, self.language, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        notice = dialog.notice()
        if any(existing.ref_id.upper() == notice.ref_id.upper() for existing in self.snapshot.notices):
            question = text("ft_replace_notice", self.language, ref=notice.ref_id)
            if QMessageBox.question(self, text("ft_notice_title", self.language), question) != QMessageBox.StandardButton.Yes:
                return
        added = self._apply(lambda: tracker.log_portal_notice(
            notice.gstin, notice.form_type, notice.ref_id, notice.issue_date, demand_rs=notice.demand,
            due_date_str=notice.due_date, section_invoked=notice.section, remarks=notice.remarks, fy=self.snapshot.fy,
        ))
        if added:
            self.tabs.setCurrentIndex(1)

    def _record_reply(self) -> None:
        notice = self._selected_notice()
        if notice is None:
            return
        if not notice.is_open:
            QMessageBox.information(self, self.windowTitle(), text("ft_notice_closed", self.language))
            return
        heading = text("ft_reply_heading", self.language, ref=notice.ref_id, client=f"{notice.client_code} - {notice.legal_name}")
        dialog = ArnDialog(text("ft_reply_title", self.language), heading, text("ft_reply_date", self.language), self.language, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        arn, replied = dialog.values()
        self._apply(lambda: tracker.log_notice_reply(notice.ref_id, arn, replied, fy=self.snapshot.fy))

    def _email_alerts(self) -> None:
        title = text("ft_alerts_title", self.language)
        if not self.can_email:
            QMessageBox.warning(self, title, text("needs_gmail", self.language))
            return
        recipients = tracker.alert_recipients()
        if not recipients:
            QMessageBox.information(self, title, text("ft_alerts_none_recipient", self.language))
            return
        try:
            alerts = tracker.notice_alerts(self.snapshot.fy)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, title, str(exc))
            return
        if not alerts:
            QMessageBox.information(self, title, text("ft_alerts_none", self.language))
            return

        question = text("ft_alerts_confirm", self.language, count=len(alerts), recipients=", ".join(recipients))
        box = QMessageBox(
            QMessageBox.Icon.Question, title, question, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, self
        )
        box.setDetailedText("\n".join(f"[{a.tier}] {a.client_code} - {a.form_type} {a.ref_id} ({a.reply_due})" for a in alerts))
        if box.exec() != QMessageBox.StandardButton.Yes:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)  # sending takes a few seconds
        try:
            sent = tracker.email_notice_alerts(self.snapshot.fy)
        except (RuntimeError, OSError, ValueError) as exc:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, title, str(exc))
            return
        QApplication.restoreOverrideCursor()
        QMessageBox.information(self, title, text("ft_alerts_sent", self.language, count=sent))

    def _open_folder(self) -> None:
        folder = self.snapshot.registers_folder
        if not open_path(folder):
            QMessageBox.warning(self, self.windowTitle(), text("open_failed", self.language, path=folder))
