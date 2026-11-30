from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QCoreApplication, QPoint, QRect, QSize, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QGuiApplication
from PySide6.QtQml import QQmlProperty
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QMainWindow,
    QPushButton,
    QStackedWidget,
    QToolButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from solin.controllers.main_window_nav import NAV_ITEMS, MainPage
from solin.styles.theme import PALETTE
from solin.ui.shell_metrics import NAVIGATION_PANEL_WIDTH, NAVIGATION_RAIL_WIDTH, NAVIGATION_SCRIM_ALPHA
from solin.ui.titlebar import TitleBar
from solin.widgets.common.horizontal_scroll_area import HorizontalScrollArea
from solin.widgets.navigation_shell import NavigationShell
from solin.widgets.navigation_sidebar import NavigationSidebar
from tests._qt import dispose_qobject, dispose_widget, show_and_activate, wait_for_geometry, wait_until


@pytest.fixture
def ui(request, monkeypatch):
    monkeypatch.setattr("solin.widgets.navigation_shell.prefers_reduced_motion", lambda: True)
    scenario = getattr(request, "param", None)
    dim_workspace = scenario == "dim workspace"
    window = QMainWindow()
    request.addfinalizer(lambda: dispose_widget(window))
    content = QWidget()
    stack = QStackedWidget()
    column = QVBoxLayout(content)
    column.setContentsMargins(0, 0, 0, 0)
    column.addWidget(stack)
    stack.addWidget(QWidget())
    control = QPushButton("Playback")
    column.addWidget(control)
    translate = Mock(side_effect=str)
    panel = NavigationSidebar(
        None,
        active_profile_id="test",
        active_profile_name="Test",
        translate=translate,
        native_overlay=QApplication.platformName() == "windows",
    )
    shell = NavigationShell(
        content, panel, translate=translate, dim_workspace=dim_workspace, parent=window
    )
    window.setCentralWidget(shell)
    if scenario == "scrolling dock":
        dock = HorizontalScrollArea()
        dock.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        strip = QWidget()
        strip_layout = QHBoxLayout(strip)
        strip_layout.setContentsMargins(0, 0, 0, 0)
        scene_buttons = QPushButton("First scene"), QPushButton("Last scene")
        for button in scene_buttons:
            strip_layout.addWidget(button)
        dock.setWidget(strip)
        dock_controls = (dock, *scene_buttons)
    else:
        dock = QPushButton("Scenes")
        dock_controls = (dock,)
    dock.setFixedHeight(40)
    if scenario != "late dock":
        shell.add_bottom_dock(dock)
    dock.hide()
    toggle = shell.findChild(QToolButton, options=Qt.FindChildOption.FindDirectChildrenOnly)
    return SimpleNamespace(
        window=window,
        shell=shell,
        content=content,
        stack=stack,
        control=control,
        dim_workspace=dim_workspace,
        dock=dock,
        dock_controls=dock_controls,
        panel=panel,
        toggle=toggle,
        translate=translate,
    )


def _drawer_width(ui):
    return ui.panel.root_item().property("drawerWidth")


def _focus_receiver(ui):
    view = ui.panel.native_view
    if view is not None and QGuiApplication.focusWindow() is view:
        return view
    return QApplication.focusWidget()


