"""Bump the semantic version: `poetry run bump-version patch|minor|major`.

Updates pyproject.toml (through Poetry), gst_auto/__init__.py and packaging/version_info.txt (the EXE
file properties, including the copyright year) and regenerates CHANGELOG.md with git-cliff from the
conventional commits since the last tag. Notes written by hand in packaging/release-notes/<version>.md replace
that release's generated entries, for a release whose commits had no feat:/fix: prefixes.
scripts/build_gui.ps1 derives the installer and
file-name versions from pyproject.toml.
"""
import argparse
import re
import subprocess
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
INIT_FILE = Path(__file__).resolve().parents[1] / "__init__.py"
VERSION_INFO_FILE = PROJECT_ROOT / "packaging" / "version_info.txt"
CHANGELOG_FILE = PROJECT_ROOT / "CHANGELOG.md"
PLAIN_VERSION = re.compile(r"^\d+\.\d+\.\d+$")
RELEASE_NOTES_DIR = PROJECT_ROOT / "packaging" / "release-notes"


def _section_pattern(version: str) -> re.Pattern[str]:
    """A release's section: its heading, then everything up to the next release or the link list at the end."""
    return re.compile(rf"(^## \[{re.escape(version)}\][^\n]*\n)(.*?)(?=^## \[|^\[[^\]\n]+\]: |\Z)", re.DOTALL | re.MULTILINE)


def section_body(changelog: str, version: str) -> str | None:
    """What the changelog lists under a release, or None when it has no section for it."""
    match = _section_pattern(version).search(changelog)
    return match.group(2).strip() if match else None


def apply_release_notes(changelog: str, notes_dir: Path) -> str:
    """Use the hand-written ``<version>.md`` notes as the body of that release's section.

    The changelog is rebuilt from commit messages on every bump, so notes written by hand live in a file of
    their own and are merged in each time. A release whose commits did not follow the conventional
    ``feat:``/``fix:`` form has nothing to generate, and its notes file is the only source of its entries.
    """
    for notes in sorted(notes_dir.glob("*.md")) if notes_dir.is_dir() else []:
        match = _section_pattern(notes.stem).search(changelog)
        if match:
            body = notes.read_text(encoding="utf-8").strip()
            changelog = f"{changelog[:match.start(2)]}\n{body}\n\n{changelog[match.end(2):]}"
    return changelog


def update_version_info(content: str, version: str, year: int | None = None) -> str:
    version_tuple = ", ".join(version.split(".")) + ", 0"
    content = re.sub(r"(filevers|prodvers)=\([^)]*\)", rf"\1=({version_tuple})", content)
    content = re.sub(r'("(?:File|Product)Version", ")[^"]*"', rf'\g<1>{version}"', content)
    if year is not None:
        content = re.sub(r"(Copyright \(c\) )\d{4}", rf"\g<1>{year}", content)
    return content


def _poetry(*args: str) -> str:
    result = subprocess.run(
        ["poetry", *args],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise SystemExit(f"poetry {' '.join(args)} failed:\n{result.stderr or result.stdout}")
    return result.stdout.strip()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bump the semantic version (x.y.z), or rebuild the changelog.")
    parser.add_argument(
        "rule", choices=["patch", "minor", "major", "changelog"],
        help="'changelog' rebuilds CHANGELOG.md for the current version without bumping it",
    )
    rule = parser.parse_args(argv).rule

    if rule == "changelog":
        _regenerate_changelog(_poetry("version", "--short"))
        return 0

    previous = _poetry("version", "--short")
    new_version = _poetry("version", rule, "--short")
    if not PLAIN_VERSION.match(new_version):
        _poetry("version", previous)
        raise SystemExit(f"The installer needs a plain x.y.z version; got '{new_version}'.")

    content = INIT_FILE.read_text(encoding="utf-8")
    INIT_FILE.write_text(
        re.sub(r'__version__ = "[^"]*"', f'__version__ = "{new_version}"', content),
        encoding="utf-8",
        newline="",
    )
    version_info = VERSION_INFO_FILE.read_text(encoding="utf-8")
    VERSION_INFO_FILE.write_text(
        update_version_info(version_info, new_version, datetime.now().year),
        encoding="utf-8",
        newline="",
    )
    print(f"[OK] Version {previous} -> {new_version}")
    _regenerate_changelog(new_version)
    return 0


def _regenerate_changelog(version: str) -> None:
    """Rebuild CHANGELOG.md from the conventional commits, filing unreleased ones under the new version."""
    try:
        result = subprocess.run(
            ["git-cliff", "--tag", f"v{version}", "--output", str(CHANGELOG_FILE)],
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        print("[WARN] git-cliff is not installed; CHANGELOG.md was not updated (run `poetry install`).")
        return
    if result.returncode != 0:
        raise SystemExit(f"git-cliff failed:\n{result.stderr or result.stdout}")
    changelog = apply_release_notes(CHANGELOG_FILE.read_text(encoding="utf-8"), RELEASE_NOTES_DIR)
    CHANGELOG_FILE.write_text(changelog, encoding="utf-8", newline="")
    print(f"[OK] Updated {CHANGELOG_FILE.name} from commits since the last tag")
    if not section_body(changelog, version):
        print(
            f"[WARN] {CHANGELOG_FILE.name} lists nothing for {version}: no commit since the last tag starts with "
            f"feat:, fix:, refactor: and so on. Write the entries in {RELEASE_NOTES_DIR.relative_to(PROJECT_ROOT)}"
            f"/{version}.md and run `poetry run bump-version changelog`, or commit with those prefixes."
        )


if __name__ == "__main__":
    raise SystemExit(main())
