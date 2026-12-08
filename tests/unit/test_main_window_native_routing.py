import sys
from dataclasses import replace
from types import ModuleType, SimpleNamespace
from typing import NamedTuple, cast
from unittest.mock import Mock
from weakref import WeakSet

import pytest
from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtGui import QWindowStateChangeEvent
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QFrame, QWidget

import solin.main_window as main_window
from solin.core.scenes.engine import OutputWindowTarget, WindowOutputBus
from solin.core.scenes.model import BusId
from solin.core.scenes.output_health import OutputHealth, OutputHealthStatus
from solin.core.scenes.recording import ProgramRecordingState, ProgramRecordingStatus
from solin.main_window import (
    MainWindow,
    _native_scene_routing_supported,
    _use_native_media_presentation,
)
from solin.widgets.projection.bar import ProjectionBar, _ThemedVideoPreview
from tests._qt import wait_for_cocoa_minimization, wait_until


@pytest.mark.parametrize(
    ("platform", "supported"),
    [("windows", True), ("xcb", True), ("wayland", False), ("cocoa", True), ("offscreen", False)],
)
def test_scene_routing_accepts_direct_displays_and_cocoa_surface_delivery(monkeypatch, platform, supported):
    monkeypatch.setattr(
        "PySide6.QtGui.QGuiApplication.platformName", staticmethod(lambda: platform)
    )
    assert _native_scene_routing_supported() is supported


def test_every_media_surface_uses_native_presentation_for_visual_content() -> None:
    assert _use_native_media_presentation(
        native_window_routing_ready=True,
        raw_visual=True,
    )
    assert not _use_native_media_presentation(
        native_window_routing_ready=True,
        raw_visual=False,
    )
    assert not _use_native_media_presentation(
        native_window_routing_ready=False,
        raw_visual=True,
    )


class _ProjectionBar:
    def __init__(self, *, requested: bool, visible: bool) -> None:
        self.native_video_output_requested = requested
        self.native_video_output_host_visible = visible
        self.native_video_output_surface = object()
        self.active_states: list[bool] = []

    def set_native_video_output_active(self, active: bool) -> None:
        self.active_states.append(active)


class _SceneRuntime:
    native_window_routing_ready = True

    def __init__(self) -> None:
        self.targets = ()

    def set_window_targets(self, targets) -> None:
        self.targets = targets


class _WindowTarget(NamedTuple):
    surface: object
    target_id: str
    bus_id: BusId | WindowOutputBus

    surface_endpoint = ""


def _native_preview_host(*, requested: bool, visible: bool = True):
    projection_bar = _ProjectionBar(requested=requested, visible=visible)
    runtime = _SceneRuntime()
    host = SimpleNamespace(
        _native_window_output_suppressed=False,
        _native_scene_graph_ready=None,
        _failed_operator_video_surface=None,
        _failed_projection_surfaces=WeakSet(),
        _operator_video_output_bus=main_window._configured_operator_video_output_bus(),
        projection_session=SimpleNamespace(
            state={"type": "video", "is_audio": False},
            projection_windows=(),
            all_windows=lambda: (),
        ),
        proj_bar=projection_bar,
        scene_runtime=runtime,
        _native_window_target=_WindowTarget,
        _projection_targets=SimpleNamespace(
            restore_state_to_window=lambda _window: None,
        ),
    )
    return host, projection_bar, runtime


