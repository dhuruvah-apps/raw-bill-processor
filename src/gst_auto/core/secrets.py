"""Load local bootstrap settings and application secrets from Phase."""
from __future__ import annotations

import os
from typing import TYPE_CHECKING

from phase import GetAllSecretsOptions, Phase

from gst_auto.core.workspace import ENV_FILE

if TYPE_CHECKING:
    from pathlib import Path

PHASE_HOST = "https://console.phase.dev"
PHASE_APP_NAME = "RawBillProcessor"
PHASE_ENV_NAME = "Development"
REQUIRED_PHASE_KEYS = {"GEMINI_API_KEY", "GMAIL_APP_PASSWORD"}


def _read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values

    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        if key:
            values[key] = value
    return values


def load_phase_secrets(env_file: Path = ENV_FILE) -> set[str]:
    """Load local .env values, using Phase only for missing required secrets."""
    local_values = _read_env_file(env_file)
    for key, value in local_values.items():
        os.environ[key] = value

    loaded = {
        key
        for key in REQUIRED_PHASE_KEYS
        if os.environ.get(key, "").strip()
    }
    if loaded == REQUIRED_PHASE_KEYS:
        return loaded

    phase_token = os.environ.get("PHASE_TOKEN", "").strip()
    if not phase_token:
        missing = REQUIRED_PHASE_KEYS - loaded
        raise RuntimeError(
            f"Missing required secrets in .env or environment: {', '.join(sorted(missing))}"
        )

    phase = Phase(init=False, pss=phase_token, host=PHASE_HOST)
    options = GetAllSecretsOptions(
        env_name=os.environ.get("PHASE_ENV_NAME", PHASE_ENV_NAME),
        app_name=os.environ.get("PHASE_APP_NAME", PHASE_APP_NAME),
        secret_path="/",
    )
    secrets = phase.get_all_secrets(options)
    for secret in secrets:
        if secret.key in REQUIRED_PHASE_KEYS - loaded:
            os.environ[secret.key] = secret.value
            loaded.add(secret.key)

    missing = REQUIRED_PHASE_KEYS - loaded
    if missing:
        names = ", ".join(sorted(missing))
        raise RuntimeError(f"Phase did not return required secrets: {names}")
    return loaded
