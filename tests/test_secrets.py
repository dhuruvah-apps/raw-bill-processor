"""Tests for Phase secret loading."""
from __future__ import annotations

import os
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from phase import GetAllSecretsOptions

from gst_auto.core import secrets

if TYPE_CHECKING:
    from pathlib import Path


def test_load_phase_secrets_fetches_missing_values(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "PHASE_TOKEN=pss_user:v1:test\n"
        "PHASE_APP_NAME=RawBillProcessor\n"
        "PHASE_ENV_NAME=Development\n"
        "GEMINI_API_KEY=\n",
        encoding="utf-8",
    )
    seen: dict[str, object] = {}

    class FakePhase:
        def __init__(self, *, init: bool, pss: str, host: str) -> None:
            seen["init"] = init
            seen["pss"] = pss
            seen["host"] = host

        def get_all_secrets(self, options: object) -> list[SimpleNamespace]:
            seen["options"] = options
            return [
                SimpleNamespace(key="GEMINI_API_KEY", value="phase-gemini"),
                SimpleNamespace(key="GMAIL_APP_PASSWORD", value="phase-password"),
            ]

    monkeypatch.setattr(secrets, "Phase", FakePhase)
    monkeypatch.delenv("PHASE_TOKEN", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GMAIL_APP_PASSWORD", raising=False)

    loaded = secrets.load_phase_secrets(env_file)

    assert loaded == {"GEMINI_API_KEY", "GMAIL_APP_PASSWORD"}
    assert os.environ["GEMINI_API_KEY"] == "phase-gemini"
    assert os.environ["GMAIL_APP_PASSWORD"] == "phase-password"
    assert seen["pss"] == "pss_user:v1:test"
    assert seen["host"] == "https://console.phase.dev"
    options = seen["options"]
    assert isinstance(options, GetAllSecretsOptions)
    assert options.app_name == "RawBillProcessor"
    assert options.env_name == "Development"


def test_load_phase_secrets_prefers_local_values_and_skips_phase(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "PHASE_TOKEN=pss_user:v1:test\n"
        "GEMINI_API_KEY=local-gemini\n"
        "GMAIL_APP_PASSWORD=local-password\n",
        encoding="utf-8",
    )

    class ForbiddenPhase:
        def __init__(self, *, init: bool, pss: str, host: str) -> None:
            raise AssertionError("Phase must not be called when local secrets exist")

    monkeypatch.setattr(secrets, "Phase", ForbiddenPhase)
    monkeypatch.delenv("PHASE_TOKEN", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GMAIL_APP_PASSWORD", raising=False)

    loaded = secrets.load_phase_secrets(env_file)

    assert loaded == {"GEMINI_API_KEY", "GMAIL_APP_PASSWORD"}
    assert os.environ["GEMINI_API_KEY"] == "local-gemini"
    assert os.environ["GMAIL_APP_PASSWORD"] == "local-password"


def test_load_phase_secrets_uses_local_env_when_token_is_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "GEMINI_API_KEY=local-gemini\n"
        "GMAIL_APP_PASSWORD=local-password\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("PHASE_TOKEN", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GMAIL_APP_PASSWORD", raising=False)

    assert secrets.load_phase_secrets(env_file) == {"GEMINI_API_KEY", "GMAIL_APP_PASSWORD"}
    assert os.environ["GEMINI_API_KEY"] == "local-gemini"
    assert os.environ["GMAIL_APP_PASSWORD"] == "local-password"


def test_load_phase_secrets_reports_missing_phase_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("PHASE_TOKEN=pss_user:v1:test\n", encoding="utf-8")

    class FakePhase:
        def __init__(self, *, init: bool, pss: str, host: str) -> None:
            pass

        def get_all_secrets(self, options: object) -> list[SimpleNamespace]:
            return [SimpleNamespace(key="GEMINI_API_KEY", value="phase-gemini")]

    monkeypatch.setattr(secrets, "Phase", FakePhase)
    monkeypatch.delenv("PHASE_TOKEN", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GMAIL_APP_PASSWORD", raising=False)

    with pytest.raises(RuntimeError, match="GMAIL_APP_PASSWORD"):
        secrets.load_phase_secrets(env_file)


def test_load_secrets_if_available_reports_missing_without_raising(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for key in ("PHASE_TOKEN", "GEMINI_API_KEY", "GMAIL_APP_PASSWORD"):
        monkeypatch.delenv(key, raising=False)

    missing = secrets.load_secrets_if_available(tmp_path / ".env")

    assert missing == ["GEMINI_API_KEY", "GMAIL_APP_PASSWORD"]


def test_save_settings_updates_env_keeping_other_lines(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for key in ("GEMINI_API_KEY", "GMAIL_APP_PASSWORD", "GMAIL_SENDER"):
        monkeypatch.setenv(key, "")  # registers restore on teardown; save_settings writes os.environ directly
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# settings\n# GEMINI_API_KEY=\nPHASE_TOKEN=keep-me\nGMAIL_SENDER=old@example.com\n",
        encoding="utf-8",
    )

    secrets.save_settings(
        {"GEMINI_API_KEY": "g-key", "GMAIL_SENDER": "new@example.com", "GMAIL_APP_PASSWORD": "pw"},
        env_file,
    )

    assert env_file.read_text(encoding="utf-8").splitlines() == [
        "# settings",
        "GEMINI_API_KEY=g-key",
        "PHASE_TOKEN=keep-me",
        "GMAIL_SENDER=new@example.com",
        "GMAIL_APP_PASSWORD=pw",
    ]
    assert os.environ["GEMINI_API_KEY"] == "g-key"
    assert secrets.missing_required_secrets() == []
    monkeypatch.delenv("GEMINI_API_KEY")
    monkeypatch.delenv("GMAIL_APP_PASSWORD")
    monkeypatch.delenv("GMAIL_SENDER")
