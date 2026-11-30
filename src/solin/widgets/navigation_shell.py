"""Widget composition and interaction for the main window's navigation rail."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtCore import QAbstractAnimation, QEasingCurve, QRect, QSize, Qt, QVariantAnimation, Signal
from PySide6.QtGui import (
    QColor, QFocusEvent, QGuiApplication, QKeyEvent, QKeySequence, QMouseEvent, QPainter,
    QShortcut,
)
from PySide6.QtWidgets import QStyle, QStyleOptionToolButton, QToolButton, QVBoxLayout, QWidget

from solin.controllers.main_window_nav import COLLAPSE_SIDEBAR_SOURCE, EXPAND_SIDEBAR_SOURCE
from solin.styles.icons import ICON_MENU, make_icon
from solin.styles.theme import PALETTE
from solin.ui.motion import prefers_reduced_motion
from solin.ui.shell_metrics import (
    NAVIGATION_ICON_SIZE, NAVIGATION_PANEL_WIDTH, NAVIGATION_RAIL_WIDTH, NAVIGATION_SCRIM_ALPHA,
)

if TYPE_CHECKING:
    from solin.ui.navigation_scrim_macos import CocoaNavigationScrim
    from solin.widgets.navigation_sidebar import NavigationSidebar


_HEADER_HEIGHT = 52
_TRANSITION_MS = 180


class _MenuToggle(QToolButton):
    """Show the focus outline only for keyboard navigation."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._keyboard_focus = False

    @property
    def has_keyboard_focus(self) -> bool:
        return self.hasFocus() and self._keyboard_focus

    def focusInEvent(self, event: QFocusEvent) -> None:
        if event.reason() != Qt.FocusReason.ActiveWindowFocusReason:
            self._keyboard_focus = event.reason() in (
                Qt.FocusReason.TabFocusReason,
                Qt.FocusReason.BacktabFocusReason,
                Qt.FocusReason.ShortcutFocusReason,
            )
        super().focusInEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self._keyboard_focus:
            self._keyboard_focus = False
            self.update()
        super().mousePressEvent(event)

    @staticmethod
    def _button_key(event: QKeyEvent) -> QKeyEvent:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and event.modifiers() in (
            Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.KeypadModifier,
        ):
            return QKeyEvent(
                event.type(), Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier,
                " ", event.isAutoRepeat(), event.count(),
            )
        return event

    def keyPressEvent(self, event: QKeyEvent) -> None:
        activation = self._button_key(event)
        super().keyPressEvent(activation)
        event.setAccepted(activation.isAccepted())
        if event.isAccepted() and self.isDown() and not self._keyboard_focus:
            self._keyboard_focus = True
            self.update()

    def keyReleaseEvent(self, event: QKeyEvent) -> None:
        activation = self._button_key(event)
        super().keyReleaseEvent(activation)
        event.setAccepted(activation.isAccepted())

    def initStyleOption(self, option: QStyleOptionToolButton) -> None:
        super().initStyleOption(option)
        if not self._keyboard_focus:
            option.state &= ~QStyle.StateFlag.State_HasFocus


class _Scrim(QWidget):
    dismissed = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._pressed_button = Qt.MouseButton.NoButton

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.fillRect(event.rect(), QColor(0, 0, 0, NAVIGATION_SCRIM_ALPHA))

    def mousePressEvent(self, event) -> None:
        self._pressed_button = event.button()
        event.accept()

    def mouseReleaseEvent(self, event) -> None:
        event.accept()
        if event.button() != self._pressed_button:
            return
        self._pressed_button = Qt.MouseButton.NoButton
        host = self.parentWidget()
        if host is not None and host.childAt(self.mapToParent(event.position())) is self:
            self.dismissed.emit()

    def hideEvent(self, event) -> None:
        self._pressed_button = Qt.MouseButton.NoButton
        super().hideEvent(event)

    def wheelEvent(self, event) -> None:
        event.accept()


