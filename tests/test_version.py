"""Keep the version declared in pyproject.toml, the package and the EXE version info in sync."""
import tomllib
from pathlib import Path

import gst_auto
from gst_auto.devtools.bump_version import apply_release_notes, section_body, update_version_info

ROOT = Path(__file__).resolve().parents[1]
GENERATED = """# Changelog

## [2.0.0] - 2026-12-28

- Bump version to 2.0.0

## [1.3.2] - 2026-12-28

### Added

- Generated entry

[2.0.0]: https://example.com/compare/v1.3.2...v2.0.0
[1.3.2]: https://example.com/releases/tag/v1.3.2
"""


def _declared_version() -> str:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return str(pyproject["project"]["version"])


def test_package_version_matches_pyproject() -> None:
    assert gst_auto.__version__ == _declared_version()


def test_exe_version_info_matches_pyproject() -> None:
    version_info = (ROOT / "packaging" / "version_info.txt").read_text(encoding="utf-8")
    assert update_version_info(version_info, _declared_version()) == version_info


def test_hand_written_notes_replace_only_their_own_release(tmp_path: Path) -> None:
    (tmp_path / "2.0.0.md").write_text("### Added\n\n- Written by hand\n", encoding="utf-8")

    merged = apply_release_notes(GENERATED, tmp_path)

    assert section_body(merged, "2.0.0") == "### Added\n\n- Written by hand"
    assert section_body(merged, "1.3.2") == section_body(GENERATED, "1.3.2") == "### Added\n\n- Generated entry"
    assert merged.count("## [") == 2
    assert "[2.0.0]: https://example.com/compare/v1.3.2...v2.0.0" in merged  # the link list is kept


def test_notes_for_a_release_that_is_not_in_the_changelog_are_ignored(tmp_path: Path) -> None:
    (tmp_path / "9.9.9.md").write_text("- Nothing to attach to\n", encoding="utf-8")

    assert apply_release_notes(GENERATED, tmp_path) == GENERATED
    assert apply_release_notes(GENERATED, tmp_path / "missing") == GENERATED
    assert section_body(GENERATED, "9.9.9") is None


def test_the_current_changelog_lists_the_current_release() -> None:
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")

    assert section_body(changelog, _declared_version())
