from __future__ import annotations

import ctypes
import math
import sys
from ctypes import wintypes as wt
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QByteArray, QCoreApplication, QEvent, QPoint, Qt, Signal
from PySide6.QtGui import QColor, QSurface
from PySide6.QtWidgets import (
    QApplication, QHBoxLayout, QMainWindow, QPushButton, QStackedWidget, QToolBar, QToolButton, QVBoxLayout,
    QWidget,
)

from solin.bootstrap.application_window import ApplicationWindow, _quick_surface_type
from solin.controllers.main_window_ui_controller import MainWindowUiController
from solin.core.profiles.models import ProfileInfo
from solin.styles.theme import PALETTE, activate_theme, app_stylesheet, current_theme
from solin.ui.profile_switch_overlay import ProfileSwitchOverlay
from solin.ui.shell_metrics import NAVIGATION_RAIL_WIDTH
from solin.ui.titlebar import _QtTitleBar
from solin.ui.titlebar_windows import (
    WindowsTitleBar,
    _Win32,
    supports_integrated_title_bar,
)
from tests._qt import wait_until


class _Host(QMainWindow):
    def __init__(self, on_fallback=None) -> None:
        super().__init__()
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.resize(520, 340)
        self.setCentralWidget(QWidget(self))
        self.toolbar = _QtTitleBar(self, lambda: None)
        self.back = self.toolbar.back_button
        self.adapter = WindowsTitleBar(self, self.toolbar, on_fallback or (lambda: None))

    def nativeEvent(self, event_type, message):  # noqa: N802 - Qt API
        if event_type == b"windows_generic_MSG" and hasattr(self, "adapter"):
            return self.adapter.native_event(int(message))
        return super().nativeEvent(event_type, message)


def _native_windows() -> bool:
    return supports_integrated_title_bar()


@pytest.fixture
def host_factory():
    hosts = []

    def create(on_fallback=None):
        host = _Host(on_fallback)
        hosts.append(host)
        return host

    yield create

    for host in hosts:
        host.close()
        host.deleteLater()


@pytest.fixture
def native_api():
    if not _native_windows():
        pytest.skip("Requires the native Windows Qt platform")
    return _Win32()


def _show(host):
    host.show()
    native_window = host.windowHandle()
    assert native_window is not None
    wait_until(native_window.isExposed, description="native Qt window exposure")


def _client_origin(hwnd):
    origin = wt.POINT()
    client_to_screen = ctypes.WinDLL("user32").ClientToScreen
    client_to_screen.argtypes = (wt.HWND, ctypes.POINTER(wt.POINT))
    assert client_to_screen(hwnd, ctypes.byref(origin))
    return origin


def _outer_rect(hwnd):
    rect = wt.RECT()
    get_window_rect = ctypes.WinDLL("user32").GetWindowRect
    get_window_rect.argtypes = (wt.HWND, ctypes.POINTER(wt.RECT))
    assert get_window_rect(hwnd, ctypes.byref(rect))
    return rect


def _message(hwnd, message, wparam=0, lparam=0):
    send_message = ctypes.WinDLL("user32").SendMessageW
    send_message.argtypes = (wt.HWND, wt.UINT, ctypes.c_size_t, ctypes.c_ssize_t)
    send_message.restype = ctypes.c_ssize_t
    return send_message(hwnd, message, wparam, lparam)


def _point_parameter(x, y):
    return (x & 0xFFFF) | ((y & 0xFFFF) << 16)


def _hit(hwnd, x, y):
    return _message(hwnd, 0x0084, lparam=_point_parameter(x, y))  # WM_NCHITTEST


def _child_at(hwnd, x, y):
    child_from_point = ctypes.WinDLL("user32").ChildWindowFromPointEx
    child_from_point.argtypes = (wt.HWND, wt.POINT, wt.UINT)
    child_from_point.restype = wt.HWND
    return child_from_point(hwnd, wt.POINT(x, y), 0x0001)  # CWP_SKIPINVISIBLE


def _caption_button(host, name):
    button = host.findChild(QToolButton, f"titleBar{name}Button")
    assert button is not None and button.isVisible()
    return button


def _widget_center(host, widget):
    pos = widget.mapTo(host, widget.rect().center())
    scale = host.devicePixelRatioF()
    return round(pos.x() * scale), round(pos.y() * scale)


