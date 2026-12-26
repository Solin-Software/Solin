"""The desktop color scheme, for pages served to other devices."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication


def web_theme() -> str:
    light = QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Light
    return "light" if light else "dark"
