"""Shared fixtures: run any pipeline module against a throw-away workspace.

Modules bind paths (BASE_DIR, MASTER_CSV, ...) at import time, so the `workspace` fixture patches
those attributes on each module you pass to `workspace.bind(module)` and also redirects the shared
data/reports/logs locations used by gst_auto.core.
"""
from pathlib import Path

import pytest

from gst_auto.core import data_paths, log_config, report_paths
from tests.sample_clients import DEMO_CLIENT, Workspace


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Workspace:
    root = tmp_path
    data_dir, clients_dir = root / "data", root / "GST_Clients"
    data_dir.mkdir()
    clients_dir.mkdir()

    monkeypatch.setattr(data_paths, "DATA_DIR", data_dir)
    monkeypatch.setattr(report_paths, "REPORTS_ROOT", root / "reports")
    monkeypatch.setattr(log_config, "LOG_ROOT", root / "logs")

    return Workspace(
        root=root,
        data=data_dir,
        clients=clients_dir,
        reports=root / "reports",
        monkeypatch=monkeypatch,
        client=DEMO_CLIENT,
    )
