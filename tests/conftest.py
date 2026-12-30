"""Shared fixtures: run any pipeline module against a throw-away workspace.

Modules bind paths (BASE_DIR, MASTER_CSV, ...) at import time, so the `workspace` fixture patches
those attributes on each module you pass to `workspace.bind(module)` and also redirects the shared
data/reports/logs locations used by gst_auto.core.
"""
import logging
from collections.abc import Iterator
from pathlib import Path

import pytest

from gst_auto.core import app_settings, data_paths, log_config, report_paths
from tests.sample_clients import DEMO_CLIENT, Workspace


@pytest.fixture(autouse=True)
def program_steps_are_logged() -> Iterator[None]:
    """The program's INFO messages (what a run reports as it goes) reach `caplog`, as they reach the console."""
    logger = logging.getLogger(log_config.APP_LOGGER)
    before = logger.level
    logger.setLevel(logging.INFO)
    yield
    logger.setLevel(before)


@pytest.fixture(autouse=True)
def two_factor_is_not_required(monkeypatch: pytest.MonkeyPatch) -> None:
    """The API requires two-factor sign-in from admins by default; most tests sign in as one without it. The tests of
    that rule set the variable themselves."""
    monkeypatch.setenv("GST_AUTO_API_REQUIRE_TOTP", "off")


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Every test reads its own settings file, never the one in the real data folder. Screens that start with the
    default period get 11-2026, as the tests were written for."""
    path = tmp_path_factory.mktemp("settings") / "app_settings.json"
    path.write_text('{"default_period": "11-2026"}', encoding="utf-8")
    monkeypatch.setattr(app_settings, "SETTINGS_FILE", path)
    return path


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