def _assert_caption_targets(host):
    hwnd = int(host.winId())
    origin = _client_origin(hwnd)
    maximize_hit = 9 if sys.getwindowsversion().build >= 22000 else 1
    for name, expected in (("Minimize", 1), ("Maximize", maximize_hit), ("Close", 20)):
        x, y = _widget_center(host, _caption_button(host, name))
        assert _child_at(hwnd, x, y) == hwnd
        assert _hit(hwnd, origin.x + x, origin.y + y) == expected


def _native_content_stack(runtime):
    content = QWidget(runtime)
    QVBoxLayout(runtime).addWidget(content)
    columns = QHBoxLayout(content)
    columns.addWidget(QWidget(), stretch=1)  # Sidebar beside the native column.
    right_col = QWidget()
    columns.addWidget(right_col, stretch=2)
    stack = QStackedWidget()
    QVBoxLayout(right_col).addWidget(stack)
    MainWindowUiController._prime_native_cursor_hosts(content, right_col, stack)
    return stack


def test_offscreen_backend_uses_navigation_toolbar(request):
    if QApplication.platformName() != "offscreen":
        pytest.skip("Requires the offscreen Qt backend")
    window = ApplicationWindow(
        width=520, height=640, geometry=QByteArray(),
        save_geometry=lambda _geometry: None, pending_files=[],
    )
    request.addfinalizer(window.deleteLater)
    request.addfinalizer(window.close)
    toolbar = window.findChild(QToolBar, "mainWindowNavigationToolBar")
    assert toolbar is not None
    assert window.toolBarArea(toolbar) == Qt.ToolBarArea.TopToolBarArea
    assert window.menuWidget() is None


def test_native_caption_and_back_button_hit_testing(native_api, host_factory):
    host = host_factory()
    hwnd = int(host.winId())
    assert host.adapter.install()

    host.toolbar.set_back_available(True)
    _show(host)
    assert int(host.winId()) == hwnd
    assert host.toolbar.parentWidget() is host

    outer = _outer_rect(hwnd)
    origin = _client_origin(hwnd)
    assert origin.y == outer.top
    _assert_caption_targets(host)

    assert host.back.width() == NAVIGATION_RAIL_WIDTH
    assert host.back.mapTo(host, QPoint()).x() == host.centralWidget().x()
    scale = host.devicePixelRatioF()
    back = host.back.mapTo(host, host.back.rect().center())
    back_x = origin.x + round(back.x() * scale)
    back_y = origin.y + round(back.y() * scale)
    assert _hit(hwnd, back_x, back_y) == 1  # HTCLIENT
    host.back.setEnabled(False)
    assert _hit(hwnd, back_x, back_y) == 2  # HTCAPTION
    assert _hit(hwnd, origin.x + round(100 * scale), origin.y + 2) == 12  # HTTOP
    assert _hit(hwnd, outer.left + 1, outer.top + 2) == 13  # HTTOPLEFT


def test_direct3d_caption_uses_an_opaque_surface_from_first_hwnd(native_api):
    if _quick_surface_type() != QSurface.SurfaceType.Direct3DSurface:
        pytest.skip("Requires the Direct3D Qt Quick backend")

    alpha_at_creation = []

    class ObservedWindow(ApplicationWindow):
        def event(self, event):
            if event.type() == QEvent.Type.WinIdChange and self.internalWinId():
                alpha_at_creation.append(
                    self.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
                )
            return super().event(event)

    window = ObservedWindow(
        width=520, height=640, geometry=QByteArray(),
        save_geometry=lambda _geometry: None, pending_files=[],
    )
    try:
        window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        _show(window)
        assert alpha_at_creation and not any(alpha_at_creation)
        assert not window.windowHandle().format().hasAlpha()
        hwnd = int(window.winId())
        assert _client_origin(hwnd).y == _outer_rect(hwnd).top
        _assert_caption_targets(window)
    finally:
        window.close()
        window.deleteLater()


@pytest.mark.parametrize("fullscreen", [False, True])
def test_recreated_hwnd_uses_standard_frame_and_toolbar(native_api, fullscreen):
    window = ApplicationWindow(
        width=520, height=640, geometry=QByteArray(),
        save_geometry=lambda _geometry: None, pending_files=[],
    )
    try:
        window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        _show(window)
        hwnd = int(window.winId())
        back = window.findChild(QToolButton, "titleBarBackButton")
        assert _client_origin(hwnd).y == _outer_rect(hwnd).top
        assert back is not None and not back.isVisible()

        if fullscreen:
            row = window.menuWidget()
            assert row is not None
            window.showFullScreen()
            wait_until(lambda: not row.isVisible(), description="caption hidden in fullscreen")

        window.destroy()
        QCoreApplication.processEvents()
        assert not window.internalWinId()
        window.showNormal()
        native_window = window.windowHandle()
        assert native_window is not None
        wait_until(native_window.isExposed, description="replacement window exposure")
        new_hwnd = int(window.winId())
        assert new_hwnd != hwnd
        assert _client_origin(new_hwnd).y > _outer_rect(new_hwnd).top
        wait_until(back.isVisible, description="standard toolbar after HWND replacement")
        assert not back.isEnabled()
        assert window.findChild(QToolButton, "titleBarMaximizeButton") is None
    finally:
        window.close()
        window.deleteLater()


