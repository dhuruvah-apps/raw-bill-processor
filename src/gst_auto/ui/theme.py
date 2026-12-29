"""The colour theme of the windows: follow the system, or always light or dark (GST_AUTO_THEME in Settings)."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication

THEME_VARIABLE = "GST_AUTO_THEME"
THEMES = ("system", "light", "dark")
_SCHEMES = {"system": Qt.ColorScheme.Unknown, "light": Qt.ColorScheme.Light, "dark": Qt.ColorScheme.Dark}


def configured_theme() -> str:
    """The saved theme, or "system" when none is saved or the value is not one of the themes."""
    value = os.environ.get(THEME_VARIABLE, "").strip().lower()
    return value if value in THEMES else "system"


def apply_theme(theme: str) -> None:
    """Switch every open window and dialog to the theme at once. "system" follows the operating system again."""
    QGuiApplication.styleHints().setColorScheme(_SCHEMES.get(theme, Qt.ColorScheme.Unknown))
