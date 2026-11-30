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
    button = item.view()
    assert isinstance(button, AppKit.NSButton)
    assert button.refusesFirstResponder()
    arrow = button.image()
    assert arrow is not None
    assert item.isBordered()
    adapter.apply_theme()
    assert native_window.appearance() is not None
    window.show()
    assert int(window.winId()) == handle
    assert view.window() is native_window
    assert native_window.toolbar() is toolbar
    assert native_window.title() == window.windowTitle()
    wait_until(
        lambda: button.frame().size.width == pytest.approx(NAVIGATION_RAIL_WIDTH, abs=0.5),
        description="native Back button width matches the navigation rail",
    )
    for kind in (
        AppKit.NSWindowCloseButton,
        AppKit.NSWindowMiniaturizeButton,
        AppKit.NSWindowZoomButton,
    ):
        assert native_window.standardWindowButton_(kind) is not None

    for available, expected_calls in ((False, []), (True, ["back"]), (False, ["back"])):
        adapter.set_back_available(available)
        assert item.isEnabled() == available
        assert button.isEnabled() == available
        assert item in toolbar.items()
        assert button.image() == arrow
        assert button.accessibilityLabel() == back_label()
        assert item.label() == back_label()
        assert item.toolTip() == back_tooltip()
        button.performClick_(None)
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
    assert item.isEnabled()
    item.view().performClick_(None)
    assert calls == ["back"]