@pytest.mark.parametrize(
    ("flag", "bus"), [("1", WindowOutputBus.PREVIEW), ("0", BusId.MEDIA_WINDOWS)],
    ids=["preview", "media-windows"],
)
def test_exhausted_operator_binding_withdraws_only_failed_surface_and_reopens(monkeypatch, flag, bus):
    monkeypatch.setenv("SOLIN_MEDIA_PREVIEW_OUTPUT", flag)
    monkeypatch.setattr(main_window, "_native_scene_routing_supported", lambda: True)
    host, bar, runtime = _native_preview_host(requested=True)
    preview_surface = Mock(native_handle=37)
    bar.native_video_output_surface = preview_surface
    physical = SimpleNamespace(native_video_surface=Mock(), set_native_output_active=Mock())
    host.projection_session.projection_windows = (physical,)
    host.projection_session.all_windows = lambda: (physical,)
    host.notifications = Mock()
    host.tr = lambda text: text
    host._reconcile_native_scene_surfaces = lambda: MainWindow._reconcile_native_scene_surfaces(host)
    host._reconcile_native_scene_surfaces()

    operator_target = OutputWindowTarget(
        bus_id=bus, target_id="media-control-video", screen_id="primary",
        native_handle=37, x=0, y=0, width=640, height=360, device_pixel_ratio=1.0,
    )
    registered = (
        (physical.native_video_surface, "media-window-0", BusId.MEDIA_WINDOWS),
        (preview_surface, "media-control-video", bus),
    )
    assert runtime.targets == registered
    MainWindow._on_native_window_target_failed(host, replace(operator_target, native_handle=36))
    assert bar.active_states[-1]
    assert runtime.targets == registered
    host.notifications.error.assert_not_called()

    MainWindow._on_native_window_target_failed(host, operator_target)

    assert not bar.active_states[-1]
    assert runtime.targets == ((physical.native_video_surface, "media-window-0", BusId.MEDIA_WINDOWS),)
    host.notifications.error.assert_called_once()
    bar.native_video_output_requested = False
    host._reconcile_native_scene_surfaces()
    bar.native_video_output_requested = True
    host._reconcile_native_scene_surfaces()
    assert bar.active_states[-1]
    assert runtime.targets == registered


def test_physical_surface_disconnect_goes_to_only_its_window(monkeypatch):
    monkeypatch.setattr(main_window, "_native_scene_routing_supported", lambda: True)
    host, _, runtime = _native_preview_host(requested=False)
    surfaces = [Mock() for _ in range(2)]
    windows = tuple(SimpleNamespace(native_video_surface=surface, set_native_output_active=Mock())
                    for surface in surfaces)
    host.projection_session.projection_windows = windows
    host.projection_session.all_windows = lambda: windows
    host._native_window_target = lambda surface, target_id, bus_id: OutputWindowTarget(
        bus_id=bus_id, target_id=target_id, screen_id="primary", native_handle=0,
        x=0, y=0, width=640, height=360, device_pixel_ratio=1.0,
        surface_endpoint=f"org.pylibobs.surfaces.{surfaces.index(surface)}",
    )
    MainWindow._reconcile_native_scene_surfaces(host)

    MainWindow._on_native_window_target_failed(host, runtime.targets[1])

    surfaces[0].recover_surface_connection.assert_not_called()
    surfaces[1].recover_surface_connection.assert_called_once_with(runtime.targets[1].surface_endpoint)
    assert len(runtime.targets) == 2


def test_exhausted_native_projection_binding_restores_only_its_window(monkeypatch):
    monkeypatch.setattr(main_window, "_native_scene_routing_supported", lambda: True)
    host, _, runtime = _native_preview_host(requested=False)
    restored = []

    class Window:
        def __init__(self, handle):
            self.native_video_surface = Mock(native_handle=handle)
            self.native_output_active = False

        def set_native_output_active(self, active):
            self.native_output_active = active

    failed, healthy = Window(1), Window(2)
    host.projection_session.projection_windows = (failed, healthy)
    host.projection_session.all_windows = lambda: (failed, healthy)
    host._projection_targets.restore_state_to_window = restored.append
    host._reconcile_native_scene_surfaces = lambda: MainWindow._reconcile_native_scene_surfaces(host)
    host._native_window_target = lambda surface, target_id, bus_id: OutputWindowTarget(
        bus_id=bus_id, target_id=target_id, screen_id="primary", native_handle=surface.native_handle,
        x=0, y=0, width=640, height=360, device_pixel_ratio=1.0,
    )
    host._reconcile_native_scene_surfaces()
    failed_target, healthy_target = runtime.targets

    MainWindow._on_native_window_target_failed(host, failed_target)
    host._reconcile_native_scene_surfaces()

    assert not failed.native_output_active and healthy.native_output_active
    assert restored == [failed]
    assert runtime.targets == (healthy_target,)


