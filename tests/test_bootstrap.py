from pathlib import Path

import pytest

from gst_auto.core import bootstrap, workspace


@pytest.fixture
def empty_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(workspace, "WORKSPACE", tmp_path)
    monkeypatch.setattr(workspace, "CLIENTS_DIR", tmp_path / "GST_Clients")
    monkeypatch.setattr(workspace, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(workspace, "REPORTS_ROOT", tmp_path / "reports")
    monkeypatch.setattr(workspace, "LOG_ROOT", tmp_path / "logs")
    monkeypatch.setattr(workspace, "ENV_FILE", tmp_path / ".env")
    return tmp_path


def test_creates_missing_folders_and_starter_files(empty_workspace: Path) -> None:
    bootstrap.ensure_workspace_files()

    master = (empty_workspace / "data" / "client_master.csv").read_text(encoding="utf-8")
    assert master.strip() == bootstrap.CLIENT_MASTER_HEADER
    assert (empty_workspace / "data" / "vendor_master.csv").is_file()
    assert (empty_workspace / "GST_Clients").is_dir()
    assert (empty_workspace / ".env").is_file()
    assert "Apache License" in (empty_workspace / "LICENSE.txt").read_text(encoding="utf-8")


def test_never_overwrites_existing_files(empty_workspace: Path) -> None:
    (empty_workspace / "data").mkdir()
    master = empty_workspace / "data" / "client_master.csv"
    master.write_text("client_code\nC1\n", encoding="utf-8")
    env_file = empty_workspace / ".env"
    env_file.write_text("GEMINI_API_KEY=secret\n", encoding="utf-8")

    created = bootstrap.ensure_workspace_files()

    assert master.read_text(encoding="utf-8") == "client_code\nC1\n"
    assert env_file.read_text(encoding="utf-8") == "GEMINI_API_KEY=secret\n"
    assert master not in created
    assert env_file not in created
    assert bootstrap.ensure_workspace_files() == []
