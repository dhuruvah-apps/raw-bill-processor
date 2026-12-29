"""The colours that flag a row, a notice or a button, each with a text colour that stays readable.

The window follows the system theme, so on a dark theme the default text is light. A pale background must therefore
always come with its own dark text colour, never rely on the default one.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

from PySide6.QtGui import QColor

if TYPE_CHECKING:
    from PySide6.QtWidgets import QTableWidgetItem


class Tone(NamedTuple):
    background: str
    text: str
    border: str


ATTENTION = "#fff4ce"  # needs a look
OVERDUE_COLOR = "#fde7e9"  # overdue, blocked or urgent
TONES = {
    ATTENTION: Tone(ATTENTION, "#5c4400", "#e0b000"),
    OVERDUE_COLOR: Tone(OVERDUE_COLOR, "#7a1f2b", "#d13438"),
}


def shade(item: QTableWidgetItem, background: str) -> None:
    """Colour a table cell with one of the tones, with a text colour that can be read on it."""
    item.setBackground(QColor(background))
    item.setForeground(QColor(TONES[background].text))


def notice_style(background: str = ATTENTION) -> str:
    """The style sheet of a label that carries a warning."""
    tone = TONES[background]
    return f"QLabel {{ background: {tone.background}; color: {tone.text}; border: 1px solid {tone.border}; padding: 6px; }}"


def button_style(background: str = ATTENTION) -> str:
    tone = TONES[background]
    return f"QPushButton {{ background: {tone.background}; color: {tone.text}; border: 1px solid {tone.border}; padding: 4px 10px; }}"
