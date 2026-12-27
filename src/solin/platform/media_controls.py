"""Window-scoped playback controls exposed by the desktop shell."""

import logging
import sys
from dataclasses import dataclass

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QGuiApplication, QWindow


@dataclass(frozen=True, slots=True)
class MediaState:
    enabled: frozenset[str] = frozenset()
    playing: bool = False


class MediaControls(QObject):
    requested = Signal(str)
    changed = Signal()

    def __init__(self, parent: QObject):
        super().__init__(parent)
        self.state = MediaState()

    def publish(self, state: MediaState) -> None:
        if self.state != state:
            self.state = state
            self.changed.emit()


def install(window: QWindow) -> MediaControls | None:
    if sys.platform == "win32" and QGuiApplication.platformName() == "windows":
        try:
            from .windows.taskbar import Taskbar

            return Taskbar(window)
        except (ImportError, OSError, RuntimeError):
            logging.getLogger(__name__).warning("Taskbar controls unavailable", exc_info=True)
    return None
