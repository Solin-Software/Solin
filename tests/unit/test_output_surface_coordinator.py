from __future__ import annotations

import sys
import weakref
from dataclasses import replace
from types import ModuleType
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QObject, Qt, Signal
from PySide6.QtGui import QWindowStateChangeEvent
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QFrame, QWidget

from solin.core.projection.application import ProjectionSession
from solin.core.scenes.engine import MAXIMUM_OUTPUT_WINDOW_TARGETS, OutputWindowTarget, WindowOutputBus
from solin.core.scenes.model import BusId
from solin.widgets.projection.bar import ProjectionBar, _ThemedVideoPreview
from solin.widgets.projection.native_surface import NativeVideoSurface, native_routing_supported
from tests._qt import wait_for_cocoa_minimization, wait_until
from tests.fixtures.output_surfaces import SurfaceRuntime, start_routing


@pytest.mark.parametrize(
    ("platform", "supported"),
    [("windows", True), ("xcb", True), ("wayland", False), ("cocoa", True), ("offscreen", False)],
)
def test_scene_routing_accepts_direct_displays_and_cocoa_surface_delivery(monkeypatch, platform, supported):
    monkeypatch.setattr(
        "PySide6.QtGui.QGuiApplication.platformName", staticmethod(lambda: platform)
    )
    assert native_routing_supported() is supported


@pytest.fixture
def qt_operator_preview(monkeypatch, request):
    monkeypatch.setenv("SOLIN_MEDIA_PREVIEW_OUTPUT", "1")
    runtime = SurfaceRuntime()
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
    coordinator = start_routing(request, runtime, ProjectionSession(), player=bar)
    request.addfinalizer(window.close)
    return window, bar, runtime, coordinator


def test_preview_observes_restore_event_on_application_window(qt_operator_preview):
    window, bar, _, _ = qt_operator_preview
    visibility = QSignalSpy(bar.video_output_visibility_changed)

    QCoreApplication.sendEvent(window, QWindowStateChangeEvent(Qt.WindowState.WindowMinimized))

    assert visibility.count() == 1


def _routes_player_to(runtime, surface):
    if len(runtime.targets) != 1 or surface is None:
        return False
    target, = runtime.targets
    if target.target_id != "media-control-video" or target.bus_id is not WindowOutputBus.PREVIEW:
        return False
    if target.surface_endpoint:
        return target.surface_endpoint == surface.surface_endpoint
    return target.native_handle == surface.native_handle


def test_player_recovers_on_layout_resize_without_resizing_the_window(qt_operator_preview, monkeypatch):
    window, bar, runtime, _ = qt_operator_preview
    handle = 41
    monkeypatch.setattr(NativeVideoSurface, "native_handle", property(lambda _: handle))
    monkeypatch.setattr(NativeVideoSurface, "surface_endpoint", property(lambda _: ""))
    window.show()
    bar._expanded = True
    bar._sync_preview_surface()
    surface = bar.video_preview.native_surface
    assert _routes_player_to(runtime, surface)

    handle = 0
    QCoreApplication.sendEvent(surface, QEvent(QEvent.Type.DevicePixelRatioChange))
    wait_until(lambda: not runtime.targets, description="player fallback")
    assert surface.isHidden() and bar.video_preview.isVisible()
    updates = len(runtime.updates)
    QTest.qWait(180)
    assert len(runtime.updates) == updates

    window_size = window.size()
    handle = 42
    bar.video_preview.resize(320, 180)
    wait_until(
        lambda: _routes_player_to(runtime, surface), timeout_ms=1000, description="player after layout resize",
    )
    target, = runtime.targets
    assert surface.isVisible() and window.size() == window_size
    assert (target.width, target.height) == (surface.width(), surface.height())


