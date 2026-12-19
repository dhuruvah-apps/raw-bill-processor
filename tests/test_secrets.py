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