def test_reversing_and_resizing_never_reflows_the_content_or_dock(ui, monkeypatch):
    monkeypatch.setattr("solin.widgets.navigation_shell.prefers_reduced_motion", lambda: False)
    ui.dock.show()
    show_and_activate(ui.window, size=QSize(720, 440))
    changes = []
    ui.shell.expanded_changed.connect(changes.append)
    def bounds(widget):
        return QRect(widget.mapTo(ui.shell, QPoint()), widget.size())

    content, dock, toggle = (bounds(w) for w in (ui.content, ui.dock, ui.toggle))
    rail_width = NAVIGATION_RAIL_WIDTH
    assert content == QRect(rail_width, 0, 720 - rail_width, 400)
    assert dock == QRect(rail_width, 400, 720 - rail_width, 40)
    assert _drawer_width(ui) == rail_width
    assert ui.panel.y() == toggle.height()
    assert not ui.shell.is_expanded()
    view = ui.panel.native_view
    surface = view.geometry() if view is not None else None

    animation = ui.shell.findChild(
        QVariantAnimation, options=Qt.FindChildOption.FindDirectChildrenOnly
    )
    ui.toggle.click()
    middle = animation.duration() // 2
    animation.setCurrentTime(middle)
    intermediate = _drawer_width(ui)
    assert rail_width < intermediate < NAVIGATION_PANEL_WIDTH
    if view is not None:
        assert view.geometry() == surface
    assert (bounds(ui.content), bounds(ui.dock), bounds(ui.toggle)) == (
        content,
        dock,
        toggle,
    )
    ui.toggle.click()
    assert _drawer_width(ui) == intermediate
    animation.setCurrentTime(middle // 2)
    assert rail_width < _drawer_width(ui) < intermediate
    ui.toggle.click()
    animation.setCurrentTime(animation.duration())
    assert _drawer_width(ui) == NAVIGATION_PANEL_WIDTH
    if view is not None:
        assert view.geometry() == surface
    assert (bounds(ui.content), bounds(ui.dock), bounds(ui.toggle)) == (
        content,
        dock,
        toggle,
    )
    ui.window.resize(180, 286)
    assert _drawer_width(ui) == 180
    if view is not None:
        assert view.geometry() == QRect(0, ui.panel.y(), 180, ui.panel.height())
    assert bounds(ui.content) == QRect(rail_width, 0, 180 - rail_width, 246)
    assert bounds(ui.dock) == QRect(rail_width, 246, 180 - rail_width, 40)
    ui.shell.dismiss()
    assert changes == [True]  # Keep native views occluded through the closing animation.
    animation.setCurrentTime(0)
    assert changes == [True, False]
    assert _drawer_width(ui) == rail_width
    assert ui.toggle.hasFocus()


def test_titlebar_back_and_menu_toggle_share_horizontal_bounds(ui, monkeypatch):
    monkeypatch.setattr("solin.ui.titlebar.QGuiApplication.platformName", lambda: "offscreen")
    titlebar = TitleBar(ui.window, ui.shell.dismiss)
    titlebar.install()
    titlebar.set_back_available(True)
    show_and_activate(ui.window, size=QSize(600, 400))

    back = ui.window.findChild(QToolButton, "titleBarBackButton")
    assert back.isVisible()
    assert back.mapTo(ui.window, QPoint()).x() == ui.toggle.mapTo(ui.window, QPoint()).x()
    assert back.width() == ui.toggle.width()


def test_keyboard_focus_and_navigation_dismissal(ui, all_controls_tab_focus):
    show_and_activate(ui.window, size=QSize(600, 400))
    ui.panel.set_current_page(MainPage.TIMER)
    ui.control.setFocus()
    QTest.keyClick(ui.control, Qt.Key.Key_Tab)
    assert ui.toggle.hasFocus()
    assert _toggle_border(ui.toggle) == QColor(PALETTE.accent)
    QTest.keyClick(ui.toggle, Qt.Key.Key_Space)
    panel_input = ui.panel.native_view or ui.panel.focusProxy()
    assert ui.shell.is_expanded()

    def focused_label():
        if _focus_receiver(ui) is panel_input:
            action = ui.panel.quick_window().activeFocusItem()
            return action.property("text") if action is not None else None
        return None

    timer_label = next(item.label for item in NAV_ITEMS if item.page == MainPage.TIMER)
    wait_until(lambda: focused_label() == timer_label, description="selected page to gain focus")
    labels = [item.label for item in NAV_ITEMS] + ["Test"]
    for key, order in ((Qt.Key.Key_Tab, labels), (Qt.Key.Key_Backtab, labels[::-1])):
        for _ in order:
            if _focus_receiver(ui) is ui.toggle:
                break
            QTest.keyClick(_focus_receiver(ui), key)
            QApplication.processEvents()
        assert _focus_receiver(ui) is ui.toggle
        for label in order:
            QTest.keyClick(_focus_receiver(ui), key)
            wait_until(lambda label=label: focused_label() == label, description=f"focus on {label}")
        QTest.keyClick(panel_input, key)
        wait_until(lambda: _focus_receiver(ui) is ui.toggle, description="focus to wrap to toggle")

    QTest.keyClick(ui.toggle, Qt.Key.Key_Tab)
    wait_until(lambda: focused_label() == labels[0], description="first destination to gain focus")
    QTest.keyClick(panel_input, Qt.Key.Key_Escape)
    wait_until(ui.toggle.hasFocus, description="Escape to return focus to the menu toggle")
    assert ui.toggle.hasFocus() and not ui.shell.is_expanded()
    assert _toggle_border(ui.toggle) == QColor(PALETTE.accent)
    for key, start, label in (
        (Qt.Key.Key_Tab, ui.toggle, labels[0]), (Qt.Key.Key_Backtab, ui.control, labels[-1]),
    ):
        start.setFocus(Qt.FocusReason.OtherFocusReason)
        QTest.keyClick(start, key)
        wait_until(lambda label=label: focused_label() == label, description=f"focus on {label}")
    ui.toggle.click()
    ui.control.setFocus()
    ui.shell.close_for_navigation()
    assert ui.control.hasFocus() and not ui.shell.is_expanded()


def test_drawer_clips_labels_without_reflowing_or_hiding_them_early(ui, monkeypatch):
    monkeypatch.setattr("solin.widgets.navigation_shell.prefers_reduced_motion", lambda: False)
    show_and_activate(ui.window, size=QSize(620, 500))
    animation = ui.shell.findChild(QVariantAnimation)
    ui.toggle.click()
    animation.setCurrentTime(animation.duration())
    wait_until(
        lambda: ui.panel.quick_window().activeFocusItem() is not None,
        description="drawer to receive focus",
    )
    action = ui.panel.quick_window().activeFocusItem()
    label = next(
        item for item in action.property("contentItem").childItems() if item.inherits("QQuickText")
    )
    expanded_width = label.width()
    assert label.isVisible() and expanded_width > 0

    ui.shell.dismiss()
    assert label.isVisible()
    assert not action.property("tooltipText")
    animation.setCurrentTime(animation.duration() // 2)
    assert _drawer_width(ui) < NAVIGATION_PANEL_WIDTH
    assert label.isVisible() and label.width() == expanded_width
    animation.setCurrentTime(0)
    assert not label.isVisible()
    assert action.property("tooltipText")

    ui.toggle.click()
    animation.setCurrentTime(animation.duration() // 2)
    assert _drawer_width(ui) < NAVIGATION_PANEL_WIDTH
    assert label.isVisible() and label.width() == expanded_width


@pytest.mark.parametrize("ui", [None, "scrolling dock"], indirect=True)
def test_collapsed_sidebar_tabs_through_late_page_controls_before_dock(ui, all_controls_tab_focus):
    ui.dock.show()
    page = QWidget()
    layout = QVBoxLayout(page)
    first = QPushButton("First page control")
    last = QPushButton("Last page control")
    layout.addWidget(first)
    layout.addWidget(last)
    ui.stack.addWidget(page)
    ui.stack.setCurrentWidget(page)
    show_and_activate(ui.window, size=QSize(680, 550))

    ui.toggle.setFocus()
    QTest.keyClick(ui.toggle, Qt.Key.Key_Backtab)
    wait_until(ui.dock_controls[-1].hasFocus, description="last dock control from menu")

    ui.panel.focus_edge(False)
    panel_input = ui.panel.native_view or ui.panel.focusProxy()
    wait_until(lambda: _focus_receiver(ui) is panel_input, description="profile focus")
    order = (ui.control, first, last, *ui.dock_controls)
    for following in (*order, ui.toggle):
        QTest.keyClick(_focus_receiver(ui), Qt.Key.Key_Tab)
        wait_until(following.hasFocus, description=f"Tab to {following}")
    for following in reversed(order):
        QTest.keyClick(_focus_receiver(ui), Qt.Key.Key_Backtab)
        wait_until(following.hasFocus, description=f"Backtab to {following}")
    QTest.keyClick(ui.control, Qt.Key.Key_Backtab)
    wait_until(lambda: _focus_receiver(ui) is panel_input, description="return to profile")
    assert ui.panel.quick_window().activeFocusItem().property("text") == "Test"


@pytest.mark.parametrize("key", [Qt.Key.Key_Return, Qt.Key.Key_Enter])
def test_menu_toggle_opens_with_enter(ui, key):
    show_and_activate(ui.window, size=QSize(620, 480))
    ui.toggle.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyPress(ui.toggle, key)
    assert ui.toggle.isDown()
    assert not ui.shell.is_expanded()
    QTest.keyRelease(ui.toggle, key)
    assert ui.shell.is_expanded()


def _toggle_border(toggle):
    return toggle.grab().toImage().pixelColor(0, toggle.height() // 2)


def test_mouse_toggle_keeps_focus_without_a_focus_outline(ui):
    show_and_activate(ui.window, size=QSize(600, 400))
    ui.panel.set_current_page(MainPage.BROWSER)
    QTest.mouseClick(ui.toggle, Qt.MouseButton.LeftButton)
    assert ui.shell.is_expanded()
    wait_until(
        lambda: ui.panel.quick_window().activeFocusItem() is not None,
        description="selected destination to receive focus",
    )
    action = ui.panel.quick_window().activeFocusItem()
    assert action.property("selected")
    background = action.property("background")
    assert QQmlProperty.read(background, "border.width") == 0

    QTest.mouseClick(ui.toggle, Qt.MouseButton.LeftButton)
    wait_until(lambda: _focus_receiver(ui) is ui.toggle, description="toggle to regain focus")
    assert ui.toggle.hasFocus() and not ui.shell.is_expanded()
    assert _toggle_border(ui.toggle) != QColor(PALETTE.accent)

    QTest.keyClick(ui.toggle, Qt.Key.Key_Space)
    assert ui.shell.is_expanded()
    wait_until(action.hasActiveFocus, description="keyboard focus to return to the selected destination")
    assert QQmlProperty.read(background, "border.width") > 0


def test_rejected_native_focus_request_does_not_style_later_activation(ui, monkeypatch):
    view = ui.panel.native_view
    if view is None:
        pytest.skip("requires the Windows focus bridge")
    show_and_activate(ui.window, size=QSize(600, 400))
    ui.toggle.setFocus(Qt.FocusReason.TabFocusReason)
    with monkeypatch.context() as activation:
        activation.setattr(view, "requestActivate", lambda: None)
        QTest.keyClick(ui.toggle, Qt.Key.Key_Space)
        assert QGuiApplication.focusWindow() is not view

    view.requestActivate()
    wait_until(lambda: _focus_receiver(ui) is view, description="independent native activation")
    action = view.activeFocusItem()
    assert not action.property("visualFocus")


def test_native_destination_tooltip_closes_when_the_drawer_opens(ui, request):
    view = ui.panel.native_view
    if view is None:
        pytest.skip("requires the native sidebar surface")
    request.addfinalizer(QToolTip.hideText)
    show_and_activate(ui.window, size=QSize(600, 500))
    point = QPoint(NAVIGATION_RAIL_WIDTH // 2, 15)
    QTest.mouseMove(view, point)
    wait_until(QToolTip.isVisible, description="native destination tooltip")
    assert QToolTip.text() == NAV_ITEMS[0].label
    ui.toggle.click()
    wait_until(lambda: not QToolTip.isVisible(), description="tooltip to close on expansion")


def test_native_surface_can_be_destroyed_before_its_widget(ui, monkeypatch):
    view = ui.panel.native_view
    if view is None:
        pytest.skip("requires the Windows sidebar surface")
    exceptions = []
    monkeypatch.setattr(sys, "excepthook", lambda _type, error, _trace: exceptions.append(error))
    show_and_activate(ui.window, size=QSize(600, 500))
    ui.toggle.click()
    wait_until(lambda: _focus_receiver(ui) is view, description="native sidebar focus")
    dispose_qobject(view)
    assert ui.panel.native_view is None
    QCoreApplication.processEvents()

    ui.window.hide()
    QCoreApplication.processEvents()
    assert not exceptions


def _windows_window_at(widget, point):
    from ctypes import POINTER, WinDLL, byref, wintypes

    user32 = WinDLL("user32", use_last_error=True)
    user32.ClientToScreen.argtypes = [wintypes.HWND, POINTER(wintypes.POINT)]
    user32.WindowFromPoint.argtypes = [wintypes.POINT]
    user32.WindowFromPoint.restype = wintypes.HWND
    scale = widget.devicePixelRatioF()
    client = wintypes.POINT(round(point.x() * scale), round(point.y() * scale))
    assert user32.ClientToScreen(int(widget.winId()), byref(client))
    return user32.WindowFromPoint(client)


def _scrim_pointer_action(ui, start: QPoint, end: QPoint | None = None):
    """Send input through the same window system that owns the backdrop."""
    if QApplication.platformName() == "cocoa":
        from ctypes import c_void_p

        import AppKit
        import objc

        view = objc.objc_object(c_void_p=c_void_p(int(ui.window.winId())))
        window = view.window()

        def send(kind, position):
            point = ui.window.mapFromGlobal(position)
            location = view.convertPoint_toView_((point.x(), point.y()), None)
            event = AppKit.NSEvent.mouseEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_clickCount_pressure_(
                kind, location, 0, AppKit.NSProcessInfo.processInfo().systemUptime(),
                window.windowNumber(), None, 0, 1, 1.0,
            )
            window.sendEvent_(event)

        send(AppKit.NSEventTypeLeftMouseDown, start)
        if end is not None:
            send(AppKit.NSEventTypeLeftMouseDragged, end)
        send(AppKit.NSEventTypeLeftMouseUp, start if end is None else end)
        return

    surface = ui.shell._windows_scrim or ui.shell._scrim
    if isinstance(surface, QWidget):
        assert QApplication.widgetAt(start) is surface
    else:
        point = ui.shell.mapFromGlobal(start)
        handle = int(surface.winId())
        wait_until(
            lambda: _windows_window_at(ui.shell, point) == handle,
            description=lambda: f"native backdrop {handle} to receive input at {point}"
            f", found HWND {_windows_window_at(ui.shell, point)}",
        )
    press = surface.mapFromGlobal(start)
    if end is None:
        QTest.mouseClick(surface, Qt.MouseButton.LeftButton, pos=press)
    else:
        release = surface.mapFromGlobal(end)
        QTest.mousePress(surface, Qt.MouseButton.LeftButton, pos=press)
        QTest.mouseMove(surface, release)
        QTest.mouseRelease(surface, Qt.MouseButton.LeftButton, pos=release)


@pytest.mark.parametrize("target", ["control", "dock"])
def test_background_click_only_dismisses_the_overlay(ui, target):
    ui.dock.show()
    if ui.panel.native_view is not None:
        ui.window.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
    show_and_activate(ui.window, size=QSize(700, 430))
    button = getattr(ui, target)
    clicks = Mock()
    button.clicked.connect(clicks)
    ui.toggle.click()
    position = button.mapToGlobal(button.rect().center())
    _scrim_pointer_action(ui, position)
    assert not ui.shell.is_expanded()
    assert ui.toggle.hasFocus()
    assert _toggle_border(ui.toggle) != QColor(PALETTE.accent)
    clicks.assert_not_called()
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    clicks.assert_called_once()


@pytest.mark.parametrize("end", [QPoint(120, 85), QPoint(-8, 85), QPoint(700, 85)])
def test_drag_released_outside_exposed_scrim_keeps_drawer_open(ui, end):
    if ui.panel.native_view is not None:
        ui.window.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
    show_and_activate(ui.window, size=QSize(620, 480))
    navigate = Mock()
    ui.panel.page_requested.connect(navigate)
    ui.toggle.click()
    _scrim_pointer_action(ui, ui.shell.mapToGlobal(QPoint(380, 85)), ui.shell.mapToGlobal(end))
    assert ui.shell.is_expanded()
    navigate.assert_not_called()


@pytest.mark.skipif(QApplication.platformName() != "cocoa", reason="requires native Cocoa widgets")
def test_cocoa_backdrop_accepts_the_window_activation_click(ui):
    from ctypes import c_void_p

    import objc

    from solin.ui.navigation_scrim_macos import SolinNavigationScrimView

    show_and_activate(ui.window, size=QSize(600, 360))
    ui.toggle.click()
    view = objc.objc_object(c_void_p=c_void_p(int(ui.shell.internalWinId())))
    point = view.convertPoint_toView_((380, 85), view.superview())
    receiver = view.hitTest_(point)

    assert isinstance(receiver, SolinNavigationScrimView)
    assert receiver.acceptsFirstMouse_(None)


@pytest.mark.skipif(QApplication.platformName() != "cocoa", reason="requires native Cocoa widgets")
@pytest.mark.parametrize("ui", ["late dock"], indirect=True)
def test_cocoa_backdrop_blocks_a_dock_added_while_open(ui):
    show_and_activate(ui.window, size=QSize(600, 360))
    ui.toggle.click()
    dock = ui.dock
    ui.shell.add_bottom_dock(dock)
    dock.show()
    clicks = Mock()
    dock.clicked.connect(clicks)
    wait_until(lambda: dock.isVisible() and dock.y() > 0, description="laid out dock")

    _scrim_pointer_action(ui, dock.mapToGlobal(dock.rect().center()))

    assert not ui.shell.is_expanded()
    clicks.assert_not_called()


def test_shell_refreshes_both_the_toggle_and_the_panel(ui, monkeypatch):
    refresh = Mock(wraps=ui.panel.apply_theme)
    monkeypatch.setattr(ui.panel, "apply_theme", refresh)
    ui.shell.apply_theme()
    refresh.assert_called_once_with()
    ui.translate.side_effect = lambda source: "translated " + source
    ui.shell.retranslate()
    assert ui.toggle.accessibleName() == ui.toggle.toolTip()
    assert ui.toggle.accessibleName().startswith("translated ")
    assert ui.panel.root_item().property("switchProfileText").startswith("translated ")


def _screen_pixel(widget, point):
    # Read the desktop compositor, including GPU textures and foreign child windows.
    screen = widget.screen()
    pos = widget.mapToGlobal(point) - screen.geometry().topLeft()
    return screen.grabWindow(0, pos.x(), pos.y(), 2, 2).toImage().pixelColor(0, 0)


def _dimmed_color(color: QColor, progress: float = 1.0) -> QColor:
    factor = 1 - progress * NAVIGATION_SCRIM_ALPHA / 255
    return QColor(*(round(channel * factor) for channel in color.getRgb()[:3]))


@pytest.mark.parametrize("ui", [None, "dim workspace"], indirect=True, ids=["disabled", "enabled"])
def test_workspace_pixels_follow_the_drawer_transition(ui, monkeypatch):
    monkeypatch.setattr("solin.widgets.navigation_shell.prefers_reduced_motion", lambda: False)
    color = QColor("#40dc60")
    ui.content.setStyleSheet(f"background-color: {color.name()};")
    platform = QApplication.platformName()
    if platform == "windows":
        ui.window.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
    show_and_activate(ui.window, size=QSize(600, 400))
    point = QPoint(400, 100)
    animation = ui.shell.findChild(
        QVariantAnimation, options=Qt.FindChildOption.FindDirectChildrenOnly
    )
    duration = animation.duration()

    def pixel():
        if platform == "windows":
            return _screen_pixel(ui.shell, point)
        if platform == "cocoa":
            grab = ui.window.screen().grabWindow(ui.window.winId())
        else:
            grab = ui.window.grab()
        scale = grab.devicePixelRatio()
        position = ui.shell.mapTo(ui.window, point)
        return grab.toImage().pixelColor(round(position.x() * scale), round(position.y() * scale))

    def expect_pixel(progress):
        expected = _dimmed_color(color, progress) if ui.dim_workspace else color
        sampled = QColor()

        def matches():
            nonlocal sampled
            sampled = pixel()
            return sampled.isValid() and all(
                abs(actual - target) <= 3
                for actual, target in zip(sampled.getRgb()[:3], expected.getRgb()[:3], strict=True)
            )

        wait_until(matches, description=lambda: f"workspace color {expected.name()}, got {sampled.name()}")

    expect_pixel(0)
    ui.toggle.click()
    animation.pause()
    expect_pixel(0)
    animation.setCurrentTime(duration // 2)
    expect_pixel(0.5)
    animation.resume()
    animation.setCurrentTime(duration)
    expect_pixel(1)

    ui.toggle.click()
    animation.pause()
    animation.setCurrentTime(duration // 2)
    expect_pixel(0.5)
    ui.toggle.click()
    expect_pixel(0.5)
    ui.toggle.click()
    animation.resume()
    animation.setCurrentTime(0)
    assert not ui.shell.is_expanded()
    expect_pixel(0)


@pytest.mark.skipif(QApplication.platformName() != "cocoa", reason="requires native Cocoa widgets")
@pytest.mark.parametrize("ui", ["dim workspace"], indirect=True)
def test_cocoa_compositor_dims_the_live_browser_and_tracks_resize(ui, tmp_path):
    from sideview import NativeWebView

    from solin.controllers.main_window_ui_controller import MainWindowUiController
    from solin.ui.titlebar_macos import MacTitleBar

    MainWindowUiController._prime_native_cursor_hosts(ui.shell, ui.content, ui.stack)
    browser = NativeWebView(
        ui.stack, session_data_root=tmp_path, html="<body style='margin:0;background:#40dc60'></body>"
    )
    ui.stack.setCurrentIndex(ui.stack.addWidget(browser))
    titlebar = MacTitleBar(ui.window, lambda: None)
    assert titlebar.install()
    show_and_activate(ui.window, size=QSize(600, 360))

    def colors():
        # Capture the composed client area of our window, including native child views.
        grab = ui.window.screen().grabWindow(ui.window.winId())
        image = grab.toImage()
        scale = grab.devicePixelRatio()
        points = (
            QPoint(NAVIGATION_RAIL_WIDTH + 2, 10),
            QPoint(ui.shell.width() - 10, 10),
            QPoint(ui.shell.width() - 10, ui.shell.height() - 55),
        )
        return [
            image.pixelColor(round(point.x() * scale), round(point.y() * scale))
            for point in (ui.shell.mapTo(ui.window, p) for p in points)
        ]

    def expect_pixels(expected: QColor):
        samples = []

        def matches():
            samples[:] = colors()
            return all(
                abs(pixel.red() - expected.red()) <= 3
                and abs(pixel.green() - expected.green()) <= 3
                and abs(pixel.blue() - expected.blue()) <= 3
                for pixel in samples
            )

        wait_until(matches, description=lambda: f"color around {expected.name()}, sampled {samples}")

    green, red = QColor("#40dc60"), QColor("#e03020")
    expect_pixels(green)
    ui.toggle.click()
    expect_pixels(_dimmed_color(green))
    browser.eval_js("document.body.style.background = '#e03020'")
    expect_pixels(_dimmed_color(red))
    resized = QSize(660, 400)
    ui.window.resize(resized)
    wait_for_geometry(ui.shell, size=resized)
    expect_pixels(_dimmed_color(red))
    ui.window.hide()
    show_and_activate(ui.window)
    expect_pixels(_dimmed_color(red))

    _scrim_pointer_action(ui, ui.shell.mapToGlobal(QPoint(ui.shell.width() - 10, 100)))
    assert not ui.shell.is_expanded()
    expect_pixels(red)


windows_compositor = pytest.mark.skipif(
    QApplication.platformName() != "windows",
    reason="requires the Windows compositor",
)


@windows_compositor
@pytest.mark.parametrize("ui", [None, "dim workspace"], indirect=True, ids=["disabled", "enabled"])
def test_workspace_stays_visible_when_resizing_the_native_overlay(ui):
    ui.window.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
    show_and_activate(ui.window, size=QSize(600, 400))

    def expect_color(color, *, opened=False):
        ui.content.setStyleSheet(f"background-color: {color.name()};")
        expected = _dimmed_color(color) if opened and ui.dim_workspace else color
        point = QPoint(ui.shell.width() - 20, 100)
        wait_until(
            lambda: (pixel := _screen_pixel(ui.shell, point)).isValid()
            and all(
                abs(actual - target) <= 3
                for actual, target in zip(pixel.getRgb()[:3], expected.getRgb()[:3], strict=True)
            ),
            description=lambda: f"workspace color {expected.name()}, got {_screen_pixel(ui.shell, point).name()}",
        )

    ui.window.resize(640, 420)
    wait_for_geometry(ui.shell, size=QSize(640, 420))
    expect_color(QColor("#40dc60"))
    ui.toggle.click()
    expect_color(QColor("#e06040"), opened=True)

    ui.window.resize(670, 440)
    wait_for_geometry(ui.shell, size=QSize(670, 440))
    expect_color(QColor("#40dc60"), opened=True)
    _scrim_pointer_action(ui, ui.shell.mapToGlobal(QPoint(ui.shell.width() - 20, 100)))
    assert not ui.shell.is_expanded()
    expect_color(QColor("#e06040"))


@windows_compositor
@pytest.mark.parametrize("ui", ["dim workspace"], indirect=True)
def test_compositor_dims_live_quick_toolbar_and_blocks_its_native_hit_target(ui):
    from solin.controllers.main_window_ui_controller import MainWindowUiController

    from solin.styles.theme import QML_THEME
    from solin.widgets.quick_access_toolbar import QuickAccessToolbar

    toolbar = QuickAccessToolbar(
        None,
        None,
        ui.content,
        obs_settings=Mock(),
        auto_key_settings=Mock(),
        app_settings=Mock(hover_popup_ids=lambda: ()),
    )
    toolbar.qml_load_handle.start()
    toolbar.show()
    wait_until(lambda: toolbar.rootObject() is not None, description="loaded toolbar QML")

    def set_surface(color):
        toolbar.rootContext().setContextProperty("appTheme", {**QML_THEME, "surfaceChrome": color})

    set_surface("#28dc50")
    MainWindowUiController._prime_native_cursor_hosts(ui.shell, ui.content, ui.stack)
    ui.window.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
    show_and_activate(ui.window, size=QSize(600, 360))
    toolbar.raise_()
    point = QPoint(toolbar.rect().center().x(), 4)

    def pixel():
        return _screen_pixel(toolbar, point)

    wait_until(
        lambda: pixel().green() > 201 and pixel().red() < 60, description="visible green toolbar"
    )

    scrim = ui.shell._windows_scrim
    assert _windows_window_at(toolbar, point) != int(scrim.winId())
    ui.toggle.click()
    wait_until(
        lambda: 160 < pixel().green() < 200 and pixel().red() < 45,
        description=lambda: f"dimmed green toolbar, sampled {pixel().name()}",
    )
    set_surface("#2040e0")
    wait_until(
        lambda: 160 < pixel().blue() < 200 and pixel().green() < 70,
        description="live blue toolbar beneath the scrim",
    )

    assert _windows_window_at(toolbar, point) == int(scrim.winId())
    assert _windows_window_at(ui.toggle, ui.toggle.rect().center()) != int(scrim.winId())
    QTest.mouseClick(
        scrim, Qt.MouseButton.LeftButton, pos=scrim.mapFromGlobal(toolbar.mapToGlobal(point))
    )
    wait_until(
        lambda: pixel().blue() > 201 and pixel().red() < 60, description="restored live toolbar"
    )
    assert not ui.shell.is_expanded()
    assert _windows_window_at(toolbar, point) != int(scrim.winId())


@windows_compositor
@pytest.mark.parametrize("ui", ["dim workspace"], indirect=True)
def test_foreign_webview2_pixels_stay_live_beneath_the_drawer(ui, tmp_path):
    from sideview import NativeWebView

    from solin.controllers.main_window_ui_controller import MainWindowUiController

    MainWindowUiController._prime_native_cursor_hosts(ui.shell, ui.content, ui.stack)
    view = NativeWebView(
        ui.stack, session_data_root=tmp_path, html="<body style='background:#20e040'></body>"
    )
    ui.stack.setCurrentIndex(ui.stack.addWidget(view))
    ui.window.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
    show_and_activate(ui.window, size=QSize(640, 360))
    point = view.rect().center()

    def pixel():
        return _screen_pixel(view, point)

    wait_until(
        lambda: pixel().name() == "#20e040", description="visible WebView2 page", timeout_ms=15000
    )
    ui.toggle.click()
    wait_until(
        lambda: 165 < pixel().green() < 194 and pixel().red() < 40,
        description=lambda: f"dimmed WebView2 page, sampled {pixel().name()}",
    )
    previous_width = view.width()
    resized = QSize(690, 400)
    ui.window.resize(resized)
    wait_for_geometry(ui.shell, size=resized)
    wait_until(lambda: view.width() > previous_width + 20, description="resized WebView2 viewport")
    point = QPoint(view.width() - 20, view.height() // 2)
    view.eval_js("document.body.style.background = '#e03020'")
    wait_until(
        lambda: 165 < pixel().red() < 194 and pixel().green() < 48,
        description="updated WebView2 frame through the scrim",
    )
    ui.shell.dismiss()
    wait_until(lambda: pixel().name() == "#e03020", description="undimmed live WebView2 page")
