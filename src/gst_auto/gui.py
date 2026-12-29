"""PySide6 desktop GUI entry point for raw bill processing and operator review."""
from __future__ import annotations

import logging
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication, QMessageBox

from gst_auto import __version__
from gst_auto.core.bootstrap import ensure_workspace_files
from gst_auto.core.log_config import install_exception_hooks, setup_logging
from gst_auto.core.network import force_ipv4
from gst_auto.core.secrets import load_secrets_if_available
from gst_auto.core.workspace import WORKSPACE
from gst_auto.ui.main_window import MainWindow
from gst_auto.ui.theme import apply_theme, configured_theme
from gst_auto.ui.translations import text


def main(argv: list[str] | None = None) -> int:
    args = sys.argv if argv is None else argv
    if "--selftest" in args:  # checks the program itself; touches no workspace files
        from gst_auto.selftest import run

        position = args.index("--selftest") + 1
        return run(Path(args[position]) if position < len(args) else None)

    ensure_workspace_files()
    setup_logging()
    logging.getLogger(__name__).info("Raw Bill Processor %s started | workspace %s", __version__, WORKSPACE)
    force_ipv4()
    load_secrets_if_available()
    app = QApplication(sys.argv if argv is None else argv)
    app.setOrganizationName("Dhuruvah Apps")
    app.setApplicationName("Raw Bill Processing")
    app.setStyle("Fusion")
    apply_theme(configured_theme())
    window = MainWindow()

    def show_error(message: str) -> None:
        QMessageBox.critical(window, text("error_title", window.language), message)

    install_exception_hooks(show_error)
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
