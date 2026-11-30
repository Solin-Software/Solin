"""Integrate the main window's Back action with the AppKit title bar."""

from __future__ import annotations

from collections.abc import Callable
from ctypes import c_void_p
from functools import cache
import logging
import sys
from typing import Any
from weakref import ref

from PySide6.QtCore import QThread
from PySide6.QtWidgets import QApplication, QMainWindow
from shiboken6 import isValid

from solin.styles.theme import current_theme_scheme
from solin.ui.shell_metrics import NAVIGATION_RAIL_WIDTH

from .titlebar import back_label, back_tooltip


log = logging.getLogger(__name__)

_TOOLBAR_ID = "solin.main-window"
_ITEM_ID = "solin.main-window.navigation"


def _load_appkit() -> tuple[Any, Any]:
    if sys.platform != "darwin":
        raise RuntimeError("AppKit is only available on macOS")
    import AppKit
    import objc

    return AppKit, objc


@cache
def _delegate_type() -> Any:
    AppKit, objc = _load_appkit()

    class SolinTitleBarDelegate(  # type: ignore[misc]
        AppKit.NSObject,
        protocols=[objc.protocolNamed("NSToolbarDelegate")],  # type: ignore[call-arg]
    ):
        def toolbarAllowedItemIdentifiers_(self, toolbar):
            return [_ITEM_ID]

        def toolbarDefaultItemIdentifiers_(self, toolbar):
            return [_ITEM_ID]

        def toolbar_itemForItemIdentifier_willBeInsertedIntoToolbar_(
            self, toolbar, identifier, will_insert
        ):
            return self.item if identifier == _ITEM_ID else None

        @objc.IBAction
        def navigateBack_(self, sender):
            adapter = self.adapter()
            if adapter is not None and adapter._back_available:
                try:
                    adapter._request_back()
                except Exception:  # noqa: BLE001 - keep Python exceptions out of the AppKit callback
                    log.exception("Failed to navigate back from the macOS title bar")

    return SolinTitleBarDelegate


def _refresh_item_label(item: Any, button: Any) -> None:
    label = back_label()
    tooltip = back_tooltip()
    item.setLabel_(label)
    item.setToolTip_(tooltip)
    button.setToolTip_(tooltip)
    button.setAccessibilityLabel_(label)


def _apply_window_appearance(AppKit: Any, native_window: Any) -> None:
    name = (
        AppKit.NSAppearanceNameDarkAqua
        if current_theme_scheme() == "dark"
        else AppKit.NSAppearanceNameAqua
    )
    appearance = AppKit.NSAppearance.appearanceNamed_(name)
    if appearance is not None:
        native_window.setAppearance_(appearance)


def _cocoa_window(objc: Any, handle: int) -> Any:
    if not handle:
        return None
    view = objc.objc_object(c_void_p=c_void_p(handle))
    native_window = view.window()
    if native_window is not None and native_window.contentView() is view:
        return native_window
    return None


def _make_toolbar(adapter: MacTitleBar) -> tuple[Any, Any]:
    AppKit, _objc = _load_appkit()

    symbol = AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_(
        "arrow.backward", None
    )
    if symbol is None:
        raise RuntimeError("AppKit could not load the Back symbol")

    button = AppKit.NSButton.buttonWithImage_target_action_(symbol, None, None)
    button.setBezelStyle_(AppKit.NSBezelStyleToolbar)
    button.setRefusesFirstResponder_(True)
    button.setEnabled_(adapter._back_available)
    button.setTranslatesAutoresizingMaskIntoConstraints_(False)

    # AppKit measures the toolbar item's view. Give that view the rail width
    # and let the button's intrinsic size determine the height.
    item_view = AppKit.NSView.alloc().initWithFrame_(
        AppKit.NSMakeRect(0, 0, NAVIGATION_RAIL_WIDTH, button.intrinsicContentSize().height)
    )
    item_view.setTranslatesAutoresizingMaskIntoConstraints_(False)
    item_view.addSubview_(button)
    AppKit.NSLayoutConstraint.activateConstraints_([
        item_view.widthAnchor().constraintEqualToConstant_(NAVIGATION_RAIL_WIDTH),
        button.leadingAnchor().constraintEqualToAnchor_(item_view.leadingAnchor()),
        button.trailingAnchor().constraintEqualToAnchor_(item_view.trailingAnchor()),
        button.topAnchor().constraintEqualToAnchor_(item_view.topAnchor()),
        button.bottomAnchor().constraintEqualToAnchor_(item_view.bottomAnchor()),
    ])

    item = AppKit.NSToolbarItem.alloc().initWithItemIdentifier_(_ITEM_ID)
    item.setView_(item_view)
    item.setBordered_(True)
    item.setNavigational_(True)
    item.setAutovalidates_(False)
    item.setEnabled_(adapter._back_available)
    _refresh_item_label(item, button)

    delegate = _delegate_type().alloc().init()
    delegate.adapter = ref(adapter)
    delegate.item = item
    delegate.button = button
    item.setTarget_(delegate)
    item.setAction_("navigateBack:")
    button.setTarget_(delegate)
    button.setAction_("navigateBack:")

    toolbar = AppKit.NSToolbar.alloc().initWithIdentifier_(_TOOLBAR_ID)
    toolbar.setAllowsUserCustomization_(False)
    toolbar.setAutosavesConfiguration_(False)
    toolbar.setDisplayMode_(AppKit.NSToolbarDisplayModeIconOnly)
    toolbar.setDelegate_(delegate)
    return toolbar, delegate


