"""Documentation site commands: `poetry run docs-serve` (live preview) and `poetry run docs-build`.

Both need the documentation tools: `poetry install --with docs`.
"""
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]


def _mkdocs(*args: str) -> int:
    command = [sys.executable, "-m", "mkdocs", *args]
    try:
        return subprocess.run(command, cwd=PROJECT_ROOT, check=False).returncode
    except OSError as exc:
        raise SystemExit(f"Could not run mkdocs ({exc}). Run `poetry install --with docs` first.") from exc


def serve() -> int:
    """Preview the site at http://127.0.0.1:8000, reloading as files change."""
    return _mkdocs("serve")


def build() -> int:
    """Build the site into site/, failing on warnings such as broken links."""
    return _mkdocs("build", "--strict")


if __name__ == "__main__":
    raise SystemExit(serve())
