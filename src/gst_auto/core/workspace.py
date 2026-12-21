"""Workspace location: where data/, reports/, logs/, GST_Clients/ and .env live.

The workspace is the GST_AUTO_HOME environment variable if set, otherwise the current directory,
so the tool works the same from a source checkout or an installed package.
"""
import os
import sys
from pathlib import Path


def _default_workspace() -> Path:
    if os.environ.get("GST_AUTO_HOME"):
        return Path(os.environ["GST_AUTO_HOME"])
    # An installed (PyInstaller) app keeps its data beside the exe, wherever it was launched from.
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path.cwd()


WORKSPACE = _default_workspace().resolve()

CLIENTS_DIR = WORKSPACE / "GST_Clients"
DATA_DIR = WORKSPACE / "data"
REPORTS_ROOT = WORKSPACE / "reports"
LOG_ROOT = WORKSPACE / "logs"
DOCS_DIR = WORKSPACE / "docs"
ENV_FILE = WORKSPACE / ".env"