class MacTitleBar:
    def __init__(self, window: QMainWindow, request_back: Callable[[], None]) -> None:
        self._window = ref(window)
        self._request_back = request_back
        self._back_available = False
        self._toolbar: Any = None
        self._delegate: Any = None

    def install(self) -> bool:
        """Install on the existing Cocoa window before it is shown."""
        if (
            sys.platform != "darwin"
            or QApplication.platformName() != "cocoa"
            or not QThread.isMainThread()
        ):
            return False
        window = self._window()
        if window is None or not isValid(window) or not window.isWindow():
            return False
        if self._toolbar is not None:
            return True
        # Only the Cocoa QPA backend exposes an NSView through QWidget.winId().
        if not self._attach(int(window.winId())):
            return False
        window.destroyed.connect(self._release_native)
        return True

    def reattach(self) -> bool:
        """Restore navigation if Qt has recreated its Cocoa window."""
        if not QThread.isMainThread():
            return False
        window = self._window()
        if window is not None and isValid(window) and self._attach(int(window.internalWinId())):
            return True
        self._release_native()
        return False

    def _attach(self, handle: int) -> bool:
        try:
            AppKit, objc = _load_appkit()
            native_window = _cocoa_window(objc, handle)
            if native_window is None:
                return False
            installed_toolbar = native_window.toolbar()
            if installed_toolbar is not None:
                return installed_toolbar is self._toolbar

            toolbar, delegate = _make_toolbar(self)
            previous_style = native_window.toolbarStyle()
            previous_appearance = native_window.appearance()
            try:
                native_window.setToolbarStyle_(AppKit.NSWindowToolbarStyleUnifiedCompact)
                native_window.setToolbar_(toolbar)
                _apply_window_appearance(AppKit, native_window)
            except Exception:  # noqa: BLE001 - restore the existing window on a partial installation
                native_window.setToolbar_(None)
                native_window.setToolbarStyle_(previous_style)
                native_window.setAppearance_(previous_appearance)
                raise
        except Exception:  # noqa: BLE001 - give the host its Qt fallback on a bridge/setup failure
            log.warning("Could not install the macOS title bar", exc_info=True)
            return False

        self._release_native()
        self._toolbar = toolbar
        self._delegate = delegate
        return True

    def set_back_available(self, available: bool) -> None:
        if available == self._back_available:
            return
        self._back_available = available
        if self._delegate is not None:
            self._delegate.item.setEnabled_(available)
            self._delegate.button.setEnabled_(available)

    def apply_theme(self) -> None:
        window = self._window()
        if (
            self._toolbar is None or window is None or not isValid(window)
            or not QThread.isMainThread()
        ):
            return
        try:
            AppKit, objc = _load_appkit()
            native_window = _cocoa_window(objc, int(window.internalWinId()))
            if native_window is not None and native_window.toolbar() is self._toolbar:
                _apply_window_appearance(AppKit, native_window)
        except Exception:  # noqa: BLE001 - keep native appearance failure non-fatal
            log.debug("Could not update macOS title bar appearance", exc_info=True)

    def refresh(self) -> None:
        if self._delegate is not None:
            _refresh_item_label(self._delegate.item, self._delegate.button)

    def _release_native(self) -> None:
        delegate, toolbar = self._delegate, self._toolbar
        self._delegate = None
        self._toolbar = None
        if delegate is not None:
            delegate.item.setTarget_(None)
            delegate.button.setTarget_(None)
        if toolbar is not None:
            toolbar.setDelegate_(None)
