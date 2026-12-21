"""PySide6 desktop GUI entry point for raw bill processing and operator review."""
from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from gst_auto.core.bootstrap import ensure_workspace_files
from gst_auto.core.log_config import setup_logging
from gst_auto.core.secrets import load_secrets_if_available
from gst_auto.ui.main_window import MainWindow


def main(argv: list[str] | None = None) -> int:
    ensure_workspace_files()
    setup_logging()
    load_secrets_if_available()
    app = QApplication(sys.argv if argv is None else argv)
    app.setOrganizationName("Dhuruvah Apps")
    app.setApplicationName("Raw Bill Processing")
    app.setStyle("Fusion")
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
