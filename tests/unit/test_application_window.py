from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QByteArray, QEvent, Qt, Signal
from PySide6.QtGui import QCloseEvent, QColor, QIcon, QKeySequence, QSurface
from PySide6.QtQuick import QSGRendererInterface
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit, QToolButton, QWidget

from solin.bootstrap import profile_flow
from solin.bootstrap.application_window import (
    _GRAPHICS_API_SURFACE_TYPES,
    _quick_surface_type,
    ApplicationWindow,
    ApplicationWindowState,
)
from solin.core.profiles.models import ProfileInfo
from solin.styles.theme import PALETTE, activate_theme, app_stylesheet, current_theme
from solin.ui.titlebar import _QtTitleBar, back_shortcut_sequences, back_tooltip
from tests._qt import dispose_widget, key_click, show_and_activate, wait_for_geometry, wait_until


_APP = QApplication.instance() or QApplication([])


def _ignore_geometry(_geometry: QByteArray) -> None:
    pass


class _CancellableLoad:
    def __init__(self) -> None:
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True


class _Runtime(QWidget):
    first_frame_presented = Signal()
    switch_profile_requested = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.shutdown_called = False
        self.handoff_completed = False
        self.opened_files: list[str] = []
        self.events: list[object] = []
        self.construction_aborted = False
        self.construction_committed = False

    def abort_construction(self) -> None:
        self.construction_aborted = True

    def commit_construction(self) -> None:
        self.construction_committed = True

    def complete_startup_handoff(self) -> None:
        self.handoff_completed = True
        self.events.append("handoff")

    def open_media_files(self, paths: list[str]) -> None:
        self.opened_files.extend(paths)
        self.events.append(("open", list(paths)))

    def shutdown(self) -> None:
        self.shutdown_called = True


@pytest.mark.parametrize(
    ("platform", "quick_env"),
    [
        ("offscreen", {}),
        ("windows", {"QT_QUICK_BACKEND": "software"}),
        ("windows", {"QSG_RHI_BACKEND": "software"}),
    ],
    ids=["offscreen", "windows-software", "windows-invalid-rhi"],
)
def test_application_window_keeps_one_native_window_through_hydration(platform, quick_env) -> None:
    if platform == "windows" and _APP.platformName() != "windows":
        pytest.skip("Requires the native Windows Qt platform")

    script = """
import json
import os
from PySide6.QtCore import QByteArray, Signal
from PySide6.QtGui import QSurface
from PySide6.QtQuick import QSGRendererInterface
from PySide6.QtQuickWidgets import QQuickWidget
from PySide6.QtWidgets import QApplication, QWidget
from solin.bootstrap.application_window import ApplicationWindow, _GRAPHICS_API_SURFACE_TYPES
from tests._qt import wait_until

class Runtime(QWidget):
    first_frame_presented = Signal()
    switch_profile_requested = Signal()
    def __init__(self, parent):
        super().__init__(parent)
        self.quick_surface = QQuickWidget(self)
        self.quick_surface.setFixedSize(1, 1)
        self._painted = False
    def abort_construction(self): pass
    def commit_construction(self): pass
    def complete_startup_handoff(self): pass
    def open_media_files(self, paths): pass
    def shutdown(self): pass
    def paintEvent(self, event):
        super().paintEvent(event)
        if not self._painted:
            self._painted = True
            self.first_frame_presented.emit()

app = QApplication([])
window = ApplicationWindow(
    width=900,
    height=700,
    geometry=QByteArray(),
    save_geometry=lambda _geometry: None,
    pending_files=[],
)
loading_frames = []
application_frames = []
window.loading_frame_presented.connect(lambda: loading_frames.append(True))
window.application_frame_presented.connect(lambda: application_frames.append(True))
window.show()
wait_until(lambda: bool(loading_frames), description="loading frame", timeout_ms=5000)
native_id = int(window.winId())
surface = window.windowHandle().surfaceType()
window.begin_hydration()
runtime = Runtime(window.content_parent())
if app.platformName() == "windows":
    renderer = runtime.quick_surface.quickWindow().rendererInterface().graphicsApi()
    if os.environ.get("QT_QUICK_BACKEND") == "software":
        assert renderer == QSGRendererInterface.GraphicsApi.Software
    expected_surface = _GRAPHICS_API_SURFACE_TYPES.get(renderer, QSurface.SurfaceType.RasterSurface)
    assert surface == expected_surface, (renderer, surface)
window.register_runtime_candidate(runtime)
runtime_paint_state = []
runtime.first_frame_presented.connect(lambda: runtime_paint_state.append({
    "window_visible": window.isVisible(),
    "loading_visible": window._loading_canvas.isVisible(),
    "same_native_id": int(window.winId()) == native_id,
}))
window.install_runtime(runtime)
wait_until(lambda: bool(application_frames), description="application frame", timeout_ms=5000)
visible_top_levels = [widget for widget in app.topLevelWidgets() if widget.isVisible()]
print(json.dumps({
    "loading": loading_frames,
    "application": application_frames,
    "runtime_paint_state": runtime_paint_state,
    "same_native_id": int(window.winId()) == native_id,
    "window_visible": window.isVisible(),
    "top_levels": len(visible_top_levels),
    "size": [window.width(), window.height()],
}))
window.close()
"""
    environment = os.environ.copy()
    environment["QT_QPA_PLATFORM"] = platform
    if platform == "windows":
        for name in ("QT_QUICK_BACKEND", "QMLSCENE_DEVICE", "QSG_RHI_BACKEND"):
            environment.pop(name, None)
        environment.update(quick_env)
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[2],
        env=environment,
        capture_output=True,
        check=False,
        text=True,
        timeout=20,
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "loading": [True],
        "application": [True],
        "runtime_paint_state": [
            {
                "window_visible": True,
                "loading_visible": True,
                "same_native_id": True,
            }
        ],
        "same_native_id": True,
        "window_visible": True,
        "top_levels": 1,
        "size": [900, 700],
    }


