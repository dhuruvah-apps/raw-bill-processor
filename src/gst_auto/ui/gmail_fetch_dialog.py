"""What came of fetching bills from Gmail, with a way straight on to processing them."""
from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget

from gst_auto.ui.translations import text

if TYPE_CHECKING:
    from gst_auto.notify.fetch_gmail_attachments import FetchResult


class GmailFetchResultDialog(QDialog):
    """`process_requested` asks the caller to process the raw bills now (it needs the Gemini settings)."""

    def __init__(self, result: FetchResult, language: str, can_process: bool, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.fetched = result
        self.process_requested = False
        self.setWindowTitle(text("gm_title", language))
        self.resize(640, 360)

        lines: list[str] = []
        if result.saved_files:
            lines.append(text(
                "gm_saved", language, files=result.saved_files, clients=len(result.clients), names=", ".join(result.clients)
            ))
            lines.append(text("gm_next", language))
        else:
            lines.append(text("gm_none", language))
        if result.approvals:
            lines.append(text("gm_approvals", language, count=result.approvals))

        layout = QVBoxLayout(self)
        self.summary = QLabel("\n\n".join(lines))
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)

        self.unmatched = QPlainTextEdit()
        self.unmatched.setReadOnly(True)
        if result.unmatched:
            layout.addWidget(QLabel(text("gm_unmatched", language, count=len(result.unmatched))))
            self.unmatched.setPlainText("\n".join(
                f"{mail.sender} - {mail.subject} ({mail.attachments})" for mail in result.unmatched
            ))
            layout.addWidget(self.unmatched, 1)
        else:
            self.unmatched.hide()
            layout.addStretch()

        buttons = QHBoxLayout()
        self.process_button = QPushButton(text("gm_process_now", language))
        self.process_button.setEnabled(can_process)
        self.process_button.setVisible(result.saved_files > 0)
        self.process_button.clicked.connect(self._process)
        close = QPushButton(text("close", language))
        close.clicked.connect(self.accept)
        buttons.addWidget(self.process_button)
        buttons.addStretch()
        buttons.addWidget(close)
        layout.addLayout(buttons)

    def _process(self) -> None:
        self.process_requested = True
        self.accept()
