"""Bump the semantic version: `poetry run bump-version patch|minor|major`.

Updates pyproject.toml (through Poetry), gst_auto/__init__.py and packaging/version_info.txt (the EXE
file properties, including the copyright year) and regenerates CHANGELOG.md with git-cliff from the
conventional commits since the last tag. scripts/build_gui.ps1 derives the installer and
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
    parser = argparse.ArgumentParser(description="Bump the semantic version (x.y.z).")
    parser.add_argument("rule", choices=["patch", "minor", "major"])
    rule = parser.parse_args(argv).rule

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
    print(f"[OK] Updated {CHANGELOG_FILE.name} from commits since the last tag")


if __name__ == "__main__":
    raise SystemExit(main())
