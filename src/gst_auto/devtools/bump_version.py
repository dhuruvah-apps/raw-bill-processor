"""Bump the semantic version: `poetry run bump-version patch|minor|major`.

Updates pyproject.toml (through Poetry), gst_auto/__init__.py and packaging/version_info.txt (the EXE
file properties, including the copyright year) and adds the new release to CHANGELOG.md. Only the new section is
written, from the conventional commits since the previous release (its tag, or its "bump version to X.Y.Z"
commit when it was never tagged); the sections of earlier releases are left as they are, so a release that was
bumped but not tagged keeps its own entries and date. Notes written by hand in
packaging/release-notes/<version>.md replace that release's generated entries, for a release whose commits had no
feat:/fix: prefixes.
scripts/build_gui.ps1 derives the installer and
file-name versions from pyproject.toml.
"""
import argparse
import re
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

PROJECT_ROOT = Path(__file__).resolve().parents[3]
INIT_FILE = Path(__file__).resolve().parents[1] / "__init__.py"
VERSION_INFO_FILE = PROJECT_ROOT / "packaging" / "version_info.txt"
CHANGELOG_FILE = PROJECT_ROOT / "CHANGELOG.md"
PLAIN_VERSION = re.compile(r"^\d+\.\d+\.\d+$")
RELEASE_NOTES_DIR = PROJECT_ROOT / "packaging" / "release-notes"
REPOSITORY_URL = "https://github.com/jaganathanb/raw-bill-processor"
BUMP_SUBJECT = re.compile(r"^\w+(?:\([^)]*\))?!?: bump version to (\d+\.\d+\.\d+)", re.IGNORECASE)
RELEASE_HEADING = re.compile(r"^## \[([^\]\n]+)\][^\n]*$", re.MULTILINE)
LINK_LINE = re.compile(r"^\[[^\]\n]+\]: \S+[ \t]*\n?", re.MULTILINE)


class Commit(NamedTuple):
    sha: str
    date: str  # YYYY-MM-DD
    refs: str  # git's decoration, such as "HEAD -> main, tag: v3.0.0"
    subject: str


def released_version(commit: Commit) -> str | None:
    """The version a commit releases: the one it is tagged with, else the one its "bump version to" message names."""
    tagged = re.search(r"tag: v(\d+\.\d+\.\d+)\b", commit.refs)
    if tagged:
        return tagged.group(1)
    bump = BUMP_SUBJECT.match(commit.subject)
    return bump.group(1) if bump else None


def release_range(commits: list[Commit], version: str) -> tuple[str, str | None]:
    """The git range holding the commits of `version`, and the date to give it.

    `commits` is the history, newest first. A release that is already committed ends at its tag or bump commit and is
    dated by it; one that is not yet committed ends at HEAD (dated today, so no date is returned). Either way it
    starts after the previous release, which may be a tag or only a bump commit.
    """
    end = next((index for index, commit in enumerate(commits) if released_version(commit) == version), None)
    earlier = commits if end is None else commits[end + 1:]
    base = next((commit for commit in earlier if released_version(commit) not in (None, version)), None)
    last = "HEAD" if end is None else commits[end].sha
    return (last if base is None else f"{base.sha}..{last}"), (None if end is None else commits[end].date)


def merge_section(changelog: str, version: str, section: str, discard: str | None = None) -> str:
    """Put a release's section into the changelog: in place when it already has one, else at the top.

    `discard` names a release whose section is removed: one that was bumped but never committed, which this release
    replaces. Every other section is kept exactly as it is. The link list at the end is rebuilt from the headings.
    """
    if discard and discard != version:
        changelog = _section_pattern(discard).sub("", changelog)
    body = f"{LINK_LINE.sub('', changelog).rstrip()}\n"
    current = _section_pattern(version).search(body)
    first = RELEASE_HEADING.search(body)
    if current:
        text = f"{body[:current.start()]}{section}\n\n{body[current.end():]}"
    elif first:
        text = f"{body[:first.start()]}{section}\n\n{body[first.start():]}"
    else:
        text = f"{body}\n{section}"
    return f"{text.rstrip()}\n\n{link_list(text)}\n"


