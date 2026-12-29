"""First-run setup: create the folders and files the app needs when they are missing.

Existing files are never overwritten, so operator data and secrets are always preserved.
"""
from __future__ import annotations

import sys
from pathlib import Path

from gst_auto.core import hsn_rules, workspace

CLIENT_MASTER_HEADER = "client_code,legal_name,gstin,filing_frequency,client_email,client_whatsapp,turnover_band"
VENDOR_MASTER_HEADER = "supplier_gstin,supplier_name,supplier_email"

ENV_TEMPLATE = """\
# Raw Bill Processor settings. Remove the leading '#' and fill in each value you use.
# GEMINI_API_KEY=
# GMAIL_SENDER=
# GMAIL_APP_PASSWORD=
# PARTNER_ALERT_EMAILS=
# GST_AUTO_LANGUAGE=en
# GST_AUTO_THEME=system
"""

FALLBACK_LICENSE = """\
Raw Bill Processor
Copyright ©️ Dhuruvah Apps 2026

Licensed under the Apache License, Version 2.0 (the "License"); you may not use this
software except in compliance with the License. You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software distributed under the
License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND,
either express or implied.
"""


def _license_text() -> str:
    # PyInstaller unpacks bundled data under sys._MEIPASS; a source checkout keeps LICENSE at the repo root.
    candidates = [Path(__file__).resolve().parents[3] / "LICENSE"]
    bundle_dir = getattr(sys, "_MEIPASS", None)
    if bundle_dir:
        candidates.insert(0, Path(bundle_dir) / "LICENSE")
    for candidate in candidates:
        if candidate.is_file():
            return candidate.read_text(encoding="utf-8")
    return FALLBACK_LICENSE


def _write_if_missing(path: Path, content: str) -> bool:
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")
    return True


def ensure_workspace_files() -> list[Path]:
    """Create any missing workspace folders and starter files. Returns the paths created."""
    created: list[Path] = []
    for directory in (
        workspace.CLIENTS_DIR,
        workspace.DATA_DIR,
        workspace.REPORTS_ROOT,
        workspace.LOG_ROOT,
    ):
        if not directory.exists():
            directory.mkdir(parents=True, exist_ok=True)
            created.append(directory)

    starter_files = (
        (workspace.DATA_DIR / "client_master.csv", CLIENT_MASTER_HEADER + "\n"),
        (workspace.DATA_DIR / "vendor_master.csv", VENDOR_MASTER_HEADER + "\n"),
        (workspace.DATA_DIR / "hsn_eight_digit_prefixes.csv", hsn_rules.EIGHT_DIGIT_HEADER + "\n"),
        (workspace.ENV_FILE, ENV_TEMPLATE),
        (workspace.WORKSPACE / "LICENSE.txt", _license_text()),
    )
    for path, content in starter_files:
        if _write_if_missing(path, content):
            created.append(path)
    return created
