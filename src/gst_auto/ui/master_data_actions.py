"""Master Data menu actions: import clients/vendors from a file and generate fill-in templates."""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFileDialog, QMessageBox

from gst_auto.core import data_paths
from gst_auto.pipeline import master_data, setup_clients
from gst_auto.ui.translations import text

if TYPE_CHECKING:
    from PySide6.QtWidgets import QWidget

    from gst_auto.models import Dataset, ImportResult

MAX_LISTED_SKIPS = 25


def _summary(result: ImportResult, language: str, folders_ready: bool) -> tuple[str, str]:
    lines = [
        text(
            "import_done",
            language,
            added=result.added,
            updated=result.updated,
            unchanged=result.unchanged,
            skipped=len(result.skipped),
        )
    ]
    if result.backup:
        lines.append(text("import_backup", language, path=result.backup))
    if folders_ready:
        lines.append(text("import_folders", language))

    details = ""
    if result.skipped:
        shown = result.skipped[:MAX_LISTED_SKIPS]
        details = text("import_skipped_header", language) + "\n" + "\n".join(
            f"{row}: {reason}" for row, reason in shown
        )
        if len(result.skipped) > len(shown):
            details += f"\n... +{len(result.skipped) - len(shown)}"
    return "\n".join(lines), details


def import_master_data(parent: QWidget, dataset: Dataset, language: str) -> None:
    filename, _ = QFileDialog.getOpenFileName(
        parent,
        text("import_title", language),
        "",
        text("import_file_filter", language),
    )
    if not filename:
        return

    try:
        result = master_data.import_master(dataset, Path(filename))
        # Intake looks for uploads inside each client's folders, so create them for new clients.
        folders_ready = dataset is master_data.CLIENTS and result.changed
        if folders_ready:
            setup_clients.generate_folders()
    except (OSError, ValueError) as exc:
        QMessageBox.critical(parent, text("import_error_title", language), str(exc))
        return

    message, details = _summary(result, language, folders_ready)
    box = QMessageBox(QMessageBox.Icon.Information, text("import_title", language), message, parent=parent)
    if details:
        box.setDetailedText(details)
    box.exec()


def generate_template(parent: QWidget, dataset: Dataset, language: str) -> None:
    default_name = str(data_paths.data_file(f"{dataset.name}_template.xlsx"))
    filename, _ = QFileDialog.getSaveFileName(
        parent,
        text("template_title", language),
        default_name,
        text("template_file_filter", language),
    )
    if not filename:
        return

    try:
        saved = master_data.write_template(dataset, Path(filename))
    except (OSError, ValueError) as exc:
        QMessageBox.critical(parent, text("template_title", language), str(exc))
        return
    QMessageBox.information(
        parent, text("template_title", language), text("template_saved", language, path=saved)
    )


def open_data_folder() -> None:
    data_paths.DATA_DIR.mkdir(parents=True, exist_ok=True)
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(data_paths.DATA_DIR)))
