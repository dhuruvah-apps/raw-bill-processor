"""Keep the version declared in pyproject.toml, the package and the EXE version info in sync."""
import tomllib
from pathlib import Path

import gst_auto
from gst_auto.devtools.bump_version import update_version_info

ROOT = Path(__file__).resolve().parents[1]


def _declared_version() -> str:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return str(pyproject["project"]["version"])


def test_package_version_matches_pyproject() -> None:
    assert gst_auto.__version__ == _declared_version()


def test_exe_version_info_matches_pyproject() -> None:
    version_info = (ROOT / "packaging" / "version_info.txt").read_text(encoding="utf-8")
    assert update_version_info(version_info, _declared_version()) == version_info