@pytest.mark.parametrize(
    ("bus", "register_operator"),
    [(WindowOutputBus.PREVIEW, False), (BusId.MEDIA_WINDOWS, True)],
)
def test_hidden_operator_host_withdraws_only_the_preview_route(
    monkeypatch, bus, register_operator,
) -> None:
    monkeypatch.setattr(main_window, "_native_scene_routing_supported", lambda: True)
    host, projection_bar, runtime = _native_preview_host(requested=True, visible=False)
    host._operator_video_output_bus = bus
    physical = SimpleNamespace(native_video_surface=Mock(), set_native_output_active=Mock())
    host.projection_session.projection_windows = (physical,)
    host.projection_session.all_windows = lambda: (physical,)

    MainWindow._reconcile_native_scene_surfaces(cast(MainWindow, host))

    expected = [(physical.native_video_surface, "media-window-0", BusId.MEDIA_WINDOWS)]
    if register_operator:
        expected.append((projection_bar.native_video_output_surface, "media-control-video", bus))
    assert runtime.targets == tuple(expected)


@pytest.fixture
def qt_operator_preview(monkeypatch, request):
    monkeypatch.setattr(main_window, "_native_scene_routing_supported", lambda: True)
    host, _, runtime = _native_preview_host(requested=False)
    host._operator_video_output_bus = WindowOutputBus.PREVIEW
    window = QWidget()
    request.addfinalizer(window.deleteLater)
    runtime_widget = QWidget(window)
    bar = ProjectionBar.__new__(ProjectionBar)
    QFrame.__init__(bar, runtime_widget)
    bar._container = None
    bar._expanded = False
    bar._mode = "video"
    bar._is_audio = False
    bar._playback = Mock()
    bar.video_preview = _ThemedVideoPreview(runtime_widget)
    bar.video_preview.installEventFilter(bar)
    bar._sync_preview_surface()
    host.proj_bar = bar
    host._window_host = window
    host.installEventFilter = runtime_widget.installEventFilter
    host._reconcile_native_scene_surfaces = lambda: MainWindow._reconcile_native_scene_surfaces(
        cast(MainWindow, host)
    )
    MainWindow._connect_player_preview(cast(MainWindow, host))
    request.addfinalizer(window.close)
    return window, bar, runtime, host


def test_preview_observes_restore_event_on_application_window(qt_operator_preview):
    window, bar, _, _ = qt_operator_preview
    visibility = QSignalSpy(bar.video_output_visibility_changed)

    QCoreApplication.sendEvent(window, QWindowStateChangeEvent(Qt.WindowState.WindowMinimized))

    assert visibility.count() == 1


def test_expanded_preview_follows_window_visibility_edges(qt_operator_preview):
    window, bar, runtime, _ = qt_operator_preview
    bar._expanded = True
    bar._sync_preview_surface()
    assert runtime.targets == ()
    assert bar.video_preview.native_surface is None

    window.show()
    wait_until(lambda: bool(runtime.targets), description="preview target after showing the window")
    wait_for_cocoa_minimization(window, minimized=False)
    target = (bar.video_preview.native_surface, "media-control-video", WindowOutputBus.PREVIEW)
    assert target[0] is not None
    assert runtime.targets == (target,)

    # A local presenter failure may hide the child while leaving the request open.
    bar.set_native_video_output_active(False)
    assert bar.native_video_output_requested and bar.native_video_output_host_visible

    window.showMinimized()
    wait_until(lambda: not runtime.targets, description="preview target removal after minimizing")
    wait_for_cocoa_minimization(window, minimized=True)

    window.showNormal()
    wait_until(lambda: runtime.targets == (target,), description="preview target after restoring the window")
    wait_for_cocoa_minimization(window, minimized=False)

    window.hide()
    wait_until(lambda: not runtime.targets, description="preview target removal after hiding")

    window.show()
    wait_until(
        lambda: runtime.targets == (target,),
        description=lambda: (
            "preview target after showing a hidden window "
            f"(window visible={window.isVisible()}, minimized={window.isMinimized()}, "
            f"preview host visible={bar.native_video_output_host_visible})"
        ),
    )

    bar._expanded = False
    bar._sync_preview_surface()
    assert runtime.targets == ()

    bar._expanded = True
    bar._sync_preview_surface()
    assert runtime.targets == (target,)
    assert window.close()
    wait_until(lambda: not runtime.targets, description="preview target removal after closing")


