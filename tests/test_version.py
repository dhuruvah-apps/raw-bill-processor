"""Keep the version declared in pyproject.toml, the package and the EXE version info in sync."""
import tomllib
from pathlib import Path

import gst_auto
from gst_auto.devtools.bump_version import (
    Commit,
    apply_release_notes,
    link_list,
    merge_section,
    release_range,
    released_version,
    section_body,
    update_version_info,
)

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


# Newest first: 3.1.0 was bumped but never tagged, 3.0.0 was tagged, 3.2.0 is being prepared.
HISTORY = [
    Commit("e5", "2026-12-30", "HEAD -> main", "feat: theme"),
    Commit("d4", "2026-12-29", "", "refactor: payload"),
    Commit("c3", "2026-12-28", "", "feat: bump version to 3.1.0 and update changelog"),
    Commit("b2", "2026-12-27", "", "feat: practice overview"),
    Commit("a1", "2026-12-26", "tag: v3.0.0", "feat: bump version to 3.0.0 and update changelog"),
    Commit("a0", "2026-12-25", "", "feat: earlier"),
]


def test_a_release_is_a_tag_or_a_bump_commit() -> None:
    assert [released_version(commit) for commit in HISTORY] == [None, None, "3.1.0", None, "3.0.0", None]
    assert released_version(Commit("f", "2026-12-30", "tag: v3.4.0, origin/main", "chore(release): v3.4.0")) == "3.4.0"
    assert released_version(Commit("g", "2026-12-30", "", "feat(release): Bump version to 3.5.0")) == "3.5.0"


def test_a_release_starts_after_the_previous_one_even_when_that_was_never_tagged() -> None:
    assert release_range(HISTORY, "3.2.0") == ("c3..HEAD", None)  # not committed yet: up to HEAD, dated today
    assert release_range(HISTORY, "3.1.0") == ("a1..c3", "2026-12-28")  # committed: dated by its bump commit
    assert release_range(HISTORY, "3.0.0") == ("a1", "2026-12-26")  # nothing releases before it


def test_a_bump_and_a_later_release_commit_of_one_version_are_one_release() -> None:
    history = [Commit("r", "2026-12-30", "tag: v3.1.0", "chore(release): v3.1.0"), *HISTORY[2:]]

    assert release_range(history, "3.1.0") == ("a1..r", "2026-12-30")


CHANGELOG = """# Changelog

## [3.1.0] - 2026-12-28

- Old entry

## [3.0.0] - 2026-12-26

- Older entry

[3.1.0]: https://example.com/compare/v3.0.0...v3.1.0
[3.0.0]: https://example.com/releases/tag/v3.0.0
"""


def test_a_new_release_goes_on_top_and_the_older_sections_stay_as_they_are() -> None:
    merged = merge_section(CHANGELOG, "3.2.0", "## [3.2.0] - 2026-12-30\n\n- New entry")

    assert merged.index("## [3.2.0]") < merged.index("## [3.1.0]")
    assert section_body(merged, "3.1.0") == "- Old entry"
    assert section_body(merged, "3.0.0") == "- Older entry"
    assert "## [3.1.0] - 2026-12-28" in merged  # its date is not changed


def test_an_existing_section_is_replaced_in_place_and_an_uncommitted_one_is_dropped() -> None:
    merged = merge_section(CHANGELOG, "3.0.0", "## [3.0.0] - 2026-12-26\n\n- Corrected")

    assert section_body(merged, "3.0.0") == "- Corrected"
    assert merged.index("## [3.1.0]") < merged.index("## [3.0.0]")
    assert merge_section(CHANGELOG, "3.2.0", "## [3.2.0] - 2026-12-30\n\n- New", discard="3.1.0").count("## [") == 2


def test_the_link_list_follows_the_headings() -> None:
    merged = merge_section(CHANGELOG, "3.2.0", "## [3.2.0] - 2026-12-30\n\n- New entry")

    assert merged.endswith(
        "[3.2.0]: https://github.com/jaganathanb/raw-bill-processor/compare/v3.1.0...v3.2.0\n"
        "[3.1.0]: https://github.com/jaganathanb/raw-bill-processor/compare/v3.0.0...v3.1.0\n"
        "[3.0.0]: https://github.com/jaganathanb/raw-bill-processor/releases/tag/v3.0.0\n"
    )
    assert merged.count("[3.1.0]: ") == 1
    assert link_list("## [Unreleased]\n\n## [1.0.0] - 2026-01-01\n").startswith("[1.0.0]: ")
