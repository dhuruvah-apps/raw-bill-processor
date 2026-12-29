"""Prepare GSTR-1: every client's return for the period, ready to freeze, frozen, blocked, or needing a nil return.

Only approved bills are used. Freezing saves the JSON file and an Excel copy for review, with a fingerprint of the
bills it was built from, so a later change is noticed. Nothing is frozen without the operator confirming that the
period has none of the supplies this tool cannot include.
"""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from gst_auto.pipeline import gstr1_builder
from gst_auto.ui.desktop import open_path
from gst_auto.ui.tones import ATTENTION, OVERDUE_COLOR, notice_style, shade
from gst_auto.ui.translations import text

if TYPE_CHECKING:
    from collections.abc import Callable

    from gst_auto.models import Gstr1Client, Gstr1Overview

COLUMNS = (
    "client", "ft_status", "g1_version", "g1_bills", "g1_taxable", "g1_tax", "g1_held", "g1_errors", "g1_waiting",
    "g1_next",
)
STATUS_COLUMN = 1
STATUS_COLORS = {
    gstr1_builder.BLOCKED: OVERDUE_COLOR,
    gstr1_builder.CHANGED: ATTENTION,
    gstr1_builder.NO_SALES: ATTENTION,
}
FREEZABLE = {gstr1_builder.READY, gstr1_builder.CHANGED}
MAX_NUMBERS_SHOWN = 10  # missing document numbers listed per series


def version_text(client: Gstr1Client, language: str) -> str:
    if not client.version:
        return text("g1_none_frozen", language)
    label = text("g1_version_text", language, version=client.version, when=client.frozen_at[:16])
    if client.status == gstr1_builder.FROZEN and client.nil_return:
        label += f" - {text('g1_nil_tag', language)}"
    return label


def next_step_text(client: Gstr1Client, language: str) -> str:
    if client.status != gstr1_builder.BLOCKED:
        if client.gaps and client.status in FREEZABLE:
            missing = sum(len(gap.missing) for gap in client.gaps)
            return text("g1_next_gaps", language, count=missing)
        return text(f"g1_next_{client.status}", language)
    reasons = []
    if client.held:
        reasons.append(text("g1_block_held", language, count=client.held))
    if client.flagged:
        reasons.append(text("g1_block_errors", language, count=client.flagged))
    if client.unplaced_notes:
        reasons.append(text("g1_block_notes", language, count=len(client.unplaced_notes)))
    elif client.problem:
        reasons.append(text("g1_block_file", language, reason=client.problem))
    if client.band_missing:
        reasons.append(text("g1_block_band", language))
    if client.iff_missing:
        reasons.append(text("g1_block_iff", language, months=", ".join(client.iff_missing)))
    return "; ".join(reasons)


def row_cells(client: Gstr1Client, language: str) -> list[str]:
    return [
        f"{client.code} - {client.name}",
        text(f"g1_st_{client.status}", language),
        version_text(client, language),
        str(client.bills),
        f"{client.taxable:,.2f}",
        f"{client.tax:,.2f}",
        str(client.held),
        str(client.flagged),
        str(client.waiting),
        next_step_text(client, language),
    ]