@pytest.mark.parametrize("wait_for_cocoa", [False, True])
def test_restore_probe(qt_operator_preview, wait_for_cocoa):
    from ctypes import c_void_p

    import objc
    from PySide6.QtCore import QEvent, QObject

    window, bar, runtime, _ = qt_operator_preview
    window.resize(480, 320)
    window.show()
    bar._expanded = True
    bar._sync_preview_surface()
    wait_until(lambda: bool(runtime.targets), description="initial target")
    handle = window.windowHandle()
    ns_window = objc.objc_object(c_void_p=c_void_p(int(window.internalWinId()))).window()
    wait_until(ns_window.isVisible, description="native window visible")
    trace = []

    def sample(label):
        trace.append((label, window.isVisible(), window.isMinimized(), handle.visibility().name,
                      handle.isExposed(), bool(ns_window.isMiniaturized()),
                      bool(ns_window.isVisible()), bar.native_video_output_host_visible,
                      bool(runtime.targets)))

    class Trace(QObject):
        def eventFilter(self, obj, event):
            if event.type() in (QEvent.Type.Show, QEvent.Type.Hide, QEvent.Type.WindowStateChange, QEvent.Type.Expose):
                sample(f"{'widget' if obj is window else 'handle' if obj is handle else 'player'} {event.type().name}")
            return False

    watcher = Trace(window)
    for observed in (window, handle, bar.video_preview):
        observed.installEventFilter(watcher)
    handle.visibilityChanged.connect(lambda value: sample(f"visibilityChanged {value}"))
    handle.windowStateChanged.connect(lambda value: sample(f"windowStateChanged {value}"))
    bar.video_output_visibility_changed.connect(lambda: sample("preview signal"))
    failures = []
    for index in range(8):
        if wait_for_cocoa:
            wait_for_cocoa_minimization(window, minimized=False)
        trace.clear()
        bar.set_native_video_output_active(False)
        sample("before minimize")
        window.showMinimized()
        wait_until(lambda: not runtime.targets, description=lambda: f"target withdrawn: {trace}")
        sample("after withdrawal")
        if wait_for_cocoa:
            wait_for_cocoa_minimization(window, minimized=True)
        window.showNormal()
        sample("after showNormal")
        try:
            wait_until(lambda: bool(runtime.targets), description="target restored")
            if wait_for_cocoa:
                wait_for_cocoa_minimization(window, minimized=False)
        except AssertionError:
            sample("after timeout")
            failures.append((index, trace.copy()))
            if ns_window.isMiniaturized():
                ns_window.deminiaturize_(None)
                wait_until(lambda: bool(runtime.targets), description=lambda: repr(trace))
    assert not failures, "\n".join(repr(item) for item in failures)


def test_deliberate_reopening_renews_exhausted_cocoa_presenter_on_same_handle(
    qt_operator_preview, monkeypatch,
):
    from solin.controllers.cocoa_surface_presenter import CocoaSurfacePresenterController

    window, bar, _, _ = qt_operator_preview
    window.show()
    bar._expanded = True
    bar._sync_preview_surface()
    surface = bar.video_preview.native_surface
    assert surface is not None
    handle = surface.native_handle
    controller = CocoaSurfacePresenterController(surface)
    surface._cocoa_presenter = controller
    native = ModuleType("pylibobs.macos_surfaces")
    native.SurfacePresenter = Mock(side_effect=RuntimeError("Cocoa unavailable"))
    monkeypatch.setitem(sys.modules, native.__name__, native)
    with pytest.raises(RuntimeError, match="Cocoa unavailable"):
        _ = controller.endpoint
    for _ in controller._RETRY_DELAYS_MS:
        controller._retry()
    exhausted = native.SurfacePresenter.call_count

    # A fallback hide/show occurs while the operator's preview request stays open.
    bar.set_native_video_output_active(False)
    bar.set_native_video_output_active(True)
    with pytest.raises(RuntimeError, match="recovery exhausted"):
        _ = controller.endpoint
    assert native.SurfacePresenter.call_count == exhausted

    native.SurfacePresenter.side_effect = None
    native.SurfacePresenter.return_value = Mock(endpoint="org.pylibobs.surfaces.reopened")
    bar._expanded = False
    bar._sync_preview_surface()
    bar._expanded = True
    bar._sync_preview_surface()

    assert surface.native_handle == handle
    assert controller.endpoint == "org.pylibobs.surfaces.reopened"
    assert native.SurfacePresenter.call_count == exhausted + 1