def test_expanded_preview_follows_window_visibility_edges(qt_operator_preview):
    window, bar, runtime, _ = qt_operator_preview
    bar._expanded = True
    bar._sync_preview_surface()
    assert runtime.targets == ()
    assert bar.video_preview.native_surface is None

    window.show()
    wait_until(lambda: bool(runtime.targets), description="preview target after showing the window")
    wait_for_cocoa_minimization(window, minimized=False)
    surface = bar.video_preview.native_surface
    assert _routes_player_to(runtime, surface)

    # A local presenter failure may hide the child while leaving the request open.
    bar.set_native_video_output_active(False)
    assert bar.native_video_output_requested and bar.native_video_output_host_visible

    window.showMinimized()
    wait_until(lambda: not runtime.targets, description="preview target removal after minimizing")
    wait_for_cocoa_minimization(window, minimized=True)

    window.showNormal()
    wait_until(lambda: _routes_player_to(runtime, surface), description="preview target after restoring the window")
    wait_for_cocoa_minimization(window, minimized=False)

    window.hide()
    wait_until(lambda: not runtime.targets, description="preview target removal after hiding")

    window.show()
    wait_until(
        lambda: _routes_player_to(runtime, surface),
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
    assert _routes_player_to(runtime, surface)
    assert window.close()
    wait_until(lambda: not runtime.targets, description="preview target removal after closing")


@pytest.fixture
def exhausted_player(qt_operator_preview, monkeypatch):
    from solin.controllers.cocoa_surface_presenter import CocoaSurfacePresenterController

    window, bar, runtime, coordinator = qt_operator_preview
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
    monkeypatch.setattr(
        type(surface), "surface_endpoint", property(lambda _: controller.endpoint),
    )
    return bar, runtime, coordinator, surface, handle, controller, native.SurfacePresenter


def test_deliberate_reopening_renews_exhausted_cocoa_presenter_on_same_handle(exhausted_player):
    bar, runtime, _, surface, handle, controller, factory = exhausted_player
    exhausted = factory.call_count

    # A fallback hide/show occurs while the operator's preview request stays open.
    bar.set_native_video_output_active(False)
    bar.set_native_video_output_active(True)
    with pytest.raises(RuntimeError, match="recovery exhausted"):
        _ = controller.endpoint
    assert factory.call_count == exhausted

    factory.side_effect = None
    factory.return_value = Mock(endpoint="org.pylibobs.surfaces.reopened")
    bar._expanded = False
    bar._sync_preview_surface()
    bar._expanded = True
    bar._sync_preview_surface()

    assert surface.native_handle == handle
    target, = runtime.targets
    assert target.surface_endpoint == "org.pylibobs.surfaces.reopened"
    assert factory.call_count == exhausted + 1


def test_open_player_recovers_exhausted_cocoa_presenter_after_graph_rehydration(exhausted_player):
    bar, runtime, coordinator, surface, handle, _, factory = exhausted_player
    endpoint = "org.pylibobs.surfaces.rehydrated"
    factory.side_effect = None
    factory.return_value = Mock(endpoint=endpoint)
    exhausted_calls = factory.call_count

    coordinator.reconcile()
    assert runtime.targets == ()
    assert factory.call_count == exhausted_calls

    runtime.native_window_routing_ready = False
    runtime.engine_ready_changed.emit(False)
    runtime.engine_ready_changed.emit(True)
    assert runtime.targets == ()
    assert factory.call_count == exhausted_calls

    runtime.native_window_routing_ready = True
    coordinator.reconcile()
    target, = runtime.targets
    assert target.surface_endpoint == endpoint
    assert runtime.targets == (target,)
    assert surface.native_handle == handle
    assert bar.native_video_output_requested
    coordinator.reconcile()
    assert runtime.targets == (target,)
    assert factory.call_count == exhausted_calls + 1


def test_fullscreen_preview_replaces_expanded_target_and_withdraws_on_minimize(
    qt_operator_preview, request,
):
    window, bar, runtime, _ = qt_operator_preview
    window.show()
    bar._expanded = True
    bar._sync_preview_surface()
    expanded = bar.video_preview.native_surface
    assert _routes_player_to(runtime, expanded)

    overlay = bar._ensure_fullscreen_overlay()
    request.addfinalizer(overlay.close)
    overlay.showFullScreen()
    QCoreApplication.processEvents()
    assert _routes_player_to(runtime, overlay.native_video_surface)

    overlay.showMinimized()
    QCoreApplication.processEvents()
    assert runtime.targets == ()

    overlay.showFullScreen()
    QCoreApplication.processEvents()
    assert _routes_player_to(runtime, overlay.native_video_surface)

    assert overlay.close()
    QCoreApplication.processEvents()
    assert _routes_player_to(runtime, expanded)


class Surface(QObject):
    geometry_changed = Signal()
    surface_recovery_pending = False
    surface_endpoint = ""
    unavailable = False

    def __init__(self, handle):
        super().__init__()
        self.native_handle = handle
        self.recover_surface_connection = Mock(return_value=True)
        self.renew_surface_recovery = Mock()

    def matches_window_target(self, target: OutputWindowTarget) -> bool:
        if target.surface_endpoint:
            return self.surface_endpoint == target.surface_endpoint
        return self.native_handle == target.native_handle

    def window_target(self, target_id, bus_id):
        if self.unavailable:
            raise RuntimeError("presenter unavailable")
        return OutputWindowTarget(
            bus_id, target_id, "primary", 0 if self.surface_endpoint else self.native_handle,
            0, 0, 640, 360, 1.0, surface_endpoint=self.surface_endpoint,
        )


class Projection:
    native_output_active = False

    def __init__(self, handle):
        self.native_video_surface = Surface(handle)

    def set_native_output_active(self, active):
        self.native_output_active = active


class Player:
    native_video_output_requested = True
    native_video_output_host_visible = True
    active = False

    def __init__(self):
        self.native_video_output_surface = Surface(100)
        self.set_video_canvas_aspect = Mock()

    def observe_video_output(self, callback, *, visibility):
        self.changed = callback
        return Mock()

    def set_native_video_output_active(self, active):
        self.active = active


@pytest.mark.parametrize("kind", ["idle", "video", "browser", "timer", "image", "obs_stream"])
@pytest.mark.parametrize("flag,bus", [
    (None, WindowOutputBus.PREVIEW), ("1", WindowOutputBus.PREVIEW), ("0", BusId.MEDIA_WINDOWS),
])
def test_only_operator_preview_uses_the_configured_bus(request, monkeypatch, flag, bus, kind):
    if flag is None:
        monkeypatch.delenv("SOLIN_MEDIA_PREVIEW_OUTPUT", raising=False)
    else:
        monkeypatch.setenv("SOLIN_MEDIA_PREVIEW_OUTPUT", flag)
    runtime, session, player = SurfaceRuntime(), ProjectionSession(), Player()
    runtime.native_window_routing_ready = False
    session.set_state({"type": kind})
    session.projection_windows.append(Projection(1))
    session.floating_preview_window = Projection(2)
    start_routing(request, runtime, session, player=player)
    runtime.engine_ready_changed.emit(True)
    assert not runtime.targets and not player.active
    runtime.native_window_routing_ready = True
    runtime.operational_state_changed.emit()
    assert [(t.target_id, t.bus_id) for t in runtime.targets] == [
        ("media-window-0", BusId.MEDIA_WINDOWS),
        ("media-floating-preview", BusId.MEDIA_WINDOWS),
        ("media-control-video", bus),
    ]
    visible = runtime.targets
    player.native_video_output_host_visible = False
    player.changed()
    assert runtime.targets == (visible if bus is BusId.MEDIA_WINDOWS else visible[:2])


@pytest.mark.parametrize("flag", ["0", "1"])
def test_failed_player_withdraws_until_reopened(request, monkeypatch, flag):
    monkeypatch.setenv("SOLIN_MEDIA_PREVIEW_OUTPUT", flag)
    runtime, session, player = SurfaceRuntime(), ProjectionSession(), Player()
    session.projection_windows.append(Projection(1))
    notifications = Mock()
    start_routing(request, runtime, session, player=player, notifications=notifications)
    public, operator = runtime.targets
    runtime.window_target_failed.emit(replace(operator, native_handle=36))
    assert player.active
    notifications.error.assert_not_called()
    runtime.window_target_failed.emit(operator)
    assert not player.active and runtime.targets == (public,)
    notifications.error.assert_called_once()
    player.native_video_output_requested = False
    player.changed()
    player.native_video_output_requested = True
    player.changed()
    assert runtime.targets == (public, operator)


@pytest.mark.parametrize("failure", ["physical", "floating", "player"])
def test_presenter_allocation_failure_is_local_and_retryable(request, caplog, failure):
    session, runtime, player = ProjectionSession(), SurfaceRuntime(), Player()
    physical, healthy, floating = Projection(1), Projection(2), Projection(3)
    session.projection_windows.extend((physical, healthy))
    session.floating_preview_window = floating
    window = {"physical": physical, "floating": floating}.get(failure)
    surface = window.native_video_surface if window else player.native_video_output_surface
    surface.unavailable = True
    notifications, restore = Mock(), Mock()
    coordinator = start_routing(
        request, runtime, session, player=player, notifications=notifications, restore=restore,
    )
    assert len(runtime.targets) == 3 and healthy.native_output_active
    if window:
        assert not window.native_output_active
        restore.assert_called_once_with(window)
    else:
        assert not player.active
        restore.assert_not_called()
    assert "presenter unavailable" in caplog.text
    notifications.error.assert_called_once()
    surface.unavailable = False
    coordinator.reconcile()
    assert len(runtime.targets) == 4 and player.active


def test_persistent_failure_retries_on_geometry_changes_instead_of_timer_frames(request):
    session, runtime = ProjectionSession(), SurfaceRuntime()
    session.set_state({"type": "timer", "presentation": "circular", "remaining": 1})
    window = Projection(1)
    surface = window.native_video_surface
    session.projection_windows.append(window)
    restore = Mock()
    start_routing(request, runtime, session, restore=restore)
    surface.unavailable = True
    surface.geometry_changed.emit()
    assert not window.native_output_active
    restore.assert_called_once_with(window)
    attempts = len(runtime.updates)

    session.update_state(remaining=0)
    session.update_state(blink_on=True)
    session.update_state(blink_on=False)
    assert len(runtime.updates) == attempts
    restore.assert_called_once_with(window)

    surface.unavailable = False
    surface.geometry_changed.emit()
    assert window.native_output_active
    surface.unavailable = True
    surface.geometry_changed.emit()
    assert restore.call_count == 2


def test_replacement_ignores_previous_failures_and_detaches_geometry(request):
    runtime, session = SurfaceRuntime(), ProjectionSession()
    old, healthy = Projection(1), Projection(2)
    session.projection_windows.extend((old, healthy))
    restore = Mock()
    coordinator = start_routing(request, runtime, session, restore=restore)
    stale, retained = runtime.targets
    replacement = Projection(3)
    session.projection_windows[0] = replacement
    coordinator.reconcile()
    current, _ = runtime.targets
    updates = len(runtime.updates)
    old.native_video_surface.geometry_changed.emit()
    runtime.window_target_failed.emit(stale)
    assert len(runtime.updates) == updates and replacement.native_output_active
    runtime.window_target_failed.emit(current)
    coordinator.reconcile()
    restore.assert_called_once_with(replacement)
    assert runtime.targets == (retained,)
    runtime.engine_ready_changed.emit(True)
    assert runtime.targets == (current, retained)


def test_lost_endpoint_retries_only_its_presenter(request):
    runtime, session = SurfaceRuntime(), ProjectionSession()
    first, second = Projection(1), Projection(2)
    session.projection_windows.extend((first, second))
    second.native_video_surface.surface_endpoint = "org.pylibobs.surfaces.receiver"
    start_routing(request, runtime, session)
    registered = runtime.targets
    target = registered[1]
    runtime.window_target_failed.emit(target)
    assert runtime.targets == registered
    second.native_video_surface.recover_surface_connection.assert_called_once_with(target.surface_endpoint)
    first.native_video_surface.recover_surface_connection.assert_not_called()


def test_global_failure_restores_existing_windows_without_resetting_the_session(request):
    runtime, session = SurfaceRuntime(), ProjectionSession()
    window = Projection(1)
    session.projection_windows.append(window)
    session.set_state({"type": "image"})
    restore = Mock()
    start_routing(request, runtime, session, restore=restore)
    runtime.engine_error.emit("unrelated")
    assert window.native_output_active
    runtime.last_engine_error_code = "native_window_output_failed"
    runtime.engine_error.emit("failed")
    runtime.operational_state_changed.emit()
    assert not window.native_output_active and not runtime.targets
    restore.assert_called_once_with(window)
    assert session.state_type == "image"
    runtime.engine_ready_changed.emit(True)
    assert window.native_output_active


def test_countdown_keeps_native_route_until_failure_and_recovers_in_final_phase(request):
    runtime, session = SurfaceRuntime(), ProjectionSession()
    window = Projection(1)
    session.projection_windows.append(window)
    session.set_state({"type": "timer", "remaining": 1, "total": 60})
    fallback = []
    start_routing(
        request, runtime, session,
        restore=lambda view: fallback.append((view, dict(session.state))),
    )
    identity = session.presentation_session_id
    targets = runtime.targets
    session.update_state(remaining=0)
    session.update_state(blink_on=True)
    assert targets and runtime.targets == targets
    assert window.native_output_active and not fallback

    runtime.last_engine_error_code = "native_window_output_failed"
    runtime.engine_error.emit("failed")
    assert fallback == [(window, session.state)]
    assert not window.native_output_active
    session.update_state(blink_on=False)
    runtime.engine_ready_changed.emit(True)
    assert window.native_output_active
    assert len(fallback) == 1
    assert session.presentation_session_id == identity


def test_audio_only_projection_keeps_idle_route_until_graph_is_lost(request):
    runtime, session = SurfaceRuntime(), ProjectionSession()
    window = Projection(1)
    session.projection_windows.append(window)
    restore = Mock()
    start_routing(request, runtime, session, restore=restore)
    idle = runtime.targets
    session.set_state({"type": "video", "is_audio": True})
    assert window.native_output_active and runtime.targets == idle
    restore.assert_not_called()
    runtime.native_window_routing_ready = False
    runtime.operational_state_changed.emit()
    assert runtime.targets == ()
    restore.assert_called_once_with(window)


def test_unsupported_platform_keeps_qt_presentation(request):
    runtime, session, player = SurfaceRuntime(), ProjectionSession(), Player()
    session.projection_windows.append(Projection(1))
    start_routing(request, runtime, session, player=player, supported=False)
    assert not player.active and not session.projection_windows[0].native_output_active
    assert not runtime.targets


def test_physical_outputs_take_priority_then_floating_then_player(request):
    runtime, session, player = SurfaceRuntime(), ProjectionSession(), Player()
    limit = MAXIMUM_OUTPUT_WINDOW_TARGETS
    session.projection_windows.extend(Projection(i + 1) for i in range(limit+1))
    floating = Projection(90)
    session.floating_preview_window = floating
    coordinator = start_routing(request, runtime, session, player=player)
    assert len(runtime.targets) == limit
    assert not session.projection_windows[-1].native_output_active
    assert not floating.native_output_active and not player.active
    del session.projection_windows[-2:]
    coordinator.reconcile()
    assert len(runtime.targets) == limit and floating.native_output_active and not player.active
    session.projection_windows.pop()
    coordinator.reconcile()
    assert len(runtime.targets) == limit and player.active


def test_runtime_feedback_cannot_reenter_publication_and_close_detaches_observers(request):
    runtime, session = SurfaceRuntime(), ProjectionSession()
    window = Projection(1)
    session.projection_windows.append(window)
    calls = []

    def publish(targets):
        calls.append("enter")
        if targets and runtime.native_window_routing_ready:
            runtime.native_window_routing_ready = False
            runtime.operational_state_changed.emit()
        calls.append("leave")
        runtime.targets = targets

    runtime.set_window_targets = publish
    coordinator = start_routing(request, runtime, session)
    assert calls == ["enter", "leave", "enter", "leave"]
    assert not runtime.targets
    coordinator.close()
    calls.clear()
    runtime.engine_ready_changed.emit(True)
    session.reset_state()
    window.native_video_surface.geometry_changed.emit()
    assert not calls


def test_disposed_surface_is_withdrawn_and_its_queued_failure_is_harmless(request):
    runtime, session = SurfaceRuntime(), ProjectionSession()
    window = Projection(1)
    session.projection_windows.append(window)
    restore = Mock()
    coordinator = start_routing(request, runtime, session, restore=restore)
    previous, = runtime.targets
    old = window.native_video_surface
    old.deleteLater()
    QCoreApplication.sendPostedEvents(old, QEvent.Type.DeferredDelete)
    wait_until(lambda: not runtime.targets, description="withdrawal after Qt destroys the surface")
    assert not window.native_output_active
    restore.assert_called_once_with(window)
    window.native_video_surface = Surface(2)
    coordinator.reconcile()
    runtime.window_target_failed.emit(previous)
    assert runtime.targets[0].native_handle == 2
    removed = weakref.ref(old)
    del old
    assert removed() is None


def test_geometry_is_observed_once_and_removed_on_close(request):
    runtime, session = SurfaceRuntime(), ProjectionSession()
    window = Projection(1)
    session.projection_windows.append(window)
    coordinator = start_routing(request, runtime, session)
    for _ in range(5):
        coordinator.reconcile()
    before = len(runtime.updates)
    window.native_video_surface.geometry_changed.emit()
    assert len(runtime.updates) == before + 1
    coordinator.close()
    assert not runtime.targets
    before = len(runtime.updates)
    window.native_video_surface.geometry_changed.emit()
    coordinator.close()
    assert len(runtime.updates) == before


def test_close_prevents_queued_visibility_from_rebinding(qt_operator_preview):
    window, bar, runtime, coordinator = qt_operator_preview
    window.show()
    bar._expanded = True
    bar._sync_preview_surface()
    assert runtime.targets
    bar.video_output_visibility_changed.emit()
    coordinator.close()
    published = len(runtime.updates)
    QCoreApplication.processEvents()
    assert not runtime.targets and len(runtime.updates) == published


def test_disposed_expanded_surface_can_be_recreated_without_restarting_media(qt_operator_preview):
    window, bar, runtime, _ = qt_operator_preview
    window.show()
    bar._expanded = True
    bar._sync_preview_surface()
    old = bar.native_video_output_surface
    assert _routes_player_to(runtime, old)
    old.deleteLater()
    QCoreApplication.sendPostedEvents(old, QEvent.Type.DeferredDelete)
    QCoreApplication.processEvents()
    replacement = bar.native_video_output_surface
    assert replacement is not old and _routes_player_to(runtime, replacement)


def test_disposed_fullscreen_surface_recovers_and_returns_to_expanded_player(
    request, qt_operator_preview,
):
    window, bar, runtime, _ = qt_operator_preview
    window.show()
    bar._expanded = True
    bar._sync_preview_surface()
    expanded = bar.video_preview.native_surface
    overlay = bar._ensure_fullscreen_overlay()
    request.addfinalizer(overlay.close)
    overlay.showFullScreen()
    QCoreApplication.processEvents()
    old = overlay.native_video_surface
    assert _routes_player_to(runtime, old)
    old.deleteLater()
    QCoreApplication.sendPostedEvents(old, QEvent.Type.DeferredDelete)
    QCoreApplication.processEvents()
    replacement = overlay.native_video_surface
    assert replacement is not old and overlay.native_output_active
    assert _routes_player_to(runtime, replacement)
    assert replacement.input_overlay is not None
    assert overlay.close()
    QCoreApplication.processEvents()
    assert _routes_player_to(runtime, expanded)


def _destroy_during_build(monkeypatch, source, surface):
    build = source.window_target

    def destroy_during_build(*args):
        target = build(*args)
        monkeypatch.setattr(source, "window_target", build)
        surface.deleteLater()
        QCoreApplication.sendPostedEvents(surface, QEvent.Type.DeferredDelete)
        return target

    monkeypatch.setattr(source, "window_target", destroy_during_build)


@pytest.mark.parametrize("destroy_first", [True, False])
def test_destruction_during_target_build_does_not_interrupt_other_routes(
    request, monkeypatch, destroy_first,
):
    session, runtime = ProjectionSession(), SurfaceRuntime()
    gone, healthy = Projection(1), Projection(2)
    session.projection_windows.extend((gone, healthy))
    surface = gone.native_video_surface
    source = surface if destroy_first else healthy.native_video_surface
    healthy_build = Mock(wraps=healthy.native_video_surface.window_target)
    monkeypatch.setattr(healthy.native_video_surface, "window_target", healthy_build)
    _destroy_during_build(monkeypatch, source, surface)
    start_routing(request, runtime, session)
    assert [t.native_handle for t in runtime.targets] == [2]
    assert healthy.native_output_active and not gone.native_output_active
    healthy_build.assert_called_once()


@pytest.mark.parametrize("with_floating", [False, True])
def test_destruction_at_capacity_frees_the_slot_for_the_next_live_route(
    request, monkeypatch, with_floating,
):
    session, runtime, player = ProjectionSession(), SurfaceRuntime(), Player()
    limit = MAXIMUM_OUTPUT_WINDOW_TARGETS
    windows = [Projection(i + 1) for i in range(limit)]
    session.projection_windows.extend(windows)
    if with_floating:
        session.floating_preview_window = Projection(90)
    _destroy_during_build(
        monkeypatch, windows[-1].native_video_surface, windows[0].native_video_surface,
    )
    start_routing(request, runtime, session, player=player)

    expected = [*range(2, limit + 1), 90 if with_floating else player.native_video_output_surface.native_handle]
    assert [target.native_handle for target in runtime.targets] == expected
    assert player.active == (not with_floating)


def test_operational_chatter_does_not_rebuild_unchanged_targets(request):
    runtime, session = SurfaceRuntime(), ProjectionSession()
    session.projection_windows.append(Projection(1))
    runtime.native_window_routing_ready = False
    start_routing(request, runtime, session)
    runtime.native_window_routing_ready = True
    runtime.engine_ready_changed.emit(True)
    published = len(runtime.updates)
    assert runtime.targets
    runtime.operational_state_changed.emit()
    runtime.operational_state_changed.emit()
    assert len(runtime.updates) == published
    runtime.native_window_routing_ready = False
    runtime.operational_state_changed.emit()
    assert not runtime.targets


def test_nonvisual_state_withdraws_all_media_routes(request):
    session, runtime, player = ProjectionSession(), SurfaceRuntime(), Player()
    session.projection_windows.append(Projection(1))
    start_routing(request, runtime, session, player=player)
    assert len(runtime.targets) == 2
    session.set_state({"type": "unknown"})
    assert not runtime.targets and not player.active
