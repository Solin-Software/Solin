"""Qt Widgets adapter for the navigation panel below the menu toggle."""

from __future__ import annotations

from collections.abc import Callable
from html import escape
from typing import Protocol, cast

from PySide6.QtCore import QEvent, QMetaObject, QObject, QPointF, QRect, Qt, Signal, SignalInstance, Slot
from PySide6.QtGui import QColor, QFocusEvent, QGuiApplication, QHideEvent, QKeyEvent, QRegion
from PySide6.QtQuick import QQuickItem, QQuickView, QQuickWindow
from PySide6.QtQuickWidgets import QQuickWidget
from PySide6.QtWidgets import QToolTip, QWidget
from shiboken6 import isValid

from solin.controllers.main_window_nav import NAV_ITEMS, SWITCH_PROFILE_SOURCE
from solin.styles.theme import PALETTE
from solin.ui.helpers import avatar_colors, initials
from solin.ui.qml.host import apply_qml_theme, configure_qml_host
from solin.ui.qml.loader import QML_SHELL_MODULE_URI
from solin.ui.qml.svg_icons import SvgIconProvider
from solin.ui.shell_metrics import (
    NAVIGATION_ICON_SIZE, NAVIGATION_PANEL_WIDTH, NAVIGATION_RAIL_WIDTH, NAVIGATION_SCRIM_ALPHA,
)


class _SidebarActions(Protocol):
    """Signals and method supplied by the loaded QML type."""

    pageRequested: SignalInstance
    profileRequested: SignalInstance
    dismissRequested: SignalInstance
    tooltipRequested: SignalInstance
    tooltipDismissed: SignalInstance

    def focusCurrent(self, reason: int) -> None: ...
    def focusEdge(self, forward: bool, reason: int) -> None: ...
    def atFocusBoundary(self, forward: bool) -> bool: ...


class _WindowsSidebarView(QQuickView):
    def __init__(self) -> None:
        if QGuiApplication.platformName() != "windows":
            raise ValueError("The native sidebar overlay requires the Windows Qt platform")
        from ctypes import WinDLL
        from ctypes.wintypes import HWND

        super().__init__()
        self._entry_reason: Qt.FocusReason | None = None
        self._get_native_focus = WinDLL("user32").GetFocus
        self._get_native_focus.argtypes = []
        self._get_native_focus.restype = HWND

    def activate_from_widget(self, reason: Qt.FocusReason) -> None:
        self.cancel_activation()
        if not self.isVisible():
            return
        self.requestActivate()
        # Windows sets HWND focus synchronously, while Qt can dispatch FocusIn
        # later. Only carry the reason for a handoff that Windows accepted.
        if not self.has_native_focus():
            return
        self._entry_reason = reason
        if QGuiApplication.focusWindow() is self:
            self._apply_entry_reason()

    def has_native_focus(self) -> bool:
        return self.isVisible() and self._get_native_focus() == self.winId()

    def cancel_activation(self) -> None:
        self._entry_reason = None

    def focusInEvent(self, event: QFocusEvent) -> None:
        super().focusInEvent(event)
        self._apply_entry_reason()

    def focusOutEvent(self, event: QFocusEvent) -> None:
        self.cancel_activation()
        super().focusOutEvent(event)

    def hideEvent(self, event: QHideEvent) -> None:
        self.cancel_activation()
        super().hideEvent(event)

    def _apply_entry_reason(self) -> None:
        reason, self._entry_reason = self._entry_reason, None
        item = self.activeFocusItem()
        if reason is not None and item is not None and self.has_native_focus():
            # Native activation reports ActiveWindowFocusReason. Keep the QWidget
            # chain's reason on the control selected for this focus handoff.
            item.setProperty("focusReason", reason.value)


