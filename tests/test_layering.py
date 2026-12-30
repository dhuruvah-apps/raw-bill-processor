"""Layering: the REST API and the desktop app share the backend but must not depend on each other.

The Windows installer is built from the desktop entry point, so anything the desktop code imports ends up in it; and a
server has no use for Qt. Both rules are checked on the imports written in the source, wherever they appear.
"""
import ast
from pathlib import Path

import gst_auto

PACKAGE = Path(gst_auto.__file__).parent
SERVER_LIBRARIES = ("fastapi", "uvicorn", "starlette", "pydantic", "jwt", "argon2", "multipart", "pyotp")
DESKTOP_LIBRARIES = ("PySide6", "shiboken6")


def _modules_imported(path: Path) -> set[str]:
    imported: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            imported.add(node.module)
            imported.update(f"{node.module}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
    return imported


def _files(*, inside_api: bool) -> list[Path]:
    api_folder = PACKAGE / "api"
    return sorted(
        path for path in PACKAGE.rglob("*.py")
        if "__pycache__" not in path.parts and ((api_folder in path.parents) == inside_api)
    )


def _uses(path: Path, prefixes: tuple[str, ...]) -> list[str]:
    return sorted(
        f"{path.relative_to(PACKAGE)} imports {name}"
        for name in _modules_imported(path)
        if any(name == prefix or name.startswith(f"{prefix}.") for prefix in prefixes)
    )


def test_the_desktop_app_and_the_backend_do_not_import_the_api_or_its_libraries() -> None:
    forbidden = ("gst_auto.api", *SERVER_LIBRARIES)

    found = [line for path in _files(inside_api=False) for line in _uses(path, forbidden)]

    assert found == [], "only gst_auto/api may use the API and the server libraries"


def test_the_api_does_not_import_the_desktop_app_or_qt() -> None:
    forbidden = ("gst_auto.ui", "gst_auto.gui", *DESKTOP_LIBRARIES)

    found = [line for path in _files(inside_api=True) for line in _uses(path, forbidden)]

    assert found == [], "the server must run without the desktop app and Qt"