def test_open_player_recovers_exhausted_cocoa_presenter_after_graph_rehydration(
    qt_operator_preview, monkeypatch,
):
    from solin.controllers.cocoa_surface_presenter import CocoaSurfacePresenterController

    window, bar, runtime, host = qt_operator_preview
    window.show()
    bar._expanded = True
    bar._sync_preview_surface()
    surface = bar.native_video_output_surface
    assert surface is not None
    handle = surface.native_handle
    presenter = CocoaSurfacePresenterController(surface)
    surface._cocoa_presenter = presenter
    native = ModuleType("pylibobs.macos_surfaces")
    native.SurfacePresenter = Mock(side_effect=RuntimeError("Cocoa unavailable"))
    monkeypatch.setitem(sys.modules, native.__name__, native)
    with pytest.raises(RuntimeError, match="Cocoa unavailable"):
        _ = presenter.endpoint
    for _ in presenter._RETRY_DELAYS_MS:
        presenter._retry()

    host.notifications = Mock()
    host.tr = lambda text: text

    def make_target(candidate, target_id, bus_id):
        assert candidate is surface
        return presenter.endpoint, target_id, bus_id

    host._native_window_target = make_target
    endpoint = "org.pylibobs.surfaces.rehydrated"
    native.SurfacePresenter.side_effect = None
    native.SurfacePresenter.return_value = Mock(endpoint=endpoint)
    exhausted_calls = native.SurfacePresenter.call_count

    host._reconcile_native_scene_surfaces()
    assert runtime.targets == ()
    assert native.SurfacePresenter.call_count == exhausted_calls

    runtime.native_window_routing_ready = False
    MainWindow._on_native_scene_engine_ready_changed(host, False)
    MainWindow._on_native_scene_engine_ready_changed(host, True)
    assert runtime.targets == ()
    assert native.SurfacePresenter.call_count == exhausted_calls

    runtime.native_window_routing_ready = True
    host._reconcile_native_scene_surfaces()
    target = (endpoint, "media-control-video", WindowOutputBus.PREVIEW)
    assert runtime.targets == (target,)
    assert surface.native_handle == handle
    assert bar.native_video_output_requested
    host._reconcile_native_scene_surfaces()
    assert runtime.targets == (target,)
    assert native.SurfacePresenter.call_count == exhausted_calls + 1


def test_fullscreen_preview_replaces_expanded_target_and_withdraws_on_minimize(
    qt_operator_preview, request,
):
    window, bar, runtime, _ = qt_operator_preview
    window.show()
    bar._expanded = True
    bar._sync_preview_surface()
    expanded_targets = runtime.targets
    assert len(expanded_targets) == 1

    overlay = bar._ensure_fullscreen_overlay()
    request.addfinalizer(overlay.close)
    overlay.showFullScreen()
    QCoreApplication.processEvents()
    fullscreen_target = (overlay.native_video_surface, "media-control-video", WindowOutputBus.PREVIEW)
    assert runtime.targets == (fullscreen_target,)
    wait_for_cocoa_minimization(overlay, minimized=False)

    overlay.showMinimized()
    wait_until(lambda: not runtime.targets, description="fullscreen preview target removal after minimizing")
    wait_for_cocoa_minimization(overlay, minimized=True)

    overlay.showFullScreen()
    wait_until(lambda: runtime.targets == (fullscreen_target,), description="fullscreen preview target after restoring")
    wait_for_cocoa_minimization(overlay, minimized=False)

    assert overlay.close()
    QCoreApplication.processEvents()
    assert runtime.targets == expanded_targets


@pytest.mark.parametrize("kind", ["video", "browser", "timer"])
@pytest.mark.parametrize(
    ("flag", "expected_bus"),
    [(None, WindowOutputBus.PREVIEW), ("1", WindowOutputBus.PREVIEW), ("0", BusId.MEDIA_WINDOWS)],
    ids=["default", "enabled", "disabled"],
)
def test_only_operator_preview_uses_the_configured_bus(monkeypatch, kind, flag, expected_bus) -> None:
    if flag is None:
        monkeypatch.delenv("SOLIN_MEDIA_PREVIEW_OUTPUT", raising=False)
    else:
        monkeypatch.setenv("SOLIN_MEDIA_PREVIEW_OUTPUT", flag)
    monkeypatch.setattr(main_window, "_native_scene_routing_supported", lambda: True)
    host, projection_bar, runtime = _native_preview_host(requested=True)
    host.projection_session.state["type"] = kind
    physical, floating = (
        SimpleNamespace(native_video_surface=Mock(), set_native_output_active=Mock())
        for _ in range(2)
    )
    host.projection_session.projection_windows = (physical,)
    host.projection_session.all_windows = lambda: (physical, floating)

    MainWindow._reconcile_native_scene_surfaces(cast(MainWindow, host))

    assert projection_bar.active_states == [True]
    assert runtime.targets == (
        (physical.native_video_surface, "media-window-0", BusId.MEDIA_WINDOWS),
        (floating.native_video_surface, "media-floating-preview", BusId.MEDIA_WINDOWS),
        (
            projection_bar.native_video_output_surface,
            "media-control-video",
            expected_bus,
        ),
    )


