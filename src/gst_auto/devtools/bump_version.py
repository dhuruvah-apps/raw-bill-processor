"""Bump the semantic version: `poetry run bump-version patch|minor|major`.

Updates pyproject.toml (through Poetry) and gst_auto/__init__.py. scripts/build_gui.ps1 derives the
installer, EXE and file-name versions from pyproject.toml.
"""
import argparse
import re
import subprocess
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
INIT_FILE = Path(__file__).resolve().parents[1] / "__init__.py"
PLAIN_VERSION = re.compile(r"^\d+\.\d+\.\d+$")


def _poetry(*args: str) -> str:
    result = subprocess.run(  # noqa: S603
        ["poetry", *args],  # noqa: S607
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
    print(f"[OK] Version {previous} -> {new_version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