def link_list(changelog: str) -> str:
    """The compare links under the sections: each release against the one listed after it."""
    versions = [version for version in RELEASE_HEADING.findall(changelog) if version != "Unreleased"]
    links: list[str] = []
    for index, version in enumerate(versions):
        if index + 1 < len(versions):
            links.append(f"[{version}]: {REPOSITORY_URL}/compare/v{versions[index + 1]}...v{version}")
        else:
            links.append(f"[{version}]: {REPOSITORY_URL}/releases/tag/v{version}")
    return "\n".join(links)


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
        help="'changelog' rebuilds the current version's section of CHANGELOG.md without bumping it",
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
    _regenerate_changelog(new_version, replaces=previous)
    return 0


def _history() -> list[Commit]:
    """The commits of the current branch, newest first."""
    result = subprocess.run(
        ["git", "log", "--format=%H%x1f%cs%x1f%D%x1f%s"],
        cwd=PROJECT_ROOT, capture_output=True, text=True, encoding="utf-8", check=False,
    )
    if result.returncode != 0:
        raise SystemExit(f"git log failed:\n{result.stderr or result.stdout}")
    return [Commit(*line.split("\x1f", 3)) for line in result.stdout.splitlines() if line.count("\x1f") == 3]


def _generate_section(version: str, commits: list[Commit]) -> str | None:
    """The release's section as git-cliff writes it from its commits, or None when git-cliff is not installed."""
    commit_range, date = release_range(commits, version)
    with tempfile.TemporaryDirectory() as folder:
        output = Path(folder) / "section.md"
        try:
            result = subprocess.run(
                ["git-cliff", commit_range, "--tag", f"v{version}", "--output", str(output)],
                cwd=PROJECT_ROOT, capture_output=True, text=True, check=False,
            )
        except FileNotFoundError:
            return None
        if result.returncode != 0:
            raise SystemExit(f"git-cliff failed:\n{result.stderr or result.stdout}")
        generated = output.read_text(encoding="utf-8")
    match = _section_pattern(version).search(generated)
    heading = f"## [{version}] - {date or datetime.now().strftime('%Y-%m-%d')}\n"
    return f"{heading}\n{match.group(2).strip()}" if match and match.group(2).strip() else heading


def _regenerate_changelog(version: str, replaces: str | None = None) -> None:
    """Add the release to CHANGELOG.md from its conventional commits; the sections of earlier releases stay as they are.

    `replaces` is the version before a bump: its section is dropped when that version was never committed, since
    this release then takes over its commits.
    """
    commits = _history()
    section = _generate_section(version, commits)
    if section is None:
        print("[WARN] git-cliff is not installed; CHANGELOG.md was not updated (run `poetry install`).")
        return
    discard = replaces if replaces and not any(released_version(commit) == replaces for commit in commits) else None
    existing = CHANGELOG_FILE.read_text(encoding="utf-8") if CHANGELOG_FILE.exists() else "# Changelog\n"
    changelog = apply_release_notes(merge_section(existing, version, section, discard), RELEASE_NOTES_DIR)
    CHANGELOG_FILE.write_text(changelog, encoding="utf-8", newline="")
    print(f"[OK] Added {version} to {CHANGELOG_FILE.name} from the commits since the previous release")
    if not section_body(changelog, version):
        print(
            f"[WARN] {CHANGELOG_FILE.name} lists nothing for {version}: no commit since the previous release starts with "
            f"feat:, fix:, refactor: and so on. Write the entries in {RELEASE_NOTES_DIR.relative_to(PROJECT_ROOT)}"
            f"/{version}.md and run `poetry run bump-version changelog`, or commit with those prefixes."
        )



if __name__ == "__main__":
    raise SystemExit(main())
