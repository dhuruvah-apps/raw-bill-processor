"""Self-check of the program: `RawBillProcessor.exe --selftest [report-file]`.

It exercises what the app relies on at runtime, without network access or API keys: opening a PDF and
rendering a page, loading each image format, reading spreadsheets, the Gemini client set-up, the Tally XML
and the main window. The point is the packaged exe: a build that was trimmed too far (a missing Qt plugin, a
module only imported lazily) passes every ordinary test yet fails here. The build script runs this and
refuses to produce an installer from a broken exe.

The exit code is 0 when everything passes. The report goes to `report-file`, or to the console when none is
given (a packaged windowed exe has no console, so pass a file).
"""
from __future__ import annotations

import importlib
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

IMAGE_SUFFIXES = (".png", ".jpg", ".tif", ".webp", ".bmp")  # what the review screen previews
SAMPLE_BILL = {
    "supply_direction": "PURCHASE", "invoice_no": "SELF-1", "invoice_date": "2026-11-07",
    "counterparty_gstin": "27AAPFU0939F1ZV", "counterparty_name": "Selftest Vendor", "pos_state_code": "33",
    "hsn_sac": "998311", "taxable_value": "1000", "cgst": "0", "sgst": "0", "igst": "180", "cess": "0",
    "grand_total": "1180", "source_file": "selftest.png",
    "items_json": '[{"item_description": "Widget", "hsn_sac": "998311", "quantity": 1, "unit": "NOS", '
                  '"rate": 1000, "taxable_value": 1000, "tax_rate": 18}]',
}


def _qt_image_formats(folder: Path) -> None:
    from PIL import Image
    from PySide6.QtGui import QPixmap

    for suffix in IMAGE_SUFFIXES:
        path = folder / f"probe{suffix}"
        Image.new("RGB", (8, 8), "white").save(path)
        if QPixmap(str(path)).isNull():
            raise RuntimeError(f"Qt cannot load {suffix} images (is its image plugin missing?)")


def _pdf(folder: Path) -> None:
    import pymupdf

    from gst_auto.ui.formatting import render_preview

    path = folder / "probe.pdf"
    with pymupdf.open() as document:
        document.new_page().insert_text((72, 72), "Selftest invoice " * 4)
        document.save(str(path))
    with pymupdf.open(path) as document:
        if len(document) != 1 or "Selftest" not in document[0].get_text():
            raise RuntimeError("the PDF text could not be read back")
    if render_preview(path) is None:
        raise RuntimeError("a PDF page could not be rendered")


def _spreadsheets(folder: Path) -> None:
    import pandas as pd

    path = folder / "probe.xlsx"
    pd.DataFrame({"a": [1, 2]}).to_excel(path, index=False)
    if pd.read_excel(path, engine="openpyxl")["a"].tolist() != [1, 2]:
        raise RuntimeError("an Excel file did not read back correctly")
    importlib.import_module("xlrd")  # legacy .xls files


def _gemini_setup() -> None:
    from google import genai
    from google.genai import types

    from gst_auto.pipeline.intake import GST_SCHEMA

    types.GenerateContentConfig(response_mime_type="application/json", response_schema=GST_SCHEMA, temperature=0.0)
    genai.Client(api_key="selftest")  # builds the HTTP client; makes no request
    importlib.import_module("phase")  # the optional Phase secrets client


def _pipeline() -> None:
    import pandas as pd
    from watchdog.observers import Observer

    from gst_auto.models import Bill
    from gst_auto.pipeline import bill_checks, intake
    from gst_auto.pipeline.image_prep import prepare_image
    from gst_auto.pipeline.tally_xml import build_tally_xml

    if intake.parse_mixed_dates(pd.Series(["07-11-2026"]))[0] != "2026-11-07":
        raise RuntimeError("dates were not parsed")
    if "SELF-1" not in build_tally_xml([dict(SAMPLE_BILL)], "Selftest Co"):
        raise RuntimeError("the Tally XML was not produced")
    bill_checks.review_notes(Bill.from_row({**SAMPLE_BILL, "return_period": "11-2026"}))
    from PIL import Image

    prepare_image(Image.new("RGB", (300, 400), "white"))
    Observer()


def _main_window() -> None:
    from PySide6.QtWidgets import QApplication

    from gst_auto.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    window.show()
    app.processEvents()
    window.close()


def run(report: Path | None = None) -> int:
    """Run every check. Returns 0 when all pass, 1 otherwise, and writes a report."""
    lines: list[str] = []
    failed = 0
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="rbp-selftest-") as temp:
        folder = Path(temp)
        checks: list[tuple[str, Callable[[], None]]] = [
            ("main window", _main_window),  # first: creates the QApplication the Qt checks need
            ("image formats", lambda: _qt_image_formats(folder)),
            ("pdf", lambda: _pdf(folder)),
            ("spreadsheets", lambda: _spreadsheets(folder)),
            ("gemini client", _gemini_setup),
            ("pipeline", _pipeline),
        ]
        for name, check in checks:
            begun = time.perf_counter()
            try:
                check()
            except Exception:
                failed += 1
                lines.append(f"FAIL {name}\n{traceback.format_exc()}")
            else:
                lines.append(f"ok   {name} ({time.perf_counter() - begun:.1f}s)")
    lines.append(f"{'FAILED' if failed else 'PASSED'}: {len(checks) - failed}/{len(checks)} checks "
                 f"in {time.perf_counter() - started:.1f}s")
    text = "\n".join(lines) + "\n"
    if report is None:
        print(text)
    else:
        report.write_text(text, encoding="utf-8")
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    """`poetry run selftest [report-file]`: the same checks the build runs on the packaged exe."""
    args = sys.argv[1:] if argv is None else argv
    return run(Path(args[0]) if args else None)


if __name__ == "__main__":
    sys.exit(main())