def test_caption_receives_native_input_after_content_creates_native_hosts(native_api, host_factory):
    host = host_factory()
    assert host.adapter.install()
    host.toolbar.set_back_available(True)
    _show(host)
    hwnd = int(host.winId())

    runtime = QWidget(host.centralWidget())
    QVBoxLayout(host.centralWidget()).addWidget(runtime)
    stack = _native_content_stack(runtime)
    runtime.show()
    wait_until(stack.isVisible, description="native content visible")
    assert stack.internalWinId()

    # Query the Windows child-window hierarchy before dispatching WM_NCHITTEST.
    # Sending the message directly to the top-level HWND bypasses a covering child.
    origin = _client_origin(hwnd)

    def hit_at(x, y):
        target = _child_at(hwnd, x - origin.x, y - origin.y)
        assert target == hwnd
        return _hit(target, x, y)

    scale = host.devicePixelRatioF()
    caption_y = origin.y + round(host.toolbar.height() / 2 * scale)
    assert hit_at(origin.x + round(150 * scale), caption_y) == 2  # HTCAPTION
    back = host.back.mapTo(host, host.back.rect().center())
    assert hit_at(origin.x + round(back.x() * scale), origin.y + round(back.y() * scale)) == 1
    _assert_caption_targets(host)


def test_profile_selector_intercepts_native_clicks_without_covering_caption(native_api, request):
    class Runtime(QWidget):
        first_frame_presented = Signal()
        switch_profile_requested = Signal()

        def commit_construction(self):
            pass

        def complete_startup_handoff(self):
            pass

        def shutdown(self):
            pass

    host = ApplicationWindow(
        width=900, height=700, geometry=QByteArray(),
        save_geometry=lambda _geometry: None, pending_files=[],
    )
    request.addfinalizer(host.deleteLater)
    request.addfinalizer(host.close)
    host.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    _show(host)
    hwnd = int(host.winId())
    content = host.content_parent()
    assert host.begin_hydration()
    runtime = Runtime(content)
    host.register_runtime_candidate(runtime)
    stack = _native_content_stack(runtime)
    page = QPushButton("Underlying page")
    stack.addWidget(page)
    clicks = []
    page.clicked.connect(lambda: clicks.append(True))
    host.install_runtime(runtime)
    runtime.first_frame_presented.emit()
    host.complete_startup_handoff()
    wait_until(page.isVisible, description="underlying page visible")

    origin = _client_origin(hwnd)
    scale = host.devicePixelRatioF()
    caption_y = origin.y + round(18 * scale)
    center = page.mapTo(host, page.rect().center())
    screen_x = origin.x + round(center.x() * scale)
    screen_y = origin.y + round(center.y() * scale)

    def click_page_position():
        target = hwnd
        while True:
            target_origin = _client_origin(target)
            x, y = screen_x - target_origin.x, screen_y - target_origin.y
            child = _child_at(target, x, y)
            if child == target:
                break
            assert child
            target = child
        lparam = _point_parameter(x, y)
        _message(target, 0x0201, 1, lparam)  # WM_LBUTTONDOWN, MK_LBUTTON
        _message(target, 0x0202, 0, lparam)  # WM_LBUTTONUP
        QCoreApplication.processEvents()

    click_page_position()
    assert clicks == [True]
    profile = ProfileInfo(id="current", name="Current")
    overlay = ProfileSwitchOverlay(content, profile.id, profiles=[profile])
    host.show_profile_selector(overlay)
    QCoreApplication.processEvents()
    click_page_position()
    assert clicks == [True]
    drag_x = origin.x + round(150 * scale)
    assert _child_at(hwnd, drag_x - origin.x, caption_y - origin.y) == hwnd
    assert _hit(hwnd, drag_x, caption_y) == 2  # HTCAPTION
    _assert_caption_targets(host)

    host.dismiss_profile_selector(overlay)
    click_page_position()
    assert clicks == [True, True]