class NavigationShell(QWidget):
    """Reserve the rail in the layout and animate only the overlaid panel.

    expanded_changed brackets the visible overlay, including its closing frames.
    Native browser views and separately composited toolbars can use this signal
    to coordinate occlusion with their other owners.
    """

    expanded_changed = Signal(bool)

    def __init__(
        self,
        content: QWidget,
        panel: NavigationSidebar,
        *,
        translate: Callable[[str], str],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._translate = translate
        self._content = content
        self._panel = panel
        self._bottom_dock: QWidget | None = None
        self._overlay_active = False

        cocoa = QGuiApplication.platformName() == "cocoa"
        layout = QVBoxLayout(self)
        layout.setContentsMargins(NAVIGATION_RAIL_WIDTH, 0, 0, 0)
        layout.setSpacing(0)
        self._content_layout = layout
        if cocoa:
            # One native stacking group for the page, toolbar and dock. A
            # surface mounted later must still be below the AppKit scrim.
            workspace = QWidget(self)
            layout.addWidget(workspace)
            self._content_layout = QVBoxLayout(workspace)
            self._content_layout.setContentsMargins(0, 0, 0, 0)
            self._content_layout.setSpacing(0)

        self._toggle = _MenuToggle(self)
        self._toggle.setFixedSize(NAVIGATION_RAIL_WIDTH, _HEADER_HEIGHT)
        self._toggle.setIconSize(QSize(NAVIGATION_ICON_SIZE, NAVIGATION_ICON_SIZE))
        self._toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self._toggle.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._toggle.setCheckable(True)
        self._toggle.toggled.connect(self._set_expanded)
        self._scrim: _Scrim | None = None
        self._cocoa_scrim: CocoaNavigationScrim | None = None
        if cocoa:
            from solin.ui.navigation_scrim_macos import CocoaNavigationScrim

            self._cocoa_scrim = CocoaNavigationScrim(self.dismiss)
            self.destroyed.connect(self._cocoa_scrim.hide)
        elif panel.native_view is None:
            self._scrim = _Scrim(self)
            self._scrim.setAttribute(Qt.WidgetAttribute.WA_NoMousePropagation)
            self._scrim.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)
            self._scrim.dismissed.connect(self.dismiss)
            self._scrim.hide()
        panel.setParent(self)
        self._content_layout.addWidget(content, stretch=1)
        panel.dismiss_requested.connect(self.dismiss)
        panel.escape_requested.connect(self._dismiss_with_keyboard)
        panel.focus_boundary_reached.connect(self._handle_native_focus_boundary)

        self._escape = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self._escape.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._escape.setEnabled(False)
        self._escape.activated.connect(self._dismiss_with_keyboard)
        self.expanded_changed.connect(self._escape.setEnabled)

        self._animation = QVariantAnimation(self)
        self._animation.setStartValue(0.0)
        self._animation.setEndValue(1.0)
        self._animation.setDuration(_TRANSITION_MS)
        self._animation.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self._animation.valueChanged.connect(self._layout_panel)
        self._animation.finished.connect(self._finish_transition)

        self._layout_overlays()
        self.retranslate()
        self.apply_theme()

    def is_expanded(self) -> bool:
        return self._overlay_active

    def add_bottom_dock(self, widget: QWidget) -> None:
        self._bottom_dock = widget
        self._content_layout.addWidget(widget)

    def dismiss(self, focus_reason: Qt.FocusReason = Qt.FocusReason.OtherFocusReason) -> None:
        if self.is_expanded():
            if not self._toggle.isChecked():
                self._panel.return_focus_to_host()
            self._toggle.setChecked(False)
            self._toggle.setFocus(focus_reason)

    def _dismiss_with_keyboard(self) -> None:
        self.dismiss(Qt.FocusReason.ShortcutFocusReason)

    def _focus_toggle(self, reason: Qt.FocusReason) -> None:
        self._panel.return_focus_to_host()
        self._toggle.setFocus(reason)

    def _handle_native_focus_boundary(self, forward: bool) -> None:
        if self._toggle.isChecked():
            reason = Qt.FocusReason.TabFocusReason if forward else Qt.FocusReason.BacktabFocusReason
            self._focus_toggle(reason)
        else:
            self._panel.return_focus_to_host()
            self.focusNextPrevChild(forward)

    def close_for_navigation(self) -> None:
        if not self._toggle.isChecked():
            self._panel.return_focus_to_host()
        self._toggle.setChecked(False)

    def _set_toggle_label(self) -> None:
        source = COLLAPSE_SIDEBAR_SOURCE if self._toggle.isChecked() else EXPAND_SIDEBAR_SOURCE
        label = self._translate(source)
        self._toggle.setAccessibleName(label)
        self._toggle.setToolTip(label)

    def retranslate(self) -> None:
        self._set_toggle_label()
        self._panel.retranslate()

    def apply_theme(self) -> None:
        self._panel.apply_theme()
        self._toggle.setIcon(make_icon(ICON_MENU, 64, PALETTE.text_secondary))
        self._toggle.setStyleSheet(
            f"QToolButton {{background: {PALETTE.surface}; border: 1px solid transparent;"
            f"border-right-color: {PALETTE.border}; border-bottom-color: {PALETTE.border};}}"
            f"QToolButton:hover {{background: {PALETTE.surface_hover};}}"
            f"QToolButton:pressed {{background: {PALETTE.surface_hover_strong};}}"
            f"QToolButton:focus {{border: 2px solid {PALETTE.accent};}}"
        )

    def _set_expanded(self, expanded: bool) -> None:
        opening = expanded and not self.is_expanded()
        if opening:
            self._overlay_active = True
            if self._scrim is not None:
                self._layout_scrim()
                self._scrim.show()
                self._scrim.raise_()
            self._panel.set_overlay_active(True)
            self._show_cocoa_scrim()
        self._set_toggle_label()
        if expanded:
            reason = (
                Qt.FocusReason.TabFocusReason
                if self._toggle.has_keyboard_focus
                else Qt.FocusReason.OtherFocusReason
            )
            self._panel.focus_current(reason)
        else:
            self._panel.return_focus_to_host()

        direction = QAbstractAnimation.Direction
        self._animation.setDirection(direction.Forward if expanded else direction.Backward)
        if prefers_reduced_motion():
            self._animation.stop()
            self._animation.setCurrentTime(self._animation.duration() if expanded else 0)
            self._finish_transition()
        elif self._animation.state() == QAbstractAnimation.State.Stopped:
            self._animation.start()
        if opening:
            self.expanded_changed.emit(True)

    def _finish_transition(self) -> None:
        if not self._toggle.isChecked() and self.is_expanded():
            self._overlay_active = False
            if self._scrim is not None:
                self._scrim.hide()
            if self._cocoa_scrim is not None:
                self._cocoa_scrim.hide()
            self._panel.set_overlay_active(False)
            self.expanded_changed.emit(False)

    def focusNextPrevChild(self, next: bool) -> bool:  # noqa: N802
        if self._toggle.isChecked():
            reason = Qt.FocusReason.TabFocusReason if next else Qt.FocusReason.BacktabFocusReason
            if self._toggle.hasFocus():
                self._panel.focus_edge(next)
            else:
                self._toggle.setFocus(reason)
            return True
        self._order_bottom_dock_focus()
        return super().focusNextPrevChild(next)

    def _order_bottom_dock_focus(self) -> None:
        dock = self._bottom_dock
        if dock is None or not dock.isVisible():
            return

        # Lazy pages can add controls to Qt's chain after the dock has mounted.
        # Keep Qt's order within both areas and move only the dock after the page.
        last_content = None
        dock_controls = []
        dock_precedes_content = False
        widget = self._toggle.nextInFocusChain()
        while widget is not None and widget is not self._toggle:
            if widget.focusPolicy() != Qt.FocusPolicy.NoFocus:
                if widget is self._content or self._content.isAncestorOf(widget):
                    last_content = widget
                    dock_precedes_content = bool(dock_controls)
                elif widget is dock or dock.isAncestorOf(widget):
                    dock_controls.append(widget)
            widget = widget.nextInFocusChain()

        if dock_precedes_content and last_content is not None:
            for control in dock_controls:
                QWidget.setTabOrder(last_content, control)
                last_content = control

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._layout_overlays()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._show_cocoa_scrim()

    def hideEvent(self, event) -> None:
        if self._cocoa_scrim is not None:
            self._cocoa_scrim.hide()
        super().hideEvent(event)

    def _show_cocoa_scrim(self) -> None:
        if self._cocoa_scrim is not None and self._overlay_active and self.isVisible():
            workspace = self._content_layout.parentWidget()
            assert workspace is not None
            self._cocoa_scrim.show(workspace, self._panel)

    def _layout_overlays(self) -> None:
        self._layout_scrim()
        header_height = self._toggle.height()
        bounds = QRect(
            0, header_height, self._drawer_width_at(self._animation.currentValue()),
            max(0, self.height() - header_height),
        )
        self._panel.layout_overlay(bounds, self._maximum_drawer_width())

    def _layout_scrim(self) -> None:
        if self._scrim is not None:
            rail_width = NAVIGATION_RAIL_WIDTH
            self._scrim.setGeometry(rail_width, 0, max(0, self.width() - rail_width), self.height())

    def _maximum_drawer_width(self) -> int:
        return max(NAVIGATION_RAIL_WIDTH, min(self.width(), NAVIGATION_PANEL_WIDTH))

    def _drawer_width_at(self, progress: float) -> int:
        rail_width = NAVIGATION_RAIL_WIDTH
        return round(rail_width + (self._maximum_drawer_width() - rail_width) * progress)

    def _layout_panel(self, progress: float) -> None:
        self._panel.set_drawer_width(self._drawer_width_at(progress))
