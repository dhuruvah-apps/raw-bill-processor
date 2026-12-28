"""The build launcher: how it starts scripts/build_gui.ps1."""
from __future__ import annotations

import shutil
import subprocess
from typing import TYPE_CHECKING

from gst_auto.devtools import build_app

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    import pytest


def launch(monkeypatch: pytest.MonkeyPatch, args: list[str]) -> tuple[Sequence[str], Mapping[str, str]]:
    """Run the launcher with PowerShell faked, returning the command and environment it would have used."""
    seen: list[tuple[Sequence[str], Mapping[str, str]]] = []

    def fake_run(command: Sequence[str], *, cwd: object, env: Mapping[str, str], check: bool) -> subprocess.CompletedProcess[bytes]:
        seen.append((command, env))
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(shutil, "which", lambda name: name if name == "powershell" else None)
    monkeypatch.setattr(subprocess, "run", fake_run)
    assert build_app.main(args) == 0
    return seen[0]


def test_the_build_script_is_started_without_a_parent_powershells_module_path(monkeypatch: pytest.MonkeyPatch) -> None:
    # CI runs this from PowerShell 7, whose module path Windows PowerShell 5.1 cannot load (Get-FileHash fails).
    monkeypatch.setenv("PSModulePath", r"C:\Program Files\PowerShell\7\Modules")
    monkeypatch.setenv("GST_TEST_KEEP", "yes")

    command, env = launch(monkeypatch, [])

    assert not any(name.upper() == "PSMODULEPATH" for name in env)
    assert env["GST_TEST_KEEP"] == "yes"  # everything else is passed on
    assert command[-1] == str(build_app.BUILD_SCRIPT)
    assert "CREATE_SELF_SIGNED_CERT" not in env


def test_self_signed_is_passed_to_the_script(monkeypatch: pytest.MonkeyPatch) -> None:
    _, env = launch(monkeypatch, ["--self-signed"])

    assert env["CREATE_SELF_SIGNED_CERT"] == "1"
