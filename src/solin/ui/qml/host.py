from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any, cast
from weakref import ReferenceType, ref

from PySide6.QtCore import QCoreApplication, QEvent, QObject, QTimer, Qt, Slot
from PySide6.QtGui import QColor, QCursor, QEnterEvent, QGuiApplication, QMouseEvent, QSurfaceFormat
from PySide6.QtQuick import QQuickItem, QQuickView
from PySide6.QtQuickControls2 import QQuickStyle
from PySide6.QtQuickWidgets import QQuickWidget
from PySide6.QtWidgets import QWidget
from shiboken6 import isValid

from solin.styles.theme import PALETTE, QML_THEME
from solin.ui.helpers import QmlPointerCursorState
from solin.ui.qml.loader import QML_MODULE_URI, QmlLoadHandle

_QML_CONTROLS_STYLE = "Basic"


class _EmbeddedPointerEventFilter(QObject):
    """Map embedded input and reconcile exits lost at native ancestor boundaries."""

    def __init__(self, widget: QQuickWidget) -> None:
        super().__init__(widget)
        # The Qt parent tree owns ancestors. Observing them must not create a
        # Python cycle back to the widget that owns this adapter.
        self._ancestors: tuple[ReferenceType[QWidget], ...] = ()
        self._pending_exit = False
        self._capture_application: QCoreApplication | None = None
        self._exit_timer = QTimer(self)
        self._exit_timer.setSingleShot(True)
        self._exit_timer.timeout.connect(self._reconcile_exit)
        widget.installEventFilter(self)
        self._observe_ancestors(widget)

    def _observe_ancestors(self, widget: QQuickWidget) -> None:
        self._cancel_exit()
        for reference in self._ancestors:
            ancestor = reference()
            if ancestor is not None and isValid(ancestor):
                ancestor.removeEventFilter(self)
        ancestors = []
        ancestor = None if widget.isWindow() else widget.parentWidget()
        while ancestor is not None:
            ancestors.append(ref(ancestor))
            ancestor.installEventFilter(self)
            if ancestor.isWindow():
                break
            ancestor = ancestor.parentWidget()
        self._ancestors = tuple(ancestors)

    def _cancel_exit(self) -> None:
        self._pending_exit = False
        self._exit_timer.stop()
        if self._capture_application is not None:
            self._capture_application.removeEventFilter(self)
            self._capture_application = None

    @Slot()
    def _reconcile_exit(self) -> None:
        widget = self.parent()
        if not isinstance(widget, QQuickWidget) or not self._pending_exit:
            return
        # Captured input completes through its normal release path. A pending
        # exit is reconsidered on release/ungrab, without polling during a drag.
        if QGuiApplication.mouseButtons() != Qt.MouseButton.NoButton or QWidget.mouseGrabber():
            # A popup or another surface can take capture before releasing it.
            # Observe that release only while recovery is pending, even when
            # its receiver is outside this widget's ancestor chain.
            if self._capture_application is None:
                self._capture_application = QCoreApplication.instance()
                if self._capture_application is not None:
                    self._capture_application.installEventFilter(self)
            return
        self._cancel_exit()
        if not widget.isVisible() or not widget.underMouse():
            return
        position = QCursor.pos()
        if widget.rect().contains(widget.mapFromGlobal(position)) and all(
            ancestor.rect().contains(ancestor.mapFromGlobal(position))
            for reference in self._ancestors
            if (ancestor := reference()) is not None and isValid(ancestor)
        ):
            return
        # QWidgetWindow can replace its last receiver with the outer native
        # window before the ancestor's Leave arrives. Preserve QQuickWidget's
        # own exit dispatch and cursor cleanup instead of bypassing its filters.
        QCoreApplication.sendEvent(widget, QEvent(QEvent.Type.Leave))

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        widget = self.parent()
        if not isinstance(widget, QQuickWidget):
            return False
        event_type = event.type()
        if watched is not widget and not any(watched is reference() for reference in self._ancestors):
            if self._pending_exit and event_type in (
                QEvent.Type.MouseButtonRelease, QEvent.Type.UngrabMouse,
            ):
                self._exit_timer.start(0)
            return False
        if event_type == QEvent.Type.ParentChange:
            self._observe_ancestors(widget)
        elif event_type == QEvent.Type.Hide:
            self._cancel_exit()
        elif watched is widget and event_type in (QEvent.Type.Enter, QEvent.Type.Leave):
            self._cancel_exit()
        elif event_type == QEvent.Type.Leave and widget.underMouse():
            self._pending_exit = True
            self._exit_timer.start(0)
        elif self._pending_exit and event_type in (
            QEvent.Type.MouseButtonRelease, QEvent.Type.UngrabMouse,
        ):
            self._exit_timer.start(0)
        if (
            isinstance(event, QEnterEvent)
            and watched is widget
            and event.scenePosition() != event.position()
        ):
            # QQuickWidget maps MouseMove to local scene coordinates, but Qt
            # 6.11.1 forwards Enter with the parent window's scenePosition.
            mapped = QEnterEvent(
                event.position(), event.position(), event.globalPosition(), event.pointingDevice()
            )
            mapped.setTimestamp(event.timestamp())
            QCoreApplication.sendEvent(widget.quickWindow(), mapped)
            event.setAccepted(mapped.isAccepted())
            return True
        return False


