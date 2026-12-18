"""Location of hand-maintained input/master data (kept out of the project root)."""
from pathlib import Path

from gst_auto.core.workspace import DATA_DIR as DATA_DIR


def data_file(filename: str) -> Path:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    return DATA_DIR / filename
