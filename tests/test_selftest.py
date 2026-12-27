"""The self-check that the build script runs against the packaged exe."""
from __future__ import annotations

from typing import TYPE_CHECKING

from gst_auto import gui, selftest

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def test_every_check_passes_in_the_development_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    report = tmp_path / "report.txt"

    assert selftest.run(report) == 0

    text = report.read_text(encoding="utf-8")
    assert text.splitlines()[-1].startswith("PASSED: 6/6 checks")
    for name in ("main window", "image formats", "pdf", "spreadsheets", "gemini client", "pipeline"):
        assert f"ok   {name}" in text


def test_a_failing_check_is_reported_with_its_error_and_a_nonzero_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")

    def broken(_folder: Path) -> None:
        raise RuntimeError("Qt cannot load .webp images")

    monkeypatch.setattr(selftest, "_qt_image_formats", broken)
    report = tmp_path / "report.txt"

    assert selftest.run(report) == 1

    text = report.read_text(encoding="utf-8")
    assert "FAIL image formats" in text
    assert "Qt cannot load .webp images" in text
    assert text.splitlines()[-1].startswith("FAILED: 5/6 checks")


def test_gui_entry_point_runs_the_selftest_without_starting_the_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setattr(gui, "ensure_workspace_files", lambda: (_ for _ in ()).throw(AssertionError("touched workspace")))
    report = tmp_path / "report.txt"

    assert gui.main(["RawBillProcessor.exe", "--selftest", str(report)]) == 0

    assert report.read_text(encoding="utf-8").splitlines()[-1].startswith("PASSED")


def test_the_selftest_script_takes_an_optional_report_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    report = tmp_path / "report.txt"

    assert selftest.main([str(report)]) == 0

    assert report.read_text(encoding="utf-8").splitlines()[-1].startswith("PASSED")