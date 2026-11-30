"""Composite the navigation scrim with the native views in a Cocoa window."""

from __future__ import annotations

from collections.abc import Callable
from ctypes import c_void_p
import logging
from typing import Any
from weakref import WeakMethod

import AppKit as _AppKit
import Quartz as _Quartz
import objc as _objc
from PySide6.QtWidgets import QWidget

log = logging.getLogger(__name__)

# PyObjC supplies framework attributes dynamically.
AppKit: Any = _AppKit
Quartz: Any = _Quartz
objc: Any = _objc


class SolinNavigationScrimView(AppKit.NSView):
    """Take pointer input without taking keyboard focus from the drawer."""

    def acceptsFirstMouse_(self, _event) -> bool:
        return True

    @objc.python_method
    def _press(self, event):
        self.pressed_button = event.buttonNumber()

    @objc.python_method
    def _release(self, event):
        if self.pressed_button != event.buttonNumber():
            return
        self.pressed_button = None
        host = self.superview()
        if host is None or (ancestor := host.superview()) is None:
            return
        # The drag owns its original receiver. Dismiss only if AppKit would
        # still hit the scrim at the release point, outside the drawer.
        position = ancestor.convertPoint_fromView_(event.locationInWindow(), None)
        if host.hitTest_(position) is self and (dismiss := self.dismiss()) is not None:
            try:
                dismiss()
            except Exception:  # noqa: BLE001 - do not unwind into AppKit
                log.exception("Could not dismiss the navigation drawer")

    def mouseDown_(self, event):
        self._press(event)

    def rightMouseDown_(self, event):
        self._press(event)

    def otherMouseDown_(self, event):
        self._press(event)

    def mouseUp_(self, event):
        self._release(event)

    def rightMouseUp_(self, event):
        self._release(event)

    def otherMouseUp_(self, event):
        self._release(event)

    def mouseDragged_(self, event):
        return None

    def rightMouseDragged_(self, event):
        return None

    def otherMouseDragged_(self, event):
        return None

    def scrollWheel_(self, event):
        return None


class CocoaNavigationScrim:
    """Mount a translucent sibling just below the drawer's native view."""

    def __init__(self, dismiss: Callable[[], None]) -> None:
        self._dismiss = WeakMethod(dismiss)
        self._view: Any = None

    def show(self, workspace: QWidget, drawer: QWidget, opacity: float) -> None:
        # Qt's Cocoa WIds are NSViews. Make both siblings addressable before
        # ordering them, including when the workspace does not yet host WebKit.
        anchor = objc.objc_object(c_void_p=c_void_p(int(workspace.winId())))
        drawer.winId()
        # Promoting the drawer also creates native siblings. Raise after
        # that promotion so none of those surfaces sits above the scrim.
        if (drawer_window := drawer.windowHandle()) is not None:
            drawer_window.raise_()
        if self._view is None:
            view = SolinNavigationScrimView.alloc().initWithFrame_(AppKit.NSZeroRect)
            view.dismiss = self._dismiss
            view.pressed_button = None
            view.setAutoresizingMask_(AppKit.NSViewWidthSizable | AppKit.NSViewHeightSizable)
            view.setWantsLayer_(True)
            view.layer().setBackgroundColor_(Quartz.CGColorCreateGenericRGB(0, 0, 0, 1))
            self._view = view
        view = self._view
        self.set_opacity(opacity)
        view.setFrame_(anchor.frame())
        anchor.superview().addSubview_positioned_relativeTo_(view, AppKit.NSWindowAbove, anchor)

    def set_opacity(self, opacity: float) -> None:
        if self._view is None:
            return
        # Qt drives the transition. Only the layer fades, so the NSView still takes clicks.
        Quartz.CATransaction.begin()
        try:
            Quartz.CATransaction.setDisableActions_(True)
            self._view.layer().setOpacity_(opacity)
        finally:
            Quartz.CATransaction.commit()

    def hide(self) -> None:
        if self._view is not None:
            self._view.pressed_button = None
            self._view.removeFromSuperview()