def test_operator_video_output_keeps_qt_fallback_without_native_routing(
    monkeypatch,
) -> None:
    monkeypatch.setattr(main_window, "_native_scene_routing_supported", lambda: False)
    host, projection_bar, runtime = _native_preview_host(requested=True)

    MainWindow._reconcile_native_scene_surfaces(cast(MainWindow, host))

    assert projection_bar.active_states == [False]
    assert runtime.targets == ()


@pytest.mark.parametrize("failed_host", ["physical", "auxiliary", "operator"])
def test_unavailable_native_presenter_isolated_to_its_host(monkeypatch, caplog, failed_host):
    monkeypatch.setattr(main_window, "_native_scene_routing_supported", lambda: True)
    host, projection_bar, runtime = _native_preview_host(requested=True)

    class Window:
        def __init__(self):
            self.native_output_active = False
            self.native_video_surface = Mock()

        def set_native_output_active(self, active):
            self.native_output_active = active

    physical, healthy, auxiliary = Window(), Window(), Window()
    windows = {"physical": physical, "auxiliary": auxiliary}
    failed_surface = (projection_bar.native_video_output_surface if failed_host == "operator"
                      else windows[failed_host].native_video_surface)
    restored = []
    host.notifications = Mock()
    host.tr = lambda value: value
    host.projection_session.projection_windows = (physical, healthy)
    host.projection_session.all_windows = lambda: (physical, healthy, auxiliary)
    host._projection_targets.restore_state_to_window = restored.append

    def target(surface, target_id, bus_id):
        if surface is failed_surface:
            raise RuntimeError("Cocoa graphics allocation failed")
        return _WindowTarget(surface, target_id, bus_id)

    host._native_window_target = target

    MainWindow._reconcile_native_scene_surfaces(cast(MainWindow, host))

    assert len(runtime.targets) == 3
    assert all(target[0] is not failed_surface for target in runtime.targets)
    assert any(target[0] is healthy.native_video_surface for target in runtime.targets)
    if failed_host == "operator":
        assert projection_bar.active_states[-1] is False
        assert restored == []
    else:
        assert not windows[failed_host].native_output_active
        assert restored == [windows[failed_host]]
    host.notifications.error.assert_called_once()
    assert "Cocoa graphics allocation failed" in caplog.text

    # A later topology update can restore the host without suppressing native
    # routing for the rest of the session.
    failed_surface = None
    MainWindow._reconcile_native_scene_surfaces(cast(MainWindow, host))
    assert len(runtime.targets) == 4
    assert physical.native_output_active and auxiliary.native_output_active
    assert projection_bar.active_states[-1] is True
    host.notifications.error.assert_called_once()


def test_losing_native_routing_restores_the_existing_window_in_place(monkeypatch) -> None:
    monkeypatch.setattr(main_window, "_native_scene_routing_supported", lambda: True)
    host, _projection_bar, runtime = _native_preview_host(requested=False)
    runtime.native_window_routing_ready = False
    restored: list[object] = []

    class Window:
        native_output_active = True
        native_video_surface = Mock()

        def set_native_output_active(self, active: bool) -> None:
            self.native_output_active = active

    window = Window()
    host.projection_session = SimpleNamespace(
        state={"type": "image"},
        projection_windows=(window,),
        all_windows=lambda: (window,),
    )
    host._projection_targets = SimpleNamespace(
        restore_state_to_window=restored.append,
    )

    MainWindow._reconcile_native_scene_surfaces(cast(MainWindow, host))

    assert not window.native_output_active
    assert runtime.targets == ()
    assert restored == [window]


