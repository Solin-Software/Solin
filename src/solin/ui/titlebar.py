"""Main window navigation chrome and Qt toolbar fallback."""

from __future__ import annotations

from collections.abc import Callable
import sys
from typing import TYPE_CHECKING

from PySide6.QtCore import QCoreApplication, QEasingCurve, QSize, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import QGuiApplication, QIcon, QKeySequence, QPainter
from PySide6.QtWidgets import (
    QGridLayout, QHBoxLayout, QLabel, QMainWindow, QSizePolicy, QToolBar, QToolButton, QWidget,
)

from solin.styles.icons import ICON_ARROW_LEFT_THIN, make_icon
from solin.styles.theme import PALETTE
from solin.ui.motion import prefers_reduced_motion
from solin.ui.shell_metrics import NAVIGATION_RAIL_WIDTH

if TYPE_CHECKING:
    from .titlebar_macos import MacTitleBar
    from .titlebar_windows import WindowsTitleBar


TITLEBAR_TRANSITION_MS = 120
_TOOLBAR_HEIGHT = 36
_WINDOWS_TITLEBAR_HEIGHT = 28
_ICON_SIZE = 18


def back_label() -> str:
    # Reuse the established catalog context so every translated locale keeps "Back".
    return QCoreApplication.translate("_PlaylistEditView", "Back")


def back_shortcut_sequences() -> list[QKeySequence]:
    # Bare Backspace can leave an editor when a non-text item has focus.
    backspace = QKeySequence(Qt.Key.Key_Backspace)
    return [
        sequence
        for sequence in QKeySequence.keyBindings(QKeySequence.StandardKey.Back)
        if sequence != backspace
    ]


def back_tooltip() -> str:
    shortcuts = back_shortcut_sequences()
    if not shortcuts:
        return back_label()

    native_text = QKeySequence.SequenceFormat.NativeText
    portable_text = QKeySequence.SequenceFormat.PortableText
    left_key = QKeySequence(Qt.Key.Key_Left).toString(portable_text)
    for shortcut in shortcuts:
        modifiers, separator, key = shortcut.toString(portable_text).rpartition("+")
        if shortcut.count() == 1 and key == left_key:
            arrow = QKeySequence.fromString(f"{modifiers}{separator}←", portable_text)
            hint = arrow.toString(native_text).replace("+", " + ")
            break
    else:
        hint = shortcuts[0].toString(native_text)

    return QCoreApplication.translate("TitleBar", "Back (%1)").replace("%1", hint)


