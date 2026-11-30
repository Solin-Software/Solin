from __future__ import annotations

import sys
from ctypes import c_void_p

import pytest
from PySide6.QtWidgets import QApplication, QMainWindow

from solin.ui.shell_metrics import NAVIGATION_RAIL_WIDTH
from solin.ui.titlebar import back_label, back_tooltip
from solin.ui.titlebar_macos import MacTitleBar
from tests._qt import wait_until


_HAS_COCOA = sys.platform == "darwin" and QApplication.platformName() == "cocoa"
requires_cocoa = pytest.mark.skipif(not _HAS_COCOA, reason="requires the Qt Cocoa backend")


@pytest.fixture
def window():
    window = QMainWindow()
    window.setWindowTitle("Solin Test")
    window.resize(600, 400)
    yield window
    window.close()
    window.deleteLater()


@pytest.mark.skipif(_HAS_COCOA, reason="exercises fallback without the Qt Cocoa backend")
def test_incompatible_backend_falls_back_before_reading_native_handle(window, monkeypatch):
    def unexpected_win_id():
        pytest.fail("The Cocoa bridge must not read a non-Cocoa native handle")

    monkeypatch.setattr(window, "winId", unexpected_win_id)
    adapter = MacTitleBar(window, lambda: None)

    assert not adapter.install()
    adapter.set_back_available(True)
    adapter.apply_theme()
    adapter.refresh()


@requires_cocoa
def test_native_back_item_remains_visible_when_disabled(window):
    import AppKit
    import objc

    calls = []
    adapter = MacTitleBar(window, lambda: calls.append("back"))
    handle = int(window.winId())
    view = objc.objc_object(c_void_p=c_void_p(handle))
    native_window = view.window()
    assert adapter.install()
    toolbar = native_window.toolbar()
    assert toolbar is not None
    assert native_window.toolbarStyle() == AppKit.NSWindowToolbarStyleUnifiedCompact
    assert adapter.install()
    assert native_window.toolbar() is toolbar

    item = next(item for item in toolbar.items() if item.isNavigational())
    item_view = item.view()
    button = next(view for view in item_view.subviews() if isinstance(view, AppKit.NSButton))
    assert button.refusesFirstResponder()
    arrow = button.image()
    assert arrow is not None
    assert item.isBordered()
    adapter.apply_theme()
    assert native_window.appearance() is not None
    window.show()
    qt_window = window.windowHandle()
    assert qt_window is not None
    wait_until(qt_window.isExposed, description="Cocoa title bar exposure")
    assert int(window.winId()) == handle
    assert view.window() is native_window
    assert native_window.toolbar() is toolbar
    assert native_window.title() == window.windowTitle()
    for kind in (
        AppKit.NSWindowCloseButton,
        AppKit.NSWindowMiniaturizeButton,
        AppKit.NSWindowZoomButton,
    ):
        assert native_window.standardWindowButton_(kind) is not None

    # AppKit exposes the toolbar item through the accessible ancestor of its custom view.
    back_element = AppKit.NSAccessibilityUnignoredAncestor(item_view)
    assert back_element is not None
    assert back_element.accessibilityRole() == AppKit.NSAccessibilityButtonRole
    assert back_element.accessibilityLabel() == back_label()
    press = AppKit.NSAccessibilityPressAction
    assert press in back_element.accessibilityActionNames()

    for available, expected_calls in ((False, []), (True, ["back"]), (False, ["back"])):
        adapter.set_back_available(available)
        assert item in toolbar.visibleItems()
        item_host = item_view.superview()
        assert item_host is not None
        item_host.layoutSubtreeIfNeeded()
        assert item_view.bounds().size.width == pytest.approx(NAVIGATION_RAIL_WIDTH, abs=0.5)
        assert item.isEnabled() == available
        assert button.isEnabled() == available
        assert button.image() == arrow
        assert back_element.isAccessibilityEnabled() == available
        assert item.label() == back_label()
        assert button.toolTip() == item.toolTip() == back_tooltip()
        if available:
            middle = item_view.bounds().size.height / 2
            for edge in (1, NAVIGATION_RAIL_WIDTH - 1):
                point = item_view.convertPoint_toView_((edge, middle), item_host)
                assert item_view.hitTest_(point) is button
        back_element.accessibilityPerformAction_(press)
        assert calls == expected_calls


@requires_cocoa
def test_existing_appkit_toolbar_is_preserved(window):
    import AppKit
    import objc

    view = objc.objc_object(c_void_p=c_void_p(int(window.winId())))
    native_window = view.window()
    toolbar = AppKit.NSToolbar.alloc().initWithIdentifier_("solin.test-existing")
    native_window.setToolbar_(toolbar)
    original_style = native_window.toolbarStyle()

    assert not MacTitleBar(window, lambda: None).install()
    assert native_window.toolbar() is toolbar
    assert native_window.toolbarStyle() == original_style


@requires_cocoa
def test_recreated_cocoa_window_restores_back_item(window):
    import AppKit
    import objc

    calls = []
    adapter = MacTitleBar(window, lambda: calls.append("back"))
    assert adapter.install()
    adapter.set_back_available(True)
    window.show()
    window.destroy()
    assert not window.internalWinId()
    adapter.apply_theme()
    assert not window.internalWinId()

    window.show()
    handle = window.windowHandle()
    assert handle is not None
    wait_until(handle.isExposed, description="replacement Cocoa window exposure")
    assert adapter.reattach()
    view = objc.objc_object(c_void_p=c_void_p(int(window.internalWinId())))
    item = next(item for item in view.window().toolbar().items() if item.isNavigational())
    button = next(view for view in item.view().subviews() if isinstance(view, AppKit.NSButton))
    assert item.isEnabled() and button.isEnabled()
    button.performClick_(None)
    assert calls == ["back"]
