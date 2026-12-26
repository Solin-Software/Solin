"""Attach the Back command to the NSWindow owned by Qt's Cocoa plugin."""

from __future__ import annotations

import sys
from contextlib import ExitStack
from importlib import import_module
from typing import Any, Protocol, cast

from PySide6.QtCore import QObject, Qt, SignalInstance
from PySide6.QtGui import QWindow

if sys.platform != "darwin":
    raise ImportError("The Cocoa window frame requires macOS")

# PyObjC exposes Objective-C symbols dynamically. Keep that boundary local to this adapter.
AppKit = import_module("AppKit")
objc = import_module("objc")

_BACK = "Solin.Back"
_APPEARANCES = {
    Qt.ColorScheme.Light.value: AppKit.NSAppearanceNameAqua,
    Qt.ColorScheme.Dark.value: AppKit.NSAppearanceNameDarkAqua,
}


class _Shell(Protocol):
    """Members added to the Qt window by QML."""

    canGoBackChanged: SignalInstance
    backLabelChanged: SignalInstance
    themePreferenceChanged: SignalInstance

    def back(self, reason: int) -> None: ...


class SolinBackButton(AppKit.NSButton):
    # A compact toolbar can shrink the hover bezel independently of Auto Layout.
    def setControlSize_(self, size):
        objc.super(SolinBackButton, self).setControlSize_(AppKit.NSControlSizeLarge)


def _back_button():
    button = SolinBackButton.alloc().init()
    button.setImagePosition_(AppKit.NSImageOnly)
    button.setBezelStyle_(AppKit.NSBezelStyleAccessoryBar)
    button.setShowsBorderOnlyWhileMouseInside_(True)
    symbol = AppKit.NSImageSymbolConfiguration.configurationWithPointSize_weight_(
        14, AppKit.NSFontWeightSemibold
    )
    button.setSymbolConfiguration_(symbol)
    button.setControlSize_(AppKit.NSControlSizeLarge)
    height = button.intrinsicContentSize().height
    button.heightAnchor().constraintEqualToConstant_(height).setActive_(True)
    button.widthAnchor().constraintEqualToAnchor_(button.heightAnchor()).setActive_(True)
    return button


class SolinToolbarDelegate(AppKit.NSObject):
    window: _Shell
    item: Any

    def toolbarAllowedItemIdentifiers_(self, toolbar):
        return [_BACK]

    def toolbarDefaultItemIdentifiers_(self, toolbar):
        return [_BACK]

    def toolbar_itemForItemIdentifier_willBeInsertedIntoToolbar_(self, toolbar, identifier, insert):
        return self.item if identifier == _BACK else None

    @objc.IBAction
    def goBack_(self, sender):
        event = AppKit.NSApp.currentEvent()
        mouse = event and event.type() in (AppKit.NSEventTypeLeftMouseDown, AppKit.NSEventTypeLeftMouseUp)
        reason = Qt.FocusReason.MouseFocusReason if mouse else Qt.FocusReason.ShortcutFocusReason
        self.window.back(reason.value)


class CocoaFrame:
    def __init__(self, window: QWindow) -> None:
        self.window = window
        self._native: Any | None = None
        self._delegate: SolinToolbarDelegate | None = None

    def attach(self, surface: ExitStack) -> bool:
        # QCocoaWindow::winId() returns the content NSView, not its NSWindow.
        handle = self.window.winId()
        if not handle:
            raise RuntimeError("Qt did not create a Cocoa surface")
        view = objc.objc_object(c_void_p=int(handle))
        if not isinstance(view, AppKit.NSView):
            raise RuntimeError("Qt did not provide a Cocoa view")
        native = view.window()
        if native is None:
            return False

        self._native = native
        surface.callback(self._reset)
        hints = Qt.WindowType.ExpandedClientAreaHint | Qt.WindowType.NoTitleBarBackgroundHint
        self.window.setFlags(self.window.flags() | hints)
        self._install_toolbar(native, surface)
        return True

    def _install_toolbar(self, native: Any, surface: ExitStack) -> None:
        shell = cast(_Shell, self.window)
        delegate: SolinToolbarDelegate = SolinToolbarDelegate.alloc().init()
        delegate.window = shell
        self._delegate = delegate
        item = delegate.item = AppKit.NSToolbarItem.alloc().initWithItemIdentifier_(_BACK)
        item.setView_(_back_button())
        item.setNavigational_(True)
        item.setTarget_(delegate)
        item.setAction_("goBack:")
        # Only the shell can authorize navigation, including while a modal is open.
        item.setAutovalidates_(False)
        surface.callback(item.setTarget_, None)

        toolbar = AppKit.NSToolbar.alloc().initWithIdentifier_("Solin.Navigation")
        toolbar.setDelegate_(delegate)
        surface.callback(toolbar.setDelegate_, None)
        toolbar.setDisplayMode_(AppKit.NSToolbarDisplayModeIconOnly)

        surface.callback(native.setAppearance_, native.appearance())
        surface.callback(native.setTitlebarAppearsTransparent_, native.titlebarAppearsTransparent())
        surface.callback(native.setToolbarStyle_, native.toolbarStyle())
        surface.callback(native.setToolbar_, native.toolbar())
        native.setToolbarStyle_(AppKit.NSWindowToolbarStyleUnifiedCompact)
        native.setToolbar_(toolbar)
        # AppKit can reset Qt's transparency hint when attaching the toolbar.
        native.setTitlebarAppearsTransparent_(True)
        center = AppKit.NSNotificationCenter.defaultCenter()
        # AppKit replaces the title bar at both ends of a full-screen transition.
        for notification in (
            AppKit.NSWindowDidEnterFullScreenNotification,
            AppKit.NSWindowDidExitFullScreenNotification,
        ):
            observer = center.addObserverForName_object_queue_usingBlock_(
                notification, native, None, lambda event: event.object().setTitlebarAppearsTransparent_(True)
            )
            surface.callback(center.removeObserver_, observer)

        for signal, update in (
            (shell.canGoBackChanged, self._update_enabled),
            (shell.backLabelChanged, self._update_label),
            (shell.themePreferenceChanged, self._update_appearance),
        ):
            update()
            surface.callback(QObject.disconnect, signal.connect(update))

    def _update_enabled(self) -> None:
        if self._delegate is not None:
            self._delegate.item.setEnabled_(self.window.property("canGoBack"))

    def _update_label(self) -> None:
        if self._delegate is None:
            return
        label = self.window.property("backLabel")
        item = self._delegate.item
        item.setLabel_(label)
        item.setToolTip_(label)
        item.view().setAccessibilityLabel_(label)
        image = AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_("chevron.backward", label)
        if image is None:
            raise RuntimeError("The system Back symbol is unavailable")
        item.setImage_(image)

    def _update_appearance(self) -> None:
        if self._native is None:
            return
        name = _APPEARANCES.get(self.window.property("themePreference"))
        self._native.setAppearance_(AppKit.NSAppearance.appearanceNamed_(name) if name else None)

    def _reset(self) -> None:
        self._delegate = None
        self._native = None