def test_native_maximize_restores_geometry_and_keeps_toolbar_in_work_area(native_api, host_factory):
    host = host_factory()
    hwnd = int(host.winId())
    assert host.adapter.install()
    _show(host)
    original = host.geometry()
    saved = host.saveGeometry()

    scale = host.devicePixelRatioF()
    origin = _client_origin(hwnd)
    # Exercise Windows' default caption action instead of calling Qt maximize.
    caption = _point_parameter(origin.x + round(150 * scale), origin.y + round(19 * scale))
    _message(hwnd, 0x00A3, 2, caption)  # WM_NCLBUTTONDBLCLK, HTCAPTION
    wait_until(lambda: bool(native_api.is_zoomed(hwnd)), description="Windows maximize")
    work_top = native_api.work_area_top(_outer_rect(hwnd))
    assert work_top is not None

    def toolbar_in_work_area() -> bool:
        origin = _client_origin(hwnd)
        toolbar_top = origin.y + round(host.toolbar.mapTo(host, QPoint()).y() * scale)
        return work_top - math.ceil(scale) < toolbar_top <= work_top

    wait_until(toolbar_in_work_area, description="maximized toolbar within the monitor work area")
    _assert_caption_targets(host)

    host.showNormal()
    wait_until(lambda: host.geometry() == original, description="restored window geometry")
    host.hide()

    reopened = host_factory()
    assert reopened.restoreGeometry(saved)
    assert reopened.adapter.install()
    _show(reopened)
    wait_until(lambda: reopened.geometry() == original, description="saved window geometry")


def test_initial_failure_restores_native_frame_and_toolbar(native_api, host_factory, monkeypatch):
    fallback = []
    host = host_factory(lambda: fallback.append(True))
    hwnd = int(host.winId())
    margins = host.toolbar.contentsMargins()
    recalculate_frame = _Win32.recalculate_frame
    attempts = []

    def fail_after_changing_frame(self, handle):
        attempts.append(handle)
        success = recalculate_frame(self, handle)
        return len(attempts) > 1 and success

    monkeypatch.setattr(_Win32, "recalculate_frame", fail_after_changing_frame)
    assert not host.adapter.install()
    _show(host)
    wait_until(
        lambda: _client_origin(hwnd).y > _outer_rect(hwnd).top,
        description="standard native frame after initial failure",
    )
    assert int(host.winId()) == hwnd
    assert host.toolbar.contentsMargins() == margins
    assert not fallback


def test_windows_10_uses_custom_caption_with_client_maximize(native_api, host_factory, monkeypatch):
    monkeypatch.setattr(sys, "getwindowsversion", lambda: SimpleNamespace(build=17763))
    host = host_factory()
    assert host.adapter.install()
    _show(host)
    hwnd = int(host.winId())

    assert _client_origin(hwnd).y == _outer_rect(hwnd).top
    _assert_caption_targets(host)
    _click_caption_button(host, _caption_button(host, "Maximize"))
    assert native_api.is_zoomed(hwnd)


def test_window_points_on_monitors_to_the_left_and_above_remain_signed():
    positions = []

    def screen_to_client(_hwnd, point):
        positions.append((point._obj.x, point._obj.y))
        return True

    adapter = WindowsTitleBar.__new__(WindowsTitleBar)
    adapter._api = SimpleNamespace(screen_to_client=screen_to_client)
    adapter._hwnd = 1
    adapter._client_position(_point_parameter(-120, -40), screen=True)
    assert positions == [(-120, -40)]


def test_caption_right_click_opens_native_menu_at_the_screen_point():
    openings = []

    def show_menu(hwnd, point):
        openings.append((hwnd, point.x, point.y))

    adapter = WindowsTitleBar.__new__(WindowsTitleBar)
    adapter._api = SimpleNamespace(show_system_menu=show_menu)
    adapter._hwnd = 1
    message = wt.MSG(hWnd=1, message=0x00A5, wParam=2, lParam=_point_parameter(-40, 90))
    assert adapter.native_event(ctypes.addressof(message)) == (True, 0)
    message.wParam = 1  # A client button must keep its own input.
    assert adapter.native_event(ctypes.addressof(message)) == (False, 0)
    assert openings == [(1, -40, 90)]