class _NavigationIcon(QWidget):
    """Paint the outgoing and incoming icons within the same fixed slot."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("titleBarNavigationIcon")
        self.setFixedSize(_ICON_SIZE, _ICON_SIZE)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.logo = QIcon()
        self.arrow = QIcon()
        self._progress = 0.0
        self._animation = QVariantAnimation(self)
        self._animation.setDuration(TITLEBAR_TRANSITION_MS)
        self._animation.setEasingCurve(QEasingCurve.Type.InOutSine)
        self._animation.valueChanged.connect(self._set_progress)

    def _set_progress(self, progress: float) -> None:
        self._progress = progress
        self.update()

    def show_back(self, available: bool, *, animate: bool) -> None:
        end = float(available)
        self._animation.stop()
        if animate and self._progress != end:
            self._animation.setStartValue(self._progress)
            self._animation.setEndValue(end)
            self._animation.start()
        else:
            self._set_progress(end)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        rect = self.rect()
        if self._progress < 1.0:
            painter.setOpacity(1.0 - self._progress)
            self.logo.paint(painter, rect)
        if self._progress > 0.0:
            painter.setOpacity(self._progress)
            self.arrow.paint(painter, rect)


class _QtTitleBar(QWidget):
    def __init__(
        self,
        window: QMainWindow,
        request_back: Callable[[], None],
    ) -> None:
        super().__init__(window)
        self.setObjectName("mainWindowTitleBar")
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.row = QHBoxLayout(self)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setSpacing(0)
        self._integrated = False
        self._back_available = False
        self._button_icon = QIcon()

        slot = QWidget(self)
        slot.setObjectName("titleBarNavigationSlot")
        slot.setFixedWidth(NAVIGATION_RAIL_WIDTH)
        layout = QGridLayout(slot)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.back_button = QToolButton(slot)
        self.back_button.setObjectName("titleBarBackButton")
        self.back_button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.back_button.setIconSize(QSize(_ICON_SIZE, _ICON_SIZE))
        self.back_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.back_button.setAutoRaise(True)
        self.back_button.clicked.connect(request_back)
        self.back_button.setEnabled(False)
        layout.addWidget(self.back_button, 0, 0)

        self._icon = _NavigationIcon(slot)
        self._icon.hide()
        layout.addWidget(self._icon, 0, 0, Qt.AlignmentFlag.AlignCenter)
        self._set_logo(window.windowIcon())
        window.windowIconChanged.connect(self._set_logo)
        self.row.addWidget(slot)

        self._title = QLabel(window.windowTitle(), self)
        self._title.setObjectName("titleBarWindowTitle")
        self._title.setTextFormat(Qt.TextFormat.PlainText)
        self._title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.row.addWidget(self._title)
        self._title.hide()
        self.row.addStretch()
        window.windowTitleChanged.connect(self._title.setText)
        self.refresh_language()
        self.apply_theme()

    def _set_logo(self, icon: QIcon) -> None:
        self._icon.logo = icon
        if self._integrated:
            self._icon.update()

    def apply_theme(self) -> None:
        self.setStyleSheet(
            f"""
            QWidget#mainWindowTitleBar {{
                background: {PALETTE.titlebar}; border: 0; padding: 0;
            }}
            QWidget#titleBarNavigationSlot, QWidget#titleBarNavigationIcon {{
                background: transparent;
            }}
            QLabel#titleBarWindowTitle {{
                color: {PALETTE.text_primary}; background: transparent; font-size: 12px;
                padding-left: 6px;
            }}
            QToolButton#titleBarBackButton {{
                background: transparent; border: 0; outline: none;
                padding: 0;
            }}
            QToolButton#titleBarBackButton:enabled:hover {{ background: {PALETTE.titlebar_hover}; }}
            QToolButton#titleBarBackButton:pressed {{ background: {PALETTE.titlebar_pressed}; }}
            """
        )
        arrow = make_icon(ICON_ARROW_LEFT_THIN, _ICON_SIZE, PALETTE.text_primary)
        muted = make_icon(ICON_ARROW_LEFT_THIN, _ICON_SIZE, PALETTE.text_muted)
        button_icon = QIcon(arrow)
        button_icon.addPixmap(muted.pixmap(self.back_button.iconSize()), QIcon.Mode.Disabled)
        self._button_icon = button_icon
        self._icon.arrow = arrow
        self.back_button.setIcon(QIcon() if self._integrated else self._button_icon)
        if self._integrated:
            self._icon.update()

    def refresh_language(self) -> None:
        self.back_button.setToolTip(back_tooltip())
        self.back_button.setAccessibleName(back_label())

    def set_integrated(self, integrated: bool) -> None:
        if integrated == self._integrated:
            return
        self._integrated = integrated
        self.setMinimumHeight(_WINDOWS_TITLEBAR_HEIGHT if integrated else 0)
        self._title.setVisible(integrated)
        self._icon.setVisible(integrated)
        self.back_button.setIcon(QIcon() if integrated else self._button_icon)
        if integrated:
            self.back_button.setVisible(self._back_available)
            self._icon.show_back(self._back_available, animate=False)
        else:
            self._icon.show_back(False, animate=False)
            self.back_button.setVisible(True)

    def set_back_available(self, available: bool) -> None:
        self._back_available = available
        self.back_button.setEnabled(available)
        self.back_button.setCursor(
            Qt.CursorShape.PointingHandCursor if available else Qt.CursorShape.ArrowCursor
        )
        if self._integrated:
            self.back_button.setVisible(available)
            self._icon.show_back(
                available, animate=self.isVisible() and not prefers_reduced_motion()
            )
        else:
            self.back_button.setVisible(True)


class TitleBar:
    """Use the platform title bar where available, with a Qt toolbar fallback."""

    def __init__(self, window: QMainWindow, request_back: Callable[[], None]) -> None:
        self._window = window
        self._request_back = request_back
        self._qt: _QtTitleBar | None = None
        self._toolbar: QToolBar | None = None
        self._mac: MacTitleBar | None = None
        self._mac_refresh: QTimer | None = None
        self._windows: WindowsTitleBar | None = None
        self._back_available = False

    def install(self) -> None:
        platform = QGuiApplication.platformName()
        if sys.platform == "darwin" and platform == "cocoa":
            from .titlebar_macos import MacTitleBar

            mac = MacTitleBar(self._window, self._request_back)
            if mac.install():
                self._mac = mac
                self._mac_refresh = QTimer(self._window)
                self._mac_refresh.setSingleShot(True)
                self._mac_refresh.timeout.connect(self._refresh_mac_window)
                return

        bar = _QtTitleBar(self._window, self._request_back)
        self._qt = bar
        if sys.platform == "win32" and platform == "windows":
            from .titlebar_windows import WindowsTitleBar

            self._windows = WindowsTitleBar(self._window, bar, self._on_windows_fallback)
            if self._windows.install():
                return
            self._windows = None
        self._install_toolbar(bar)

    def _install_toolbar(self, bar: _QtTitleBar) -> None:
        toolbar = QToolBar(self._window)
        toolbar.setObjectName("mainWindowNavigationToolBar")
        toolbar.setMovable(False)
        toolbar.setFloatable(False)
        toolbar.setAllowedAreas(Qt.ToolBarArea.TopToolBarArea)
        toolbar.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)
        toolbar.toggleViewAction().setVisible(False)
        toolbar.setMinimumHeight(_TOOLBAR_HEIGHT)
        self._toolbar = toolbar
        self._apply_toolbar_theme()
        bar.setParent(toolbar)
        # QWidgetAction inherits the row's explicit hidden state from fullscreen.
        toolbar.addWidget(bar).setVisible(True)
        self._window.addToolBar(Qt.ToolBarArea.TopToolBarArea, toolbar)

    def _apply_toolbar_theme(self) -> None:
        if self._toolbar is not None:
            self._toolbar.setStyleSheet(
                f"QToolBar#mainWindowNavigationToolBar {{ background: {PALETTE.titlebar}; "
                "border: 0; spacing: 0; padding: 0; }"
            )

    def _on_windows_fallback(self) -> None:
        self._windows = None
        if self._qt is not None:
            self._qt.set_integrated(False)
            self._install_toolbar(self._qt)

    def _refresh_mac_window(self) -> None:
        if self._mac is None or not self._window.internalWinId():
            return
        if self._mac.reattach():
            return
        self._mac = None
        self._qt = _QtTitleBar(self._window, self._request_back)
        self._qt.set_back_available(self._back_available)
        self._install_toolbar(self._qt)

    def set_back_available(self, available: bool) -> None:
        if available == self._back_available:
            return
        self._back_available = available
        if self._mac is not None:
            self._mac.set_back_available(available)
        elif self._qt is not None:
            self._qt.set_back_available(available)

    def apply_theme(self) -> None:
        self._apply_toolbar_theme()
        if self._mac is not None:
            self._mac.apply_theme()
        if self._qt is not None:
            self._qt.apply_theme()
        if self._windows is not None:
            self._windows.apply_theme()

    def refresh_language(self) -> None:
        if self._mac is not None:
            self._mac.refresh()
        elif self._qt is not None:
            self._qt.refresh_language()
        if self._windows is not None:
            self._windows.refresh_language()

    def native_event(self, message: int) -> tuple[bool, int]:
        if self._windows is None:
            return False, 0
        return self._windows.native_event(message)

    def native_window_changed(self, handle: int) -> None:
        if self._windows is not None:
            self._windows.native_window_changed(handle)
        elif self._mac is not None and self._mac_refresh is not None and handle:
            # Qt must finish creating and attaching the new Cocoa view first.
            self._mac_refresh.start()