def test_application_window_starts_with_loading_canvas() -> None:
    window = ApplicationWindow(
        width=900,
        height=700,
        geometry=QByteArray(),
        save_geometry=_ignore_geometry,
        pending_files=[],
    )

    assert window._content_stack.currentWidget() is window._loading_canvas
    surface_type = _quick_surface_type()
    if surface_type != QSurface.SurfaceType.RasterSurface:
        assert window.windowHandle() is not None
        assert window.windowHandle().surfaceType() == surface_type


@pytest.mark.parametrize("integrated", [False, True])
def test_toolbar_back_keeps_content_geometry_and_does_not_take_focus(monkeypatch, integrated):
    monkeypatch.setattr("solin.ui.titlebar.QGuiApplication.platformName", lambda: "offscreen")
    monkeypatch.setattr("solin.ui.titlebar.prefers_reduced_motion", lambda: True)
    window = ApplicationWindow(
        width=900,
        height=700,
        geometry=QByteArray(),
        save_geometry=_ignore_geometry,
        pending_files=[],
    )
    try:
        toolbar = window.findChild(_QtTitleBar, "mainWindowTitleBar")
        assert toolbar is not None
        toolbar.set_integrated(integrated)
        persistent = not integrated
        window.show()
        _APP.processEvents()
        back = window.findChild(QToolButton, "titleBarBackButton")
        assert back is not None
        assert back.isVisible() == persistent
        assert not back.isEnabled()
        back_geometry = back.geometry()
        if persistent:
            arrow = back.icon()
            assert not arrow.isNull()
            assert arrow.pixmap(back.iconSize(), QIcon.Mode.Disabled).toImage() != (
                arrow.pixmap(back.iconSize(), QIcon.Mode.Normal).toImage()
            )
        else:
            assert back.icon().isNull()

        assert window.begin_hydration()
        runtime = _Runtime(window.content_parent())
        window.register_runtime_candidate(runtime)
        window.install_runtime(runtime)
        runtime.first_frame_presented.emit()
        window.complete_startup_handoff()
        _APP.processEvents()
        geometry = window.content_parent().geometry()

        requests = []
        window.back_requested.connect(lambda: requests.append(True))
        window.set_back_available(True)
        _APP.processEvents()
        assert back.isVisible() and back.isEnabled()
        assert back.accessibleName()
        assert window.content_parent().geometry() == geometry

        assert back.focusPolicy() == Qt.FocusPolicy.NoFocus
        QTest.mouseClick(back, Qt.MouseButton.LeftButton)
        assert not back.hasFocus()
        assert requests == [True]
        window.set_back_available(False)
        _APP.processEvents()
        assert back.isVisible() == persistent
        assert not back.isEnabled()
        back.click()
        assert requests == [True]
        if persistent:
            assert back.geometry() == back_geometry
        assert window.content_parent().geometry() == geometry

        if integrated:
            toolbar.set_integrated(False)
            _APP.processEvents()
            assert back.isVisible()
            assert not back.icon().isNull()
    finally:
        window.close()
        window.deleteLater()