class _TextFocusDismissFilter(QObject):
    """Dismiss marked QML text focus when a pointer press lands outside it."""

    def __init__(self, widget: QQuickWidget) -> None:
        super().__init__(widget)

    def eventFilter(self, watched, event):  # noqa: N802 - Qt override
        widget = self.parent()
        if (
            isinstance(widget, QQuickWidget)
            and watched is widget
            and event.type() == QEvent.Type.MouseButtonPress
        ):
            self._dismiss_if_outside(widget, event)
        return False

    @classmethod
    def _dismiss_if_outside(cls, widget: QQuickWidget, event: QMouseEvent) -> None:
        focus_item = widget.quickWindow().activeFocusItem()
        boundary = cls._focus_boundary(focus_item)
        if boundary is None:
            return
        local_point = boundary.mapFromScene(event.position())
        if boundary.contains(local_point):
            return
        # Clear focus on the text boundary first so modal Popup FocusScopes
        # (in Overlay.overlay) do not immediately restore focus back into it.
        if isinstance(focus_item, QQuickItem):
            focus_item.setFocus(False)
        boundary.setFocus(False)
        scope = cls._enclosing_focus_scope(boundary)
        if scope is not None:
            scope.forceActiveFocus(Qt.FocusReason.MouseFocusReason)
            return
        root = widget.rootObject()
        if isinstance(root, QQuickItem):
            root.forceActiveFocus(Qt.FocusReason.MouseFocusReason)

    @staticmethod
    def _enclosing_focus_scope(boundary: QQuickItem) -> QQuickItem | None:
        current = boundary.parentItem()
        while isinstance(current, QQuickItem):
            if current.isFocusScope():
                return current
            current = current.parentItem()
        return None

    @staticmethod
    def _focus_boundary(item: QQuickItem | None) -> QQuickItem | None:
        current = item
        while isinstance(current, QQuickItem):
            if bool(current.property("dismissTextFocusBoundary")):
                return current
            current = current.parentItem()
        return None


class _PointerCursorBridge(QObject):
    """Apply QML pointer hints to every native window owned by a QQuickWidget."""

    def __init__(self, widget: QQuickWidget) -> None:
        super().__init__(widget)
        self._widget = widget
        self._state = QmlPointerCursorState(widget)
        widget.installEventFilter(self)

    @Slot()
    def enter(self) -> None:
        self._state.enter()

    @Slot()
    def exit(self) -> None:
        self._state.exit()

    def eventFilter(self, watched, event):  # noqa: N802 - Qt override
        widget = getattr(self, "_widget", None)
        state = getattr(self, "_state", None)
        if (
            widget is not None
            and state is not None
            and watched is widget
            and event.type() == QEvent.Type.Leave
        ):
            state.reset()
        return False


def current_qml_theme() -> dict[str, Any]:
    return dict(QML_THEME)


def configure_qml_controls_style() -> None:
    """Use a customisable Qt Quick Controls style for all Solin QML surfaces."""
    os.environ["QT_QUICK_CONTROLS_STYLE"] = _QML_CONTROLS_STYLE
    if QQuickStyle.name().casefold() != _QML_CONTROLS_STYLE.casefold():
        QQuickStyle.setStyle(_QML_CONTROLS_STYLE)


def apply_qml_theme(
    host: QQuickWidget | QQuickView,
    *,
    clear_color: QColor | str | None = None,
) -> None:
    configure_qml_controls_style()
    host.rootContext().setContextProperty("appTheme", current_qml_theme())
    _set_clear_color(host, clear_color if clear_color is not None else PALETTE.bg0)


def _set_clear_color(host: QQuickWidget | QQuickView, clear_color: QColor | str) -> None:
    color = clear_color if isinstance(clear_color, QColor) else QColor(clear_color)
    if isinstance(host, QQuickWidget):
        host.setClearColor(color)
    else:
        host.setColor(color)


def configure_qml_host(
    widget: QQuickWidget | QQuickView,
    *,
    type_name: str,
    clear_color: QColor | str,
    module_uri: str = QML_MODULE_URI,
    context_properties: Mapping[str, Any] | None = None,
    image_providers: Mapping[str, Any] | None = None,
    mouse_tracking: bool = False,
    accept_drops: bool | None = None,
    resize_to_root: bool = True,
    alpha_buffer_size: int = 8,
    defer_load: bool = False,
    dismiss_text_focus_on_pointer_press: bool = False,
) -> QmlLoadHandle:
    configure_qml_controls_style()
    surface_format = QSurfaceFormat()
    surface_format.setAlphaBufferSize(alpha_buffer_size)
    widget.setFormat(surface_format)
    pointer_cursor = None
    _set_clear_color(widget, clear_color)
    if isinstance(widget, QQuickWidget):
        pointer_filter = _EmbeddedPointerEventFilter(widget)
        cast(Any, widget)._qml_pointer_event_filter = pointer_filter
        widget.setMouseTracking(mouse_tracking)
        if mouse_tracking:
            pointer_cursor = _PointerCursorBridge(widget)
            cast(Any, widget)._qml_pointer_cursor_bridge = pointer_cursor
        if dismiss_text_focus_on_pointer_press:
            focus_filter = _TextFocusDismissFilter(widget)
            widget.installEventFilter(focus_filter)
            cast(Any, widget)._qml_text_focus_dismiss_filter = focus_filter
        if accept_drops is not None:
            widget.setAcceptDrops(accept_drops)
        if resize_to_root:
            widget.setResizeMode(QQuickWidget.ResizeMode.SizeRootObjectToView)
    elif resize_to_root:
        widget.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)

    engine = widget.engine()
    for name, provider in (image_providers or {}).items():
        engine.addImageProvider(name, provider)

    context = widget.rootContext()
    merged_context: dict[str, Any] = {"appTheme": current_qml_theme()}
    if pointer_cursor is not None:
        merged_context["appPointerCursor"] = pointer_cursor
    merged_context.update(context_properties or {})
    for name, value in merged_context.items():
        context.setContextProperty(name, value)

    handle = QmlLoadHandle(widget, module_uri, type_name, asynchronous=defer_load)
    if not defer_load:
        handle.start()
    return handle