def test_caption_controls_minimize_restore_and_close(native_api, host_factory):
    host = host_factory()
    assert host.adapter.install()
    _show(host)
    hwnd = int(host.winId())

    minimize = _caption_button(host, "Minimize")
    maximize = _caption_button(host, "Maximize")
    close = _caption_button(host, "Close")
    for button in (minimize, maximize, close):
        assert button.accessibleName()
        assert not button.toolTip()
        assert button.focusPolicy() == Qt.FocusPolicy.NoFocus

    _click_caption_button(host, minimize)
    assert host.isMinimized()
    host.showNormal()
    _show(host)

    maximize_label = maximize.accessibleName()
    _click_caption_button(host, maximize)
    wait_until(lambda: bool(native_api.is_zoomed(hwnd)), description="mouse maximize")
    wait_until(
        lambda: maximize.accessibleName() != maximize_label,
        description="restore action and accessible label",
    )
    _click_caption_button(host, maximize)
    wait_until(lambda: not native_api.is_zoomed(hwnd), description="mouse restore")
    wait_until(lambda: maximize.accessibleName() == maximize_label, description="maximize label")

    _click_caption_button(host, close)
    assert not host.isVisible()


def _click_caption_button(host, button):
    hwnd = int(host.winId())
    x, y = _widget_center(host, button)
    origin = _client_origin(hwnd)
    screen_x, screen_y = origin.x + x, origin.y + y
    hit = _hit(hwnd, screen_x, screen_y)
    packed = _point_parameter(x, y)
    if hit == 1:  # HTCLIENT
        _message(hwnd, 0x0201, 1, packed)  # WM_LBUTTONDOWN, MK_LBUTTON
    else:
        assert hit in (9, 20)  # HTMAXBUTTON, HTCLOSE
        _message(hwnd, 0x00A1, hit, _point_parameter(screen_x, screen_y))  # WM_NCLBUTTONDOWN
    _message(hwnd, 0x0202, 0, packed)  # WM_LBUTTONUP
    QCoreApplication.processEvents()


def test_snap_maximize_click_and_drag_out_use_native_mouse_capture(native_api, host_factory):
    if sys.getwindowsversion().build < 22000:
        pytest.skip("Requires the Windows 11 Snap Layouts hit test")
    host = host_factory()
    assert host.adapter.install()
    _show(host)
    hwnd = int(host.winId())
    maximize = _caption_button(host, "Maximize")

    def press():
        origin = _client_origin(hwnd)
        x, y = _widget_center(host, maximize)
        screen_x, screen_y = origin.x + x, origin.y + y
        assert _hit(hwnd, screen_x, screen_y) == 9  # HTMAXBUTTON
        _message(hwnd, 0x00A1, 9, _point_parameter(screen_x, screen_y))  # WM_NCLBUTTONDOWN
        assert native_api.get_capture() == hwnd
        assert maximize.isDown()
        return x, y

    x, y = press()
    outside = _point_parameter(x - round(80 * host.devicePixelRatioF()), y)
    _message(hwnd, 0x0200, 1, outside)  # WM_MOUSEMOVE after capture
    assert not maximize.isDown()
    _message(hwnd, 0x0202, 0, outside)  # WM_LBUTTONUP
    assert not native_api.get_capture()
    assert not host.isMaximized()

    press()
    _message(hwnd, 0x001F)  # WM_CANCELMODE
    assert not native_api.get_capture()
    assert not maximize.isDown()

    x, y = press()
    _message(hwnd, 0x0202, 0, _point_parameter(x, y))
    wait_until(host.isMaximized, description="mouse maximize")
    assert not native_api.get_capture()
    x, y = press()
    _message(hwnd, 0x0202, 0, _point_parameter(x, y))
    wait_until(lambda: not host.isMaximized(), description="mouse restore")


def test_caption_buttons_share_the_opaque_toolbar_background(native_api, host_factory):
    window = host_factory()
    previous = current_theme()
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    previous_stylesheet = app.styleSheet()
    try:
        assert window.adapter.install()
        _show(window)
        buttons = [_caption_button(window, name) for name in ("Minimize", "Maximize", "Close")]
        # Render the idle state without depending on the physical cursor position.
        window.hide()
        for theme_id in ("light", "dark"):
            activate_theme(theme_id)
            app.setStyleSheet(app_stylesheet())
            window.toolbar.apply_theme()
            window.adapter.apply_theme()
            QCoreApplication.processEvents()
            capture = window.toolbar.grab()
            image = capture.toImage()
            scale = capture.devicePixelRatio()
            for button in buttons:
                point = button.mapTo(window.toolbar, QPoint(4, 8))
                assert image.pixelColor(round(point.x() * scale), round(point.y() * scale)) == (
                    QColor(PALETTE.titlebar)
                )
    finally:
        activate_theme(previous.id)
        app.setStyleSheet(previous_stylesheet)
