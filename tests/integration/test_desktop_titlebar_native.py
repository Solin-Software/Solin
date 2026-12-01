"""Qualify the standalone Qt Quick shell against the native window chrome."""

from __future__ import annotations

import sys

import pytest
from PySide6.QtCore import QPoint, QRectF, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickItem, QQuickWindow
from PySide6.QtTest import QSignalSpy, QTest

from solin.bootstrap.qml_imports import configure_qml_import_root
from tests._paths import REPO_ROOT
from tests._qt import wait_until

_MODULE = "Solin.Desktop"
_PLATFORM = {"win32": "windows", "darwin": "cocoa", "linux": "xcb"}.get(sys.platform)

pytestmark = pytest.mark.skipif(
    _PLATFORM is None or QGuiApplication.platformName() != _PLATFORM,
    reason=f"Native desktop shell qualification requires the {_PLATFORM} QPA",
)


@pytest.fixture
def desktop_window(request):
    engine = QQmlApplicationEngine()
    request.addfinalizer(engine.deleteLater)
    configure_qml_import_root(engine, REPO_ROOT / "src" / "solin" / "qml", _MODULE)
    engine.setInitialProperties({"pageCanGoBack": True})
    engine.loadFromModule(_MODULE, "Main")
    roots = engine.rootObjects()
    assert len(roots) == 1 and isinstance(roots[0], QQuickWindow)
    window = roots[0]
    request.addfinalizer(window.close)
    assert QTest.qWaitForWindowExposed(window, 3000), "Desktop Quick window was not exposed"
    return window


def _scene_bounds(window: QQuickWindow, name: str) -> QRectF:
    item = window.findChild(QQuickItem, name)
    assert item is not None and item.isVisible(), f"Missing visible {name}"
    bounds = item.mapRectToScene(item.boundingRect())
    assert not bounds.isEmpty() and QRectF(window.contentItem().boundingRect()).contains(bounds)
    return bounds


def _assert_windows_chrome(window: QQuickWindow, back: QRectF) -> None:
    import ctypes
    from ctypes import wintypes

    caption_button_bounds = 5  # DWMWA_CAPTION_BUTTON_BOUNDS
    nc_hit_test = 0x0084  # WM_NCHITTEST
    caption_hits = (8, 9, 20)  # HTMINBUTTON, HTMAXBUTTON, HTCLOSE

    hwnd = int(window.winId())
    user = ctypes.WinDLL("user32")
    user.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    dwm = ctypes.WinDLL("dwmapi")
    dwm.DwmGetWindowAttribute.argtypes = [
        wintypes.HWND,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    dwm.DwmGetWindowAttribute.restype = wintypes.LONG
    dwm.DwmDefWindowProc.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
        ctypes.POINTER(wintypes.LPARAM),
    ]
    dwm.DwmDefWindowProc.restype = wintypes.BOOL

    buttons = wintypes.RECT()

    def caption_ready() -> bool:
        status = dwm.DwmGetWindowAttribute(
            hwnd,
            caption_button_bounds,
            ctypes.byref(buttons),
            ctypes.sizeof(buttons),
        )
        return status == 0 and buttons.left < buttons.right and buttons.top < buttons.bottom

    # Qt exposure can precede DWM publishing the non-client button geometry.
    wait_until(caption_ready, description="DWM caption button bounds")
    frame = wintypes.RECT()
    client_origin = wintypes.POINT()
    assert user.GetWindowRect(hwnd, ctypes.byref(frame))
    assert user.ClientToScreen(hwnd, ctypes.byref(client_origin))
    caption = QRectF(
        frame.left + buttons.left,
        frame.top + buttons.top,
        buttons.right - buttons.left,
        buttons.bottom - buttons.top,
    )
    scale = window.devicePixelRatio()
    back_px = QRectF(
        client_origin.x + back.x() * scale,
        client_origin.y + back.y() * scale,
        back.width() * scale,
        back.height() * scale,
    )
    assert back_px.top() <= caption.center().y() < back_px.bottom()
    assert back_px.right() <= caption.left(), "Back overlaps the native caption buttons"

    def dwm_hit(x: float, y: float) -> int | None:
        packed = (round(x) & 0xFFFF) | ((round(y) & 0xFFFF) << 16)
        result = wintypes.LPARAM()
        if dwm.DwmDefWindowProc(hwnd, nc_hit_test, 0, packed, ctypes.byref(result)):
            return result.value
        return None

    assert dwm_hit(back_px.center().x(), back_px.center().y()) is None
    assert (
        tuple(
            dwm_hit(caption.left() + caption.width() * fraction, caption.center().y())
            for fraction in (1 / 6, 1 / 2, 5 / 6)
        )
        == caption_hits
    )


def _assert_cocoa_chrome(window: QQuickWindow, back: QRectF) -> None:
    from ctypes import c_void_p

    import AppKit
    import objc

    # On Cocoa, QWindow.winId() is the flipped NSView for this Quick scene.
    view = objc.objc_object(c_void_p=c_void_p(int(window.winId())))
    native_window = view.window()
    assert native_window is not None and view.isFlipped()
    wait_until(native_window.isVisible, description="visible AppKit desktop window")
    frame = view
    while frame.superview() is not None:
        frame = frame.superview()

    def native_hit(source, point):
        # NSView.hitTest takes a point in the receiver's superview coordinates.
        return frame.hitTest_(source.convertPoint_toView_(point, frame.superview()))

    for role in (
        AppKit.NSWindowCloseButton,
        AppKit.NSWindowMiniaturizeButton,
        AppKit.NSWindowZoomButton,
    ):
        button = native_window.standardWindowButton_(role)
        assert (
            button is not None and button.isEnabled() and not button.isHiddenOrHasHiddenAncestor()
        )
        bounds = button.bounds()
        control = view.convertRect_fromView_(bounds, button)
        assert back.top() <= AppKit.NSMidY(control) < back.bottom()
        assert AppKit.NSMaxX(control) <= back.left(), f"Back overlaps AppKit window button {role}"
        hit = native_hit(button, (AppKit.NSMidX(bounds), AppKit.NSMidY(bounds)))
        assert hit is not None and (hit == button or hit.isDescendantOf_(button)), (
            f"AppKit window button {role} did not receive its center hit"
        )

    hit = native_hit(view, (back.center().x(), back.center().y()))
    assert hit is not None and (hit == view or hit.isDescendantOf_(view))


def _assert_x11_fallback(window: QQuickWindow, back: QRectF) -> None:
    wait_until(lambda: window.frameMargins().top() > 0, description="X11 window-manager titlebar")
    frame_top = window.frameGeometry().top()
    client_top = window.mapToGlobal(QPoint(0, 0)).y()
    back_top = window.mapToGlobal(QPoint(0, round(back.top()))).y()
    assert frame_top < client_top <= back_top
    assert back.bottom() <= _scene_bounds(window, "desktopHeader").top()


def test_back_click_and_native_window_chrome(desktop_window):
    back = _scene_bounds(desktop_window, "desktopBack")
    if _PLATFORM == "windows":
        _assert_windows_chrome(desktop_window, back)
    elif _PLATFORM == "cocoa":
        _assert_cocoa_chrome(desktop_window, back)
    else:
        _assert_x11_fallback(desktop_window, back)

    requested = QSignalSpy(desktop_window.backRequested)
    assert requested.isValid()
    QTest.mouseClick(desktop_window, Qt.MouseButton.LeftButton, pos=back.center().toPoint())
    assert requested.count() == 1