def test_audio_only_projection_keeps_the_native_idle_route_stable(monkeypatch) -> None:
    monkeypatch.setattr(main_window, "_native_scene_routing_supported", lambda: True)
    host, _projection_bar, runtime = _native_preview_host(requested=False)
    restored: list[object] = []

    class Window:
        native_output_active = True
        native_video_surface = Mock()

        def set_native_output_active(self, active: bool) -> None:
            self.native_output_active = active

    window = Window()
    host.projection_session = SimpleNamespace(
        state={"type": "video", "is_audio": True},
        projection_windows=(window,),
        all_windows=lambda: (window,),
    )
    host._projection_targets = SimpleNamespace(
        restore_state_to_window=restored.append,
    )

    MainWindow._reconcile_native_scene_surfaces(cast(MainWindow, host))

    assert window.native_output_active
    assert runtime.targets == (
        (window.native_video_surface, "media-window-0", BusId.MEDIA_WINDOWS),
    )
    assert restored == []


def test_audio_only_demand_does_not_republish_a_stale_video_frame() -> None:
    class Frame:
        def isValid(self) -> bool:
            return True

    enabled: list[bool] = []
    submitted: list[object] = []
    frame = Frame()
    host = SimpleNamespace(
        _content_frame_ingress=SimpleNamespace(set_enabled=enabled.append),
        _program_content=SimpleNamespace(
            refresh=lambda: None,
            submit_frame=submitted.append,
        ),
        projection_session=SimpleNamespace(
            state={"type": "video", "is_audio": True},
            state_type="video",
        ),
        media_ctrl=SimpleNamespace(
            video_sink=SimpleNamespace(videoFrame=lambda: frame),
        ),
    )

    MainWindow._on_content_ingress_demand_changed(cast(MainWindow, host), True)

    assert enabled == [True]
    assert submitted == []


def test_active_program_recording_blocks_normal_window_close() -> None:
    warnings: list[tuple[str, str]] = []
    host = SimpleNamespace(
        _program_recording=SimpleNamespace(busy=True),
        notifications=SimpleNamespace(
            warning=lambda message, *, dedupe_key: warnings.append(
                (message, dedupe_key)
            )
        ),
        tr=lambda text: text,
    )

    assert MainWindow.confirm_close(cast(MainWindow, host)) is False
    assert warnings == [
        (
            "Stop recording before closing Solin.",
            "program-recording-blocks-close",
        )
    ]


def test_idle_program_recording_does_not_block_normal_window_close() -> None:
    host = SimpleNamespace(
        _program_recording=SimpleNamespace(busy=False),
        talk_theme_widget=SimpleNamespace(confirm_close=lambda: True),
    )

    assert MainWindow.confirm_close(cast(MainWindow, host)) is True


def test_recording_failure_only_claims_a_partial_file_when_one_exists(
    tmp_path,
) -> None:
    errors: list[str] = []
    host = SimpleNamespace(
        _last_program_recording_status=ProgramRecordingStatus.IDLE,
        notifications=SimpleNamespace(
            error=lambda message, **_kwargs: errors.append(message)
        ),
        tr=lambda text: text,
    )
    output_path = tmp_path / "Solin recording.mp4"

    MainWindow._on_program_recording_state_changed(
        cast(MainWindow, host),
        ProgramRecordingState(
            status=ProgramRecordingStatus.FAILED,
            output_path=output_path,
            error_code="recording_failed",
        ),
    )
    output_path.with_suffix(".mp4.part").write_bytes(b"partial")
    host._last_program_recording_status = ProgramRecordingStatus.IDLE
    MainWindow._on_program_recording_state_changed(
        cast(MainWindow, host),
        ProgramRecordingState(
            status=ProgramRecordingStatus.FAILED,
            output_path=output_path,
            error_code="recording_failed",
        ),
    )

    assert errors == [
        "Recording failed.",
        (
            "Recording failed. The file was preserved at "
            f"{output_path.with_suffix('.mp4.part')}"
        ),
    ]



