import importlib
from types import SimpleNamespace

import pytest

from gst_auto import cli


def test_every_command_module_exposes_main() -> None:
    import importlib

    for command, (module_name, _) in cli.COMMANDS.items():
        module = importlib.import_module(module_name)
        assert callable(getattr(module, "main", None)), command


def test_unknown_command_returns_error_code(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["nope"]) == 2
    assert "Unknown command" in capsys.readouterr().err


def test_help_lists_all_commands(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--help"]) == 0
    out = capsys.readouterr().out
    assert all(command in out for command in cli.COMMANDS)


def test_help_only_lists_raw_bill_and_tally_commands(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["--help"]) == 0
    out = capsys.readouterr().out
    assert set(cli.COMMANDS) == {"intake", "bill-review", "tally-export", "intake-status", "gui"}
    assert "gstr1" not in out
    assert "setup-clients" not in out


def test_command_loads_phase_secrets_before_import(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(cli, "ensure_workspace_files", list)
    monkeypatch.setattr(cli, "force_ipv4", lambda: calls.append("ipv4"))
    monkeypatch.setattr(cli, "load_phase_secrets", lambda: calls.append("phase"))
    monkeypatch.setattr(
        importlib,
        "import_module",
        lambda _: SimpleNamespace(main=lambda: 0),
    )

    assert cli.main(["intake", "--retry-failed"]) == 0
    assert calls == ["ipv4", "phase"]