class NavigationSidebar(QWidget):
    """Render one sidebar scene in the surface supplied by the windowing backend."""

    page_requested = Signal(int)
    profile_requested = Signal()
    dismiss_requested = Signal()
    escape_requested = Signal()
    focus_boundary_reached = Signal(bool)

    def __init__(
        self,
        parent: QWidget | None,
        *,
        active_profile_id: str,
        active_profile_name: str,
        translate: Callable[[str], str],
        native_overlay: bool = False,
    ) -> None:
        super().__init__(parent)
        self._translate = translate
        self._shown_tooltip = ""
        self._tooltip_focus_connection: QMetaObject.Connection | None = None
        self._items = tuple(NAV_ITEMS)
        key = active_profile_id or active_profile_name
        icons = {str(int(item.page)): item.icon for item in self._items}
        provider = SvgIconProvider(icons, default_icon=next(iter(icons)))
        self._view = _WindowsSidebarView() if native_overlay else QQuickWidget(self)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._view.setInitialProperties({
            "railWidth": NAVIGATION_RAIL_WIDTH,
            "maximumDrawerWidth": NAVIGATION_PANEL_WIDTH,
            "iconSize": NAVIGATION_ICON_SIZE,
            "scrimOpacity": NAVIGATION_SCRIM_ALPHA / 255,
            "mainPages": [int(item.page) for item in self._items if not item.footer],
            "footerPages": [int(item.page) for item in self._items if item.footer],
            "labels": self._labels(),
            "switchProfileText": translate(SWITCH_PROFILE_SOURCE),
            "profileName": active_profile_name,
            "profileInitials": initials(active_profile_name),
            "avatarColors": list(avatar_colors(key)) if key else [],
            "nativeWindow": native_overlay,
        })
        if isinstance(self._view, QQuickView):
            self.setFixedWidth(NAVIGATION_RAIL_WIDTH)
            self.destroyed.connect(self._view.deleteLater)
        else:
            self._view.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.setFocusProxy(self._view)
        handle = configure_qml_host(
            self._view,
            type_name="NavigationSidebar",
            module_uri=QML_SHELL_MODULE_URI,
            clear_color=self._clear_color(),
            mouse_tracking=True,
            alpha_buffer_size=8 if native_overlay else 0,
            image_providers={"nav": provider},
        )
        if native_overlay:
            self._view.installEventFilter(self)
        root = self.root_item()
        if root is None:
            raise RuntimeError(f"Could not load navigation sidebar: {handle.failure_message}")
        self._actions = cast(_SidebarActions, root)
        self._actions.pageRequested.connect(self.page_requested)
        self._actions.profileRequested.connect(self.profile_requested)
        self._actions.dismissRequested.connect(self.dismiss_requested)
        self._actions.tooltipRequested.connect(self._show_tooltip)
        self._actions.tooltipDismissed.connect(self._hide_tooltip)
        application = QGuiApplication.instance()
        if isinstance(application, QGuiApplication):
            self._tooltip_focus_connection = application.focusWindowChanged.connect(
                self._update_tooltip_activation
            )
            self._view.destroyed.connect(self._stop_tooltip_observation)

    @property
    def native_view(self) -> _WindowsSidebarView | None:
        view = self._view
        return view if isinstance(view, _WindowsSidebarView) and isValid(view) else None

    def root_item(self) -> QQuickItem | None:
        return self._view.rootObject() if isValid(self._view) else None

    def quick_window(self) -> QQuickWindow | None:
        if not isValid(self._view):
            return None
        return self._view if isinstance(self._view, QQuickView) else self._view.quickWindow()

    def layout_overlay(self, bounds: QRect, maximum_width: int) -> None:
        root = self.root_item()
        if root is None:
            return
        self._hide_tooltip()
        root.setProperty("maximumDrawerWidth", maximum_width)
        self.setGeometry(bounds)
        if self.native_view is not None:
            root.setProperty("animatedWidth", bounds.width())
            self._sync_native_overlay()

    def _sync_native_overlay(self) -> None:
        view = self.native_view
        host = self.parentWidget()
        root = self.root_item()
        if view is None or root is None or host is None or not self.isVisible():
            return
        bounds = host.rect()
        header_height = self.y()
        root.setProperty("drawerTop", header_height)
        rail = QRegion(0, header_height, min(bounds.width(), NAVIGATION_RAIL_WIDTH),
                       max(0, bounds.height() - header_height))
        workspace = QRegion(NAVIGATION_RAIL_WIDTH, 0,
                            max(0, bounds.width() - NAVIGATION_RAIL_WIDTH), bounds.height())
        region = rail.united(workspace) if root.property("overlayActive") else rail
        if region.isEmpty():
            self._hide_tooltip()
            view.hide()
            return
        if view.parent() is None:
            host.winId()
            view.setParent(host.windowHandle())
            view.setFlags(Qt.WindowType.SubWindow | Qt.WindowType.FramelessWindowHint)
        # Keep the swapchain at the workspace size. The region changes only at
        # the ends of the transition so the compact rail leaves workspace input free.
        view.setGeometry(bounds)
        view.setMask(region)
        if not view.isVisible():
            view.show()
            view.raise_()

    def set_drawer_width(self, width: int) -> None:
        if isinstance(self._view, QQuickWidget) and isValid(self._view):
            self.resize(width, self.height())
        elif (root := self.root_item()) is not None:
            root.setProperty("animatedWidth", width)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._sync_native_overlay()
        self._update_tooltip_activation()

    def hideEvent(self, event) -> None:
        if (root := self.root_item()) is not None:
            root.setProperty("tooltipsEnabled", False)
        self._hide_tooltip()
        if (view := self.native_view) is not None:
            view.hide()
        super().hideEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._hide_tooltip()
        if isinstance(self._view, QQuickWidget) and isValid(self._view):
            self._view.setGeometry(self.rect())

    def _labels(self) -> dict[str, str]:
        return {str(int(item.page)): self._translate(item.label) for item in self._items}

    def set_current_page(self, index: int) -> None:
        if (root := self.root_item()) is not None:
            root.setProperty("currentPage", int(index))

    def set_overlay_active(self, active: bool) -> None:
        root = self.root_item()
        if root is None:
            return
        root.setProperty("overlayActive", active)
        self._sync_native_overlay()
        if active:
            if (view := self.native_view) is not None:
                if view.isVisible():
                    view.raise_()
            else:
                self.raise_()

    def return_focus_to_host(self) -> None:
        view = self.native_view
        if view is None:
            return
        view.cancel_activation()
        if view.has_native_focus() and (handle := self.window().windowHandle()) is not None:
            handle.requestActivate()

    def retranslate(self) -> None:
        if (root := self.root_item()) is not None:
            root.setProperty("labels", self._labels())
            root.setProperty("switchProfileText", self._translate(SWITCH_PROFILE_SOURCE))

    def _clear_color(self) -> QColor | str:
        return QColor(Qt.GlobalColor.transparent) if self.native_view is not None else PALETTE.surface

    def apply_theme(self) -> None:
        if isValid(self._view):
            apply_qml_theme(self._view, clear_color=self._clear_color())

    def focus_current(self, reason: Qt.FocusReason = Qt.FocusReason.TabFocusReason) -> None:
        self._focus_qml(reason)

    def focus_edge(self, forward: bool) -> None:
        reason = Qt.FocusReason.TabFocusReason if forward else Qt.FocusReason.BacktabFocusReason
        self._focus_qml(reason, forward=forward)

    def _focus_qml(self, reason: Qt.FocusReason, *, forward: bool | None = None) -> None:
        if not isValid(self._view):
            return
        view = self.native_view
        # The QWidget is a focus proxy for the native window. Apply the
        # keyboard reason only after Windows accepts the handoff.
        local_reason = reason if view is None else Qt.FocusReason.OtherFocusReason
        if not self.hasFocus():
            self.setFocus(local_reason)
        if forward is None:
            self._actions.focusCurrent(local_reason.value)
        else:
            self._actions.focusEdge(forward, local_reason.value)
        if view is not None:
            view.activate_from_widget(reason)

    def focusInEvent(self, event: QFocusEvent) -> None:
        super().focusInEvent(event)
        if self.native_view is not None and event.reason() in (
            Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason,
        ):
            reason = event.reason()
            self._focus_qml(reason, forward=reason == Qt.FocusReason.TabFocusReason)

    def eventFilter(self, watched, event) -> bool:
        if watched is self._view and event.type() == QEvent.Type.KeyPress:
            return self._route_native_key(event)
        return super().eventFilter(watched, event)

    def _route_native_key(self, event: QKeyEvent) -> bool:
        root = self.root_item()
        if root is None:
            return False
        if event.key() == Qt.Key.Key_Escape and root.property("overlayActive"):
            self.escape_requested.emit()
            return True
        if event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
            forward = event.key() == Qt.Key.Key_Tab and not (
                event.modifiers() & Qt.KeyboardModifier.ShiftModifier
            )
            if self._actions.atFocusBoundary(forward):
                self.focus_boundary_reached.emit(forward)
                return True
        return False

    def _tooltip_window_is_active(self) -> bool:
        owner = self.window().windowHandle()
        focus = QGuiApplication.focusWindow()
        while focus is not None:
            if focus is owner:
                return True
            focus = focus.parent()
        return False

    @Slot()
    def _update_tooltip_activation(self) -> None:
        if (root := self.root_item()) is not None:
            root.setProperty("tooltipsEnabled", self.isVisible() and self._tooltip_window_is_active())

    @Slot()
    def _stop_tooltip_observation(self) -> None:
        if self._tooltip_focus_connection is not None:
            QObject.disconnect(self._tooltip_focus_connection)
            self._tooltip_focus_connection = None
        self._hide_tooltip()

    @Slot(QQuickItem, str)
    def _show_tooltip(self, anchor: QQuickItem, text: str) -> None:
        if not self.isVisible() or not anchor.isVisible() or not self._tooltip_window_is_active():
            return
        # A Popup.Window cannot use the native sidebar's child HWND as a
        # transient parent. Give QToolTip the QWidget's screen and style context.
        position = anchor.mapToGlobal(QPointF(anchor.width(), anchor.height() / 2)).toPoint()
        self._shown_tooltip = f"<qt>{escape(text)}</qt>" if "<" in text or "&" in text else text
        QToolTip.showText(position, self._shown_tooltip, self)

    @Slot()
    def _hide_tooltip(self) -> None:
        if self._shown_tooltip and QToolTip.text() == self._shown_tooltip:
            QToolTip.hideText()
        self._shown_tooltip = ""
