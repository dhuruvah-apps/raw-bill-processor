"""Keep the version declared in pyproject.toml and the package in sync."""
import tomllib
from pathlib import Path

import gst_auto


def test_package_version_matches_pyproject() -> None:
    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    declared = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["version"]
    assert gst_auto.__version__ == declared
