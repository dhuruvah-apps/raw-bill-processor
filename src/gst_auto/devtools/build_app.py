"""Build the Windows EXE, MSI installer and release ZIP: `poetry run build-app [--self-signed]`.

Runs scripts/build_gui.ps1. Code signing uses CODE_SIGN_CERT_THUMBPRINT when set; --self-signed
creates and uses a self-signed certificate instead.
"""
import argparse
import os
import shutil
import subprocess
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
BUILD_SCRIPT = PROJECT_ROOT / "scripts" / "build_gui.ps1"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the EXE, MSI installer and release ZIP.")
    parser.add_argument(
        "--self-signed",
        action="store_true",
        help="create and use a self-signed code-signing certificate",
    )
    args = parser.parse_args(argv)

    shell = shutil.which("powershell") or shutil.which("pwsh")
    if shell is None:
        raise SystemExit("PowerShell is required to build the installer (Windows only).")

    env = os.environ.copy()
    if args.self_signed:
        env["CREATE_SELF_SIGNED_CERT"] = "1"
    command = [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(BUILD_SCRIPT)]
    return subprocess.run(command, cwd=PROJECT_ROOT, env=env, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
