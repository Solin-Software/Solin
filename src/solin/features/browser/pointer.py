"""Observe bare Control taps while Qt owns keyboard focus in the browser."""

import sys

from PySide6.QtCore import Property, QEvent, QObject, Qt, Signal, Slot
from PySide6.QtGui import QKeyEvent, QWindow

# Qt maps the physical Control key to Meta on macOS.
_CONTROL = Qt.Key.Key_Meta if sys.platform == "darwin" else Qt.Key.Key_Control
_MODIFIER = (
    Qt.KeyboardModifier.MetaModifier if sys.platform == "darwin" else Qt.KeyboardModifier.ControlModifier
)


class ControlTap(QObject):
    """A standalone modifier cannot be registered as a QShortcut."""

    tapped = Signal()
    cancelled = Signal()

    def __init__(self, parent: QObject):
        super().__init__(parent)
        self._window: QWindow | None = None
        self._pressed = False

    def _get_window(self) -> QWindow | None:
        return self._window

    def _set_window(self, window: QWindow | None) -> None:
        if window is self._window:
            return
        if self._window:
            self._window.removeEventFilter(self)
            self._window.destroyed.disconnect(self._detached)
        self._detached()
        if window:
            self._window = window
            window.destroyed.connect(self._detached)
            window.installEventFilter(self)

    window = Property(QObject, _get_window, _set_window)

    @Slot()
    def _detached(self) -> None:
        self._window = None
        self._pressed = False

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        kind = event.type()
        if isinstance(event, QKeyEvent) and not event.isAutoRepeat():
            if event.key() != _CONTROL or event.modifiers() & ~_MODIFIER:
                if kind == QEvent.Type.ShortcutOverride:
                    self.cancelled.emit()
                self._pressed = False
            elif kind == QEvent.Type.KeyPress:
                self._pressed = True
            elif kind == QEvent.Type.KeyRelease and self._pressed:
                self._pressed = False
                self.tapped.emit()
        elif kind in (QEvent.Type.FocusOut, QEvent.Type.MouseButtonPress, QEvent.Type.Wheel):
            self._pressed = False
            self.cancelled.emit()
        return False
