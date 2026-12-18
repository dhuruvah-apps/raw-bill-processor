"""Workspace location: where data/, reports/, logs/, GST_Clients/ and .env live.

The workspace is the GST_AUTO_HOME environment variable if set, otherwise the current directory,
so the tool works the same from a source checkout or an installed package.
"""
import os
from pathlib import Path

WORKSPACE = Path(os.environ.get("GST_AUTO_HOME") or Path.cwd()).resolve()

CLIENTS_DIR = WORKSPACE / "GST_Clients"
DATA_DIR = WORKSPACE / "data"
REPORTS_ROOT = WORKSPACE / "reports"
LOG_ROOT = WORKSPACE / "logs"
DOCS_DIR = WORKSPACE / "docs"
ENV_FILE = WORKSPACE / ".env"