class Gstr1Dialog(QDialog):
    """`refresh` checks the approved bills again and reads the state; `prepare(freeze, nil, gaps)` freezes the clients
    with the given codes (`gaps`: those whose missing document numbers the operator confirmed as cancelled) and
    returns the new state; `answer(client code, answers)` records the operator's answers about notes to unregistered
    buyers (see ``note_origin``) and returns the new state. All may take a few seconds."""

    def __init__(
        self,
        overview: Gstr1Overview,
        language: str,
        refresh: Callable[[], Gstr1Overview],
        prepare: Callable[[list[str], list[str], list[str]], Gstr1Overview],
        parent: QWidget | None = None,
        *,
        answer: Callable[[str, dict[tuple[str, str], str]], Gstr1Overview] | None = None,
        import_iff: Callable[[str, Path], Gstr1Overview] | None = None,
    ) -> None:
        super().__init__(parent)
        self.overview = overview
        self.language = language
        self._refresh_overview = refresh
        self._prepare = prepare
        self._answer = answer
        self._import_iff_file = import_iff
        self.setWindowTitle(text("g1_title", language, period=overview.period, fy=overview.fy))
        self.resize(1280, 560)

        layout = QVBoxLayout(self)
        self.notice = QLabel(text("g1_notice", language))
        self.notice.setWordWrap(True)
        self.notice.setStyleSheet(notice_style())
        layout.addWidget(self.notice)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        hint = QLabel(text("g1_hint", language))
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels([text(key, language) for key in COLUMNS])
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table, 1)

        buttons = QHBoxLayout()
        self.freeze_button = self._button("g1_freeze", self._freeze_selected)
        self.freeze_ready_button = self._button("g1_freeze_ready", self._freeze_ready)
        self.nil_button = self._button("g1_nil_button", self._create_nil)
        self.notes_button = self._button("g1_answer_notes", self._answer_notes)
        self.iff_button = self._button("g1_import_iff", self._import_iff)
        self.review_button = self._button("g1_open_review", self._open_review)
        self.folder_button = self._button("g1_open_folder", self._open_folder)
        self.refresh_button = self._button("g1_refresh", self._refresh)
        close = self._button("close", self.accept)
        for button in (
            self.freeze_button, self.freeze_ready_button, self.nil_button, self.notes_button, self.iff_button,
            self.review_button, self.folder_button, self.refresh_button,
        ):
            buttons.addWidget(button)
        buttons.addStretch()
        buttons.addWidget(close)
        layout.addLayout(buttons)
        self._fill()

    def _button(self, key: str, handler: Callable[[], None]) -> QPushButton:
        button = QPushButton(text(key, self.language))
        button.clicked.connect(handler)
        return button

    # ----- showing -----
    def _fill(self) -> None:
        overview, language = self.overview, self.language
        self.table.setRowCount(len(overview.clients))
        for row, client in enumerate(overview.clients):
            for column, value in enumerate(row_cells(client, language)):
                item = QTableWidgetItem(value)
                if column == STATUS_COLUMN and client.status in STATUS_COLORS:
                    shade(item, STATUS_COLORS[client.status])
                if column == len(COLUMNS) - 1:
                    item.setToolTip(value)
                self.table.setItem(row, column, item)
        self.table.resizeColumnsToContents()
        if overview.clients:
            self.summary.setText(text(
                "g1_summary", language, ready=overview.count(gstr1_builder.READY),
                frozen=overview.count(gstr1_builder.FROZEN), changed=overview.count(gstr1_builder.CHANGED),
                blocked=overview.count(gstr1_builder.BLOCKED), nosales=overview.count(gstr1_builder.NO_SALES),
            ))
        else:
            self.summary.setText(text("us_none", language))
        self.freeze_ready_button.setEnabled(bool(overview.count(gstr1_builder.READY)))
        self.notes_button.setEnabled(any(client.unplaced_notes for client in overview.clients) and self._answer is not None)
        self.iff_button.setEnabled(
            any(client.months for client in overview.clients) and self._import_iff_file is not None
        )  # only a quarterly filer in a quarter-end month has an IFF to import
        for button in (self.freeze_button, self.nil_button, self.review_button, self.folder_button):
            button.setEnabled(bool(overview.clients))

    def _selected(self) -> Gstr1Client | None:
        row = self.table.currentRow()
        if 0 <= row < len(self.overview.clients):
            return self.overview.clients[row]
        QMessageBox.information(self, self.windowTitle(), text("po_select_client", self.language))
        return None

    def _run(self, action: Callable[[], Gstr1Overview]) -> bool:
        """Run a slow step with a wait cursor and show the new state. False (after telling the operator) on failure."""
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self.overview = action()
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, self.windowTitle(), str(exc))
            return False
        finally:
            QApplication.restoreOverrideCursor()
        self._fill()
        return True

    # ----- actions -----
    def _refresh(self) -> None:
        self._run(self._refresh_overview)

    def _freeze_selected(self) -> None:
        client = self._selected()
        if client is None:
            return
        if client.status not in FREEZABLE:
            QMessageBox.information(self, self.windowTitle(), text("g1_cannot_freeze", self.language))
            return
        self._freeze([client])

    def _freeze_ready(self) -> None:
        ready = [client for client in self.overview.clients if client.status == gstr1_builder.READY]
        if ready:
            self._freeze(ready)

    def _confirmed(self, clients: list[Gstr1Client]) -> bool:
        """Ask the operator to confirm that none of the unsupported supplies apply. They must tick the box."""
        language, period = self.language, self.overview.period
        lines = "\n".join(
            text("g1_client_line", language, client=f"{c.code} - {c.name}", taxable=f"{c.taxable:,.2f}", waiting=c.waiting)
            + (f" {text('g1_earlier_note', language, count=c.earlier_dated)}" if c.earlier_dated else "")
            + (f" {text('g1_iff_note', language, count=c.iff_excluded)}" if c.iff_excluded else "")
            + (
                f"\n{text('g1_quantity_note', language, numbers=', '.join(c.quantity_check[:MAX_NUMBERS_SHOWN]))}"
                if c.quantity_check else ""
            )
            for c in clients
        )
        box = QMessageBox(
            QMessageBox.Icon.Question, text("g1_confirm_title", language),
            text("g1_confirm_text", language, period=period, clients=lines),
            QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel, self,
        )
        tick = QCheckBox(text("g1_confirm_box", language, period=period))
        box.setCheckBox(tick)
        ok = box.button(QMessageBox.StandardButton.Ok)
        ok.setEnabled(False)
        tick.toggled.connect(ok.setEnabled)
        return box.exec() == QMessageBox.StandardButton.Ok and tick.isChecked()

    def _gaps_confirmed(self, clients: list[Gstr1Client]) -> bool:
        """Ask whether the numbers missing from the document series were cancelled. Declining skips those clients."""
        language = self.language
        lines = []
        for client in clients:
            for gap in client.gaps:
                shown = ", ".join(gap.missing[:MAX_NUMBERS_SHOWN]) + (" ..." if len(gap.missing) > MAX_NUMBERS_SHOWN else "")
                lines.append(text(
                    "g1_gaps_line", language, client=f"{client.code} - {client.name}", first=gap.first, last=gap.last,
                    found=gap.found, count=len(gap.missing), numbers=shown,
                ))
        answer = QMessageBox.question(
            self, text("g1_gaps_title", language), text("g1_gaps_text", language, lines="\n".join(lines)),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _freeze(self, clients: list[Gstr1Client]) -> None:
        if not self._confirmed(clients):
            return
        codes = [client.code for client in clients]
        with_gaps = [client for client in clients if client.gaps]
        gaps = [client.code for client in with_gaps] if with_gaps and self._gaps_confirmed(with_gaps) else []
        before = {client.code: client.version for client in clients}
        if not self._run(lambda: self._prepare(codes, [], gaps)):
            return
        done = [c for c in self.overview.clients if c.code in before and c.status == gstr1_builder.FROZEN and c.version > before[c.code]]
        key = "g1_done" if done else "g1_nothing"
        QMessageBox.information(self, self.windowTitle(), text(key, self.language, count=len(done)))

    def _create_nil(self) -> None:
        client = self._selected()
        if client is None:
            return
        if client.status != gstr1_builder.NO_SALES:
            QMessageBox.information(self, self.windowTitle(), text("g1_cannot_nil", self.language))
            return
        question = text(
            "g1_nil_confirm", self.language, client=f"{client.code} - {client.name}", period=self.overview.period,
            waiting=client.waiting,
        )
        answer = QMessageBox.question(
            self, text("g1_nil_title", self.language), question,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._run(lambda: self._prepare([], [client.code], []))

    def _answer_notes(self) -> None:
        """Ask, note by note, whether the invoice it corrects was above Rs 1,00,000 and to another state (B2CL)."""
        client = self._selected()
        if client is None or self._answer is None:
            return
        if not client.unplaced_notes:
            QMessageBox.information(self, self.windowTitle(), text("g1_no_note_questions", self.language))
            return
        answers: dict[tuple[str, str], str] = {}
        for voucher_type, number in client.unplaced_notes:
            kind = text("g1_note_credit" if voucher_type == "CRN" else "g1_note_debit", self.language)
            reply = QMessageBox.question(
                self, text("g1_note_title", self.language),
                text("g1_note_question", self.language, client=f"{client.code} - {client.name}", kind=kind, number=number),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if reply == QMessageBox.StandardButton.Cancel:
                return  # nothing is saved until every question is answered
            answers[(voucher_type, number)] = "Y" if reply == QMessageBox.StandardButton.Yes else "N"
        answer = self._answer
        self._run(lambda: answer(client.code, answers))

    def _import_iff(self) -> None:
        """Take in the IFF file a quarterly client filed in month 1 or 2 of the quarter, so it is not reported twice."""
        client = self._selected()
        if client is None or self._import_iff_file is None:
            return
        if not client.months:
            QMessageBox.information(self, self.windowTitle(), text("g1_no_iff", self.language))
            return
        name, _ = QFileDialog.getOpenFileName(
            self, text("g1_iff_title", self.language), "", text("g1_iff_filter", self.language)
        )
        if not name:
            return
        import_file = self._import_iff_file
        if self._run(lambda: import_file(client.code, Path(name))):
            QMessageBox.information(self, self.windowTitle(), text("g1_iff_done", self.language, client=client.code))

    def _open_review(self) -> None:
        client = self._selected()
        if client is None:
            return
        if not client.review_file:
            QMessageBox.information(self, self.windowTitle(), text("g1_no_file", self.language))
        elif not open_path(client.folder / client.review_file):
            QMessageBox.warning(self, self.windowTitle(), str(client.folder / client.review_file))

    def _open_folder(self) -> None:
        client = self._selected()
        if client is not None and not open_path(client.folder):
            QMessageBox.warning(self, self.windowTitle(), str(client.folder))