@pytest.mark.parametrize("theme_id", ["light", "dark"])
def test_titlebar_navigation_slot_uses_the_titlebar_background(monkeypatch, theme_id) -> None:
    monkeypatch.setattr("solin.ui.titlebar.QGuiApplication.platformName", lambda: "offscreen")
    monkeypatch.setattr("solin.ui.titlebar.prefers_reduced_motion", lambda: True)
    previous_theme = current_theme()
    previous_stylesheet = _APP.styleSheet()
    window = None
    try:
        activate_theme(theme_id)
        _APP.setStyleSheet(app_stylesheet())
        window = ApplicationWindow(
            width=900,
            height=700,
            geometry=QByteArray(),
            save_geometry=_ignore_geometry,
            pending_files=[],
        )
        toolbar = window.findChild(_QtTitleBar, "mainWindowTitleBar")
        assert toolbar is not None
        toolbar.set_integrated(True)
        window.show()
        assert window.begin_hydration()
        runtime = _Runtime(window.content_parent())
        window.register_runtime_candidate(runtime)
        window.install_runtime(runtime)
        runtime.first_frame_presented.emit()
        window.complete_startup_handoff()
        _APP.processEvents()
        back = window.findChild(QToolButton, "titleBarBackButton")
        assert back is not None
        slot = toolbar.findChild(QWidget, "titleBarNavigationSlot")
        assert slot is not None
        expected = QColor(PALETTE.titlebar)
        slot_origin = slot.mapTo(toolbar, slot.rect().topLeft())
        sample_points = (
            (slot_origin.x() + 1, slot_origin.y() + 1),
            (toolbar.width() - 4, toolbar.height() // 2),
        )

        for can_go_back in (False, True):
            window.set_back_available(can_go_back)
            _APP.processEvents()
            assert back.isVisible() == can_go_back
            assert back.isEnabled() == can_go_back
            pixmap = toolbar.grab()
            image, scale = pixmap.toImage(), pixmap.devicePixelRatio()
            for x, y in sample_points:
                assert image.pixelColor(round(x * scale), round(y * scale)) == expected
    finally:
        if window is not None:
            window.close()
            window.deleteLater()
        activate_theme(previous_theme.id)
        _APP.setStyleSheet(previous_stylesheet)


def test_back_shortcut_and_navigation_guards_on_application_window(monkeypatch) -> None:
    sequences = back_shortcut_sequences()
    assert QKeySequence(Qt.Key.Key_Backspace) not in sequences
    assert sequences

    with monkeypatch.context() as backend:
        backend.setattr("solin.ui.titlebar.QGuiApplication.platformName", lambda: "offscreen")
        window = ApplicationWindow(
            width=900,
            height=700,
            geometry=QByteArray(),
            save_geometry=_ignore_geometry,
            pending_files=[],
        )
    shortcut = sequences[0][0]

    def press_back() -> None:
        key_click(window, shortcut.key(), shortcut.keyboardModifiers())

    try:
        requests = []
        window.back_requested.connect(lambda: requests.append(True))
        window.set_back_available(True)
        show_and_activate(window)
        # Blocked before READY state.
        press_back()
        assert requests == []

        assert window.begin_hydration()
        runtime = _Runtime(window.content_parent())
        editor = QLineEdit("edit", runtime)
        window.register_runtime_candidate(runtime)
        window.install_runtime(runtime)
        runtime.first_frame_presented.emit()
        window.complete_startup_handoff()
        _APP.processEvents()

        editor.setFocus()
        editor.end(False)
        key_click(window, Qt.Key.Key_Backspace)
        assert editor.text() == "edi"
        assert requests == []

        press_back()
        assert requests == [True]

        # Blocked while a modal window overlay (e.g. profile switcher) is open.
        back_button = window.findChild(QToolButton, "titleBarBackButton")
        assert back_button is not None
        assert back_button.toolTip() == back_tooltip()
        assert back_button.accessibleName() != back_button.toolTip()
        window.set_navigation_blocked(True)
        assert not back_button.isEnabled()
        press_back()
        assert requests == [True]

        window.set_navigation_blocked(False)
        assert back_button.isEnabled()
        press_back()
        assert requests == [True, True]

        # LanguageChange and theme refresh stay safe on the window chrome.
        _APP.sendEvent(window, QEvent(QEvent.Type.LanguageChange))
        window.refresh_title_bar_theme()
    finally:
        window.close()
        window.deleteLater()


def test_profile_switch_overlay_mounts_inside_content_parent_and_blocks_back(monkeypatch) -> None:
    with monkeypatch.context() as backend:
        backend.setattr("solin.ui.titlebar.QGuiApplication.platformName", lambda: "offscreen")
        window = ApplicationWindow(
            width=900,
            height=700,
            geometry=QByteArray(),
            save_geometry=_ignore_geometry,
            pending_files=[],
        )
    try:
        assert window.begin_hydration()
        runtime = _Runtime(window.content_parent())
        page_input = QLineEdit(runtime)
        page_input.setText("Unsaved edit")
        window.register_runtime_candidate(runtime)
        window.install_runtime(runtime)
        runtime.first_frame_presented.emit()
        window.complete_startup_handoff()
        show_and_activate(window)
        page_input.setFocus()
        assert window.focusWidget() is page_input

        current = ProfileInfo(id="current", name="Current")
        other = ProfileInfo(id="other", name="Other")
        profiles = SimpleNamespace(
            active_profile=current,
            profiles=[current, other],
            get_profile=lambda pid: current if pid == "current" else other,
        )
        controller = profile_flow.wire_profile_switch(
            _APP, [window], profiles, shutdown=lambda: None
        )
        back_button = window.findChild(QToolButton, "titleBarBackButton")
        assert back_button is not None
        requests = []
        window.back_requested.connect(lambda: requests.append(True))
        window.set_back_available(True)
        assert back_button.isEnabled()

        controller.open_selector()
        _APP.processEvents()
        assert controller._overlay is not None
        assert controller._overlay.parentWidget() is window.content_parent()
        assert not runtime.isVisible()
        assert controller._overlay.isAncestorOf(window.focusWidget())
        assert not back_button.isEnabled()
        window._request_back()
        assert requests == []

        controller._overlay.cancelled.emit()
        _APP.processEvents()
        assert runtime.isVisible()
        assert window.focusWidget() is page_input
        assert page_input.text() == "Unsaved edit"
        assert back_button.isEnabled()
        window._request_back()
        assert requests == [True]
    finally:
        window.close()
        window.deleteLater()


@pytest.mark.parametrize("width,height", [(-1, -1), (0, 0), (1, 1), (460, 600), (700, 620)])
def test_application_window_clamps_initial_size_and_resize_to_minimum(width, height) -> None:
    window = ApplicationWindow(
        width=width,
        height=height,
        geometry=QByteArray(),
        save_geometry=_ignore_geometry,
        pending_files=[],
    )
    try:
        assert (window.width(), window.height()) == (max(460, width), max(600, height))
        window.resize(700, 620)
        window.resize(1, 1)
        assert (window.width(), window.height()) == (460, 600)
    finally:
        window.close()
        window.deleteLater()


def test_application_window_restores_maximized_state_and_normal_geometry(request) -> None:
    saved_geometry = []
    source = ApplicationWindow(
        width=700,
        height=620,
        geometry=QByteArray(),
        save_geometry=saved_geometry.append,
        pending_files=[],
    )
    request.addfinalizer(lambda: dispose_widget(source))
    show_and_activate(source)
    expected_normal_size = source.normalGeometry().size()
    source.showMaximized()
    wait_until(source.isMaximized, description="source maximized state")
    source.close()

    assert len(saved_geometry) == 1

    restored = ApplicationWindow(
        width=900,
        height=700,
        geometry=saved_geometry[0],
        save_geometry=_ignore_geometry,
        pending_files=[],
    )
    request.addfinalizer(lambda: dispose_widget(restored))
    show_and_activate(restored)
    wait_until(restored.isMaximized, description="saved maximized state")

    restored.showNormal()
    wait_until(lambda: not restored.isMaximized(), description="restored normal state")
    wait_for_geometry(restored, size=expected_normal_size)


def test_quick_graphics_apis_map_to_compatible_native_surfaces() -> None:
    assert _GRAPHICS_API_SURFACE_TYPES == {
        QSGRendererInterface.GraphicsApi.Software: QSurface.SurfaceType.RasterSurface,
        QSGRendererInterface.GraphicsApi.OpenVG: QSurface.SurfaceType.OpenVGSurface,
        QSGRendererInterface.GraphicsApi.OpenGL: QSurface.SurfaceType.OpenGLSurface,
        QSGRendererInterface.GraphicsApi.Direct3D11: QSurface.SurfaceType.Direct3DSurface,
        QSGRendererInterface.GraphicsApi.Vulkan: QSurface.SurfaceType.VulkanSurface,
        QSGRendererInterface.GraphicsApi.Metal: QSurface.SurfaceType.MetalSurface,
        QSGRendererInterface.GraphicsApi.Null: QSurface.SurfaceType.RasterSurface,
        QSGRendererInterface.GraphicsApi.Direct3D12: QSurface.SurfaceType.Direct3DSurface,
    }


def test_application_window_queues_files_until_runtime_is_ready() -> None:
    pending = ["before.mp4"]
    window = ApplicationWindow(
        width=900,
        height=700,
        geometry=QByteArray(),
        save_geometry=_ignore_geometry,
        pending_files=pending,
    )
    window.open_media_files(["during.mp4", "before.mp4"])
    assert pending == ["before.mp4", "during.mp4"]

    assert window.begin_hydration() is True
    runtime = _Runtime(window.content_parent())
    window.register_runtime_candidate(runtime)
    window.install_runtime(runtime)
    runtime.first_frame_presented.emit()
    assert window.state is ApplicationWindowState.HYDRATING
    window.open_media_files(["between.mp4"])
    window.complete_startup_handoff()

    assert window.state is ApplicationWindowState.READY
    assert pending == []
    assert runtime.construction_committed is True
    assert runtime.construction_aborted is False
    assert runtime.opened_files == ["before.mp4", "during.mp4", "between.mp4"]
    assert runtime.events == [
        "handoff",
        ("open", ["before.mp4", "during.mp4", "between.mp4"]),
    ]


def test_closing_application_window_cancels_load_and_shuts_down_runtime() -> None:
    window = ApplicationWindow(
        width=900,
        height=700,
        geometry=QByteArray(),
        save_geometry=_ignore_geometry,
        pending_files=[],
    )
    load = _CancellableLoad()
    window.set_load_handle(load)
    assert window.begin_hydration() is True
    runtime = _Runtime(window.content_parent())
    window.register_runtime_candidate(runtime)
    window.install_runtime(runtime)

    window.closeEvent(QCloseEvent())

    assert window.state is ApplicationWindowState.CLOSING
    assert load.cancelled is True
    assert runtime.shutdown_called is True


def test_application_close_can_be_cancelled_before_shutdown() -> None:
    saved_geometry = []
    window = ApplicationWindow(
        width=900,
        height=700,
        geometry=QByteArray(),
        save_geometry=saved_geometry.append,
        pending_files=[],
    )
    assert window.begin_hydration() is True
    runtime = _Runtime(window.content_parent())
    runtime.confirm_close = lambda: False
    window.register_runtime_candidate(runtime)
    window.install_runtime(runtime)
    event = QCloseEvent()

    window.closeEvent(event)

    assert event.isAccepted() is False
    assert window.state is ApplicationWindowState.HYDRATING
    assert runtime.shutdown_called is False
    assert saved_geometry == []


def test_closing_during_runtime_construction_aborts_partial_resources() -> None:
    window = ApplicationWindow(
        width=900,
        height=700,
        geometry=QByteArray(),
        save_geometry=_ignore_geometry,
        pending_files=[],
    )
    assert window.begin_hydration() is True
    runtime = _Runtime(window.content_parent())
    window.register_runtime_candidate(runtime)

    window.closeEvent(QCloseEvent())

    assert window.state is ApplicationWindowState.CLOSING
    assert runtime.construction_aborted is True
    assert runtime.construction_committed is False
    assert runtime.shutdown_called is False