@pytest.mark.parametrize("error_code", ["idle_media_invalid", "idle_media_unavailable", "engine_not_ready"])
def test_idle_media_failure_notifies_without_loading_scenes(monkeypatch, error_code):
    summaries, notifications = [], []

    def translated_summary(code):
        summaries.append(code)
        return "Translated scene error"

    monkeypatch.setattr(main_window, "scene_engine_error_summary", translated_summary)
    host = SimpleNamespace(
        notifications=SimpleNamespace(
            error=lambda message, *, title, dedupe_key: notifications.append(
                (message, title, dedupe_key)
            ),
        ),
        tr=lambda source: "Translated Scenes" if source == "Scenes" else source,
    )

    MainWindow._on_idle_media_failed(cast(MainWindow, host), error_code)

    assert summaries == [error_code]
    assert notifications == [
        ("Translated scene error", "Translated Scenes", "idle-screen-media-failed")
    ]
    assert not hasattr(host, "scenes_widget")


def test_virtual_camera_notifies_only_once_per_terminal_failure() -> None:
    runtime = SimpleNamespace(
        program_output_enabled=True,
        output_health=lambda _bus: health,
    )
    notifications = Mock()
    host = SimpleNamespace(
        scene_runtime=runtime,
        notifications=notifications,
        _virtual_camera_failure_notified=False,
    )

    for status in OutputHealthStatus:
        health = OutputHealth(
            status, "virtual_camera_unavailable" if status in {
                OutputHealthStatus.RECOVERING, OutputHealthStatus.FAILED,
            } else "",
        )
        MainWindow._on_scene_output_health_changed(cast(MainWindow, host), BusId.VIRTUAL_CAMERA)
        MainWindow._on_scene_output_health_changed(cast(MainWindow, host), BusId.VIRTUAL_CAMERA)

    assert notifications.error.call_count == 1
    # Scene rehydration and intermediate retry states do not represent a new
    # incident while the output has neither recovered nor been stopped.
    for status in (
        OutputHealthStatus.STARTING, OutputHealthStatus.RECOVERING, OutputHealthStatus.FAILED,
    ):
        health = OutputHealth(
            status, "output_no_frames" if status in {
                OutputHealthStatus.RECOVERING, OutputHealthStatus.FAILED,
            } else "", generation=2,
        )
        MainWindow._on_scene_output_health_changed(cast(MainWindow, host), BusId.VIRTUAL_CAMERA)
    assert notifications.error.call_count == 1
    notifications.warning.assert_not_called()
    notifications.success.assert_not_called()
    notifications.information.assert_not_called()

    # A new generation in the same failure does not spam the user. A later
    # failure after recovery is a new incident and must be reported.
    health = OutputHealth(OutputHealthStatus.FAILED, "output_no_frames", generation=2)
    MainWindow._on_scene_output_health_changed(cast(MainWindow, host), BusId.VIRTUAL_CAMERA)
    assert notifications.error.call_count == 1
    health = OutputHealth(OutputHealthStatus.READY, generation=2)
    MainWindow._on_scene_output_health_changed(cast(MainWindow, host), BusId.VIRTUAL_CAMERA)
    health = OutputHealth(OutputHealthStatus.FAILED, "output_no_frames", generation=2)
    MainWindow._on_scene_output_health_changed(cast(MainWindow, host), BusId.VIRTUAL_CAMERA)
    assert notifications.error.call_count == 2
    runtime.program_output_enabled = False
    MainWindow._on_scene_output_health_changed(cast(MainWindow, host), BusId.VIRTUAL_CAMERA)
    assert notifications.error.call_count == 2
    runtime.program_output_enabled = True
    MainWindow._on_scene_output_health_changed(cast(MainWindow, host), BusId.VIRTUAL_CAMERA)
    assert notifications.error.call_count == 3
    assert not hasattr(host, "scenes_widget")


@pytest.mark.parametrize("bus_id", [BusId.MEDIA_WINDOWS, BusId.EDITOR, BusId.VIRTUAL_CAMERA])
@pytest.mark.parametrize("requested", [False, True])
def test_output_failure_notification_respects_output_and_activation(bus_id, requested) -> None:
    notifications = Mock()
    host = SimpleNamespace(
        scene_runtime=SimpleNamespace(
            program_output_enabled=requested,
            output_health=lambda _bus: OutputHealth(
                OutputHealthStatus.FAILED, "output_no_frames",
            ),
        ),
        notifications=notifications,
        _virtual_camera_failure_notified=False,
    )
    MainWindow._on_scene_output_health_changed(cast(MainWindow, host), bus_id)
    assert notifications.error.call_count == int(requested and bus_id is BusId.VIRTUAL_CAMERA)
