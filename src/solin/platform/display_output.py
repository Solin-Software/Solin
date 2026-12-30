"""Present a passive, frameless window on a dedicated display."""

from importlib import import_module

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication, QScreen, QWindow


def _screens_have_separate_spaces() -> bool:
    return bool(import_module("AppKit").NSScreen.screensHaveSeparateSpaces())


def show_on_display(window: QWindow, screen: QScreen) -> None:
    geometry = screen.geometry()
    if window.screen() == screen and window.isVisible() and window.geometry() == geometry:
        return

    window.setScreen(screen)
    window.setGeometry(geometry)
    # Lazy creation during fullscreen can put every Cocoa output on the primary.
    window.create()
    # With shared Spaces, native fullscreen blanks the operator's display.
    # The frameless window already covers the entire target in desktop mode.
    if QGuiApplication.platformName() != "cocoa" or _screens_have_separate_spaces():
        window.setWindowStates(Qt.WindowState.WindowFullScreen)
    window.setVisible(True)
