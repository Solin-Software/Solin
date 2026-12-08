"""Projection graph routing and surface lifecycle, without a native renderer."""
from __future__ import annotations

import subprocess
import sys
import threading
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest

from solin.core.scenes.libobs_surface_output import LibobsSurfaceOutput
from solin.core.scenes.libobs_window_output import LibobsWindowOutput, WindowTargetError
from tests._paths import checkout_python_env


def _target(endpoint="one", **fields):
    return {"surface_endpoint": "org.pylibobs.surfaces." + endpoint,
            "target_id": endpoint, "bus_id": "media_windows", **fields}


def _display_target(handle, target_id, *, bus_id="media_windows", width=640):
    return {"native_handle": handle, "target_id": target_id, "bus_id": bus_id,
            "width": width, "height": 360}


@pytest.fixture
def backend(monkeypatch):
    producers = []
    callbacks = {}

    def create(endpoint, width, height):
        producer = Mock()
        producer.endpoint = endpoint
        producer.render.return_value = True
        producers.append(producer)
        return producer

    def add(callback):
        token = object()
        callbacks[token] = callback
        return token

    def remove(token):
        callbacks.pop(token)

    native = ModuleType("pylibobs.macos_surfaces")
    native.SurfaceProducer = Mock(side_effect=create)
    monkeypatch.setitem(sys.modules, native.__name__, native)
    runtime = SimpleNamespace(video=SimpleNamespace(width=1280, height=720, fps=30),
                              ob=SimpleNamespace(add_main_render_callback=Mock(side_effect=add),
                                                 remove_main_render_callback=Mock(side_effect=remove)))
    return SimpleNamespace(runtime=runtime, producers=producers, callbacks=callbacks, factory=native.SurfaceProducer)


def _manager(backend, resolver=None):
    return LibobsSurfaceOutput(backend.runtime, threading.RLock(), resolver or Mock(return_value=object()))


def test_native_disconnect_harness_keeps_receivers_after_first_frame(backend, monkeypatch):
    from solin.core.media import obs_runtime
    from tests.integration.native.test_macos_surface_disconnect import _produce

    runtime = backend.runtime
    runtime.ensure_started = Mock()
    runtime.shutdown = Mock()
    monkeypatch.setattr(obs_runtime, "ObsRuntime", lambda: runtime)
    connection = Mock()

    def request_after_frame(_timeout):
        for callback in tuple(backend.callbacks.values()):
            callback()
        return True

    connection.poll.side_effect = request_after_frame
    connection.recv.side_effect = ["status", "stop"]

    _produce(["org.pylibobs.surfaces.test"], connection)

    connection.send.assert_any_call({"active": 1, "callback": True})
    backend.producers[0].render.assert_called()


def test_surface_transport_import_does_not_load_window_coordinator():
    result = subprocess.run(
        [sys.executable, "-c", "import sys; import solin.core.scenes.libobs_surface_output; "
         "assert 'solin.core.scenes.libobs_window_output' not in sys.modules"],
        env=checkout_python_env(), capture_output=True, text=True, timeout=15, check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("target", [_display_target(1, ""), _target(target_id="")])
def test_failed_target_without_identity_does_not_report_a_handle_or_endpoint_as_id(backend, target):
    backend.factory.side_effect = ConnectionError("receiver unavailable")
    manager = LibobsWindowOutput(backend.runtime, Mock(side_effect=OSError("bad native window")))

    with pytest.raises(WindowTargetError) as failure:
        manager.set_targets([target])

    assert failure.value.target_ids == ()
    assert failure.value.unbound_target_ids == ()
    assert not manager.render_targets
    manager.shutdown()


@pytest.mark.parametrize("native_failure,surface_failure", [
    ("create", False), ("callback", False), (None, True), ("create", True),
])
def test_initial_bind_reports_only_failed_targets_after_reconciling_both_transports(
    backend, native_failure, surface_failure,
):
    native_preview, native_projection = Mock(), Mock()

    def create_display(handle, *_geometry):
        if handle == 1 and native_failure == "create":
            raise OSError("bad native window")
        return native_preview if handle == 1 else native_projection

    if native_failure == "callback":
        native_preview.add_draw_callback.side_effect = OSError("cannot register draw callback")

    create_surface = backend.factory.side_effect

    def connect(endpoint, width, height):
        if endpoint.endswith(".receiver-preview") and surface_failure:
            raise ConnectionError("receiver unavailable")
        return create_surface(endpoint, width, height)

    backend.factory.side_effect = connect
    manager = LibobsWindowOutput(backend.runtime, create_display)
    targets = [
        _display_target(1, "native-preview", bus_id="preview"),
        _target("receiver-preview", target_id="surface-preview", bus_id="preview"),
        _display_target(2, "native-projection"),
        _target("surface-projection"),
    ]

    try:
        with pytest.raises(WindowTargetError) as failure:
            manager.set_targets(targets)

        assert manager.handles == ((2,) if native_failure else (1, 2))
        native_projection.add_draw_callback.assert_called_once()
        native_projection.release.assert_not_called()
        next(iter(backend.callbacks.values()))()
        backend.producers[-1].render.assert_called_once()
        assert manager.render_targets.count(("preview", "")) == (
            (native_failure is None) + (not surface_failure)
        )
        assert isinstance(failure.value.target_ids, tuple)
        assert sorted(failure.value.target_ids) == [
            target_id for target_id, failed in (
                ("native-preview", native_failure), ("surface-preview", surface_failure),
            ) if failed
        ]
        assert failure.value.unbound_target_ids == failure.value.target_ids
        if native_failure == "callback":
            native_preview.release.assert_called_once()
    finally:
        manager.shutdown()


def test_surface_callback_bind_failure_releases_candidate_without_blocking_native(backend):
    manager = LibobsWindowOutput(backend.runtime, Mock())
    add_callback = backend.runtime.ob.add_main_render_callback
    register = add_callback.side_effect
    add_callback.side_effect = OSError("render callback unavailable")
    targets = [_target("preview", bus_id="preview"), _display_target(1, "projection")]
    try:
        with pytest.raises(WindowTargetError) as failure:
            manager.set_targets(targets)
        assert manager.handles == (1,)
        assert manager.render_targets == (("projection", ""),)
        backend.producers[0].close.assert_called_once()
        assert not backend.callbacks
        assert failure.value.target_ids == ("preview",)
        assert failure.value.unbound_target_ids == ("preview",)

        add_callback.side_effect = register
        manager.set_targets(targets)
        assert ("preview", "") in manager.render_targets
        assert len(backend.callbacks) == 1
    finally:
        manager.shutdown()


def test_failed_native_resize_retains_display_and_retries(backend):
    preview, projection = Mock(), Mock()
    factory = Mock(side_effect=lambda handle, *_size: preview if handle == 1 else projection)
    manager = LibobsWindowOutput(backend.runtime, factory)
    targets = [_display_target(1, "preview", bus_id="preview"), _display_target(2, "projection")]
    try:
        manager.set_targets(targets)
        resized = [{**target, "width": 800} for target in targets]
        preview.resize.side_effect = OSError("resize failed")
        with pytest.raises(WindowTargetError) as failure:
            manager.set_targets(resized)
        assert failure.value.target_ids == ("preview",)
        assert failure.value.unbound_target_ids == ()
        assert manager.handles == (1, 2)
        assert ("preview", "") in manager.render_targets
        preview.release.assert_not_called()
        projection.resize.assert_called_once_with(800, 360)

        preview.resize.side_effect = None
        manager.set_targets(resized)
        assert preview.resize.call_count == 2
        projection.resize.assert_called_once_with(800, 360)
        assert factory.call_count == 2
    finally:
        manager.shutdown()


def test_failed_surface_resize_retains_producer_and_retries(backend):
    manager = LibobsWindowOutput(backend.runtime, Mock())
    targets = [_target("preview", bus_id="preview"), _target("projection")]
    try:
        manager.set_targets(targets)
        preview, projection = backend.producers
        create_surface = backend.factory.side_effect

        def connect(endpoint, width, height):
            if endpoint.endswith(".preview"):
                raise RuntimeError("failed to allocate resized surface")
            return create_surface(endpoint, width, height)

        backend.factory.side_effect = connect
        backend.runtime.video.width, backend.runtime.video.height = 1920, 1080
        with pytest.raises(WindowTargetError) as failure:
            manager.set_targets(targets)
        preview.close.assert_not_called()
        assert ("preview", "") in manager.render_targets
        projection.close.assert_called_once()
        next(iter(backend.callbacks.values()))()
        preview.render.assert_called_once_with(None, canvas_width=1280, canvas_height=720)
        resized_projection = backend.producers[-1]
        resized_projection.render.assert_called_once()
        assert failure.value.target_ids == ("preview",)
        assert failure.value.unbound_target_ids == ()

        backend.factory.side_effect = create_surface
        manager.set_targets(targets)
        preview.close.assert_called_once()
        resized_projection.close.assert_not_called()
        assert len(backend.producers) == 4
    finally:
        manager.shutdown()


def test_projection_editor_and_player_preview_use_their_own_graph_sources(backend):
    projection, editor, preview = object(), object(), object()
    native_factory = Mock(side_effect=AssertionError("surface targets must not create native displays"))
    manager = LibobsWindowOutput(backend.runtime, native_factory)
    projection_resolver = Mock(return_value=projection)
    scene_resolver = Mock(return_value=editor)
    manager.set_projection_resolver(projection_resolver)
    manager.set_scene_resolver(scene_resolver)
    manager.set_targets([
        _target(), _target("editor", scene_id="editing-scene"), _target("preview", bus_id="preview"),
    ])
    manager.set_media_preview_resolver(lambda _width, _height: preview)
    next(iter(backend.callbacks.values()))()
    backend.producers[0].render.assert_called_once_with(projection, canvas_width=1280, canvas_height=720)
    backend.producers[1].render.assert_called_once_with(editor, canvas_width=1280, canvas_height=720)
    backend.producers[2].render.assert_called_once_with(preview, canvas_width=1280, canvas_height=720)
    scene_resolver.assert_called_once_with("editing-scene")
    assert manager.render_targets == (("projection", ""), ("scene", "editing-scene"), ("preview", ""))
    native_factory.assert_not_called()
    manager.shutdown()


def test_player_preview_surface_resizes_to_portrait_without_rebinding_projection(backend):
    manager = LibobsWindowOutput(backend.runtime, Mock())
    preview = _target("preview", bus_id="preview", width=640, height=360)
    projection = _target("projection", width=360, height=640)
    resolve_preview = Mock(return_value=object())
    manager.set_media_preview_resolver(resolve_preview)
    try:
        manager.set_targets([preview, projection])
        landscape, unchanged = backend.producers
        manager.set_targets([{**preview, "width": 301, "height": 169}, projection])
        assert len(backend.producers) == 2
        binding, = manager.preview_bindings
        assert binding.binding_id == 0
        assert (binding.width, binding.height) == (301, 169)

        portrait = {**preview, "width": 360, "height": 640, "device_pixel_ratio": 2}
        create = backend.factory.side_effect

        def connect_replacement(endpoint, width, height):
            # Model the shared Mach endpoint: the candidate can connect with
            # the old producer alive, and the old path survives bind failure.
            landscape.close.assert_not_called()
            return create(endpoint, width, height)

        backend.factory.side_effect = connect_replacement
        manager.set_targets([portrait, projection])
        backend.factory.assert_called_with(portrait["surface_endpoint"], 720, 1280)
        landscape.close.assert_called_once()
        unchanged.close.assert_not_called()

        # A uniform backing-scale change preserves the aspect and surface pool.
        manager.set_targets([{**portrait, "device_pixel_ratio": 1}, projection])
        assert len(backend.producers) == 3
        next(iter(backend.callbacks.values()))()
        resolve_preview.assert_called_once_with(720, 1280)
        backend.producers[-1].render.assert_called_once_with(
            resolve_preview.return_value, canvas_width=720, canvas_height=1280,
        )
        unchanged.render.assert_called_once_with(None, canvas_width=1280, canvas_height=720)
    finally:
        manager.shutdown()


def test_missing_projection_emits_black_frame_without_falling_back_to_program(backend):
    manager = LibobsWindowOutput(backend.runtime, Mock())
    manager.set_targets([_target()])
    next(iter(backend.callbacks.values()))()
    backend.producers[0].render.assert_called_once_with(None, canvas_width=1280, canvas_height=720)
    manager.shutdown()


def test_explicit_program_surface_route_is_rejected(backend):
    manager = _manager(backend)
    with pytest.raises(WindowTargetError) as failure:
        manager.set_targets([_target("program", bus_id="virtual_camera")])
    assert failure.value.target_ids == failure.value.unbound_target_ids == ("program",)
    backend.factory.assert_not_called()
    assert not backend.callbacks


@pytest.mark.parametrize("transport,bus_id,scene_id", [
    ("native", "preview", "old-scene"),
    ("native", "unknown", ""),
    ("surface", "preview", "old-scene"),
    ("surface", "unknown", ""),
    ("surface", "virtual_camera", ""),
])
def test_invalid_route_releases_stale_binding_and_reconciles_valid_neighbors(
    backend, transport, bus_id, scene_id,
):
    native = Mock()
    factory = Mock(side_effect=lambda handle, *_size: native if handle == 1 else Mock())
    manager = LibobsWindowOutput(backend.runtime, factory)
    target = (
        _display_target(1, "invalid", bus_id="preview")
        if transport == "native" else _target("invalid", bus_id="preview")
    )
    try:
        manager.set_targets([target])
        retired = native.release if transport == "native" else backend.producers[0].close
        with pytest.raises(WindowTargetError) as failure:
            manager.set_targets([
                {**target, "bus_id": bus_id, "scene_id": scene_id},
                _display_target(2, "native-neighbor", bus_id="virtual_camera"),
                _target("surface-neighbor"),
            ])
        assert failure.value.target_ids == failure.value.unbound_target_ids == ("invalid",)
        retired.assert_called_once()
        assert manager.handles == (2,)
        assert manager.render_targets == (("program", ""), ("projection", ""))
        next(iter(backend.callbacks.values()))()
        backend.producers[-1].render.assert_called_once()
    finally:
        manager.shutdown()


@pytest.mark.parametrize("transport", ["native", "surface"])
def test_preview_binding_reports_last_applied_viewport_until_withdrawal(backend, transport):
    display = Mock()
    manager = LibobsWindowOutput(backend.runtime, Mock(return_value=display))
    target = (
        _display_target(1, "preview", bus_id="preview")
        if transport == "native" else _target("preview", bus_id="preview")
    )
    initial = {**target, "surface_binding_id": 7, "width": 640, "height": 360, "device_pixel_ratio": 1.5}
    resized = {**initial, "width": 360, "height": 640, "device_pixel_ratio": 2}

    def viewport():
        binding, = manager.preview_bindings
        return binding.binding_id, binding.width, binding.height, binding.device_pixel_ratio

    try:
        manager.set_targets([initial])
        assert viewport() == (7, 640, 360, 1.5)

        operation = display.resize if transport == "native" else backend.factory
        resize = operation.side_effect
        operation.side_effect = OSError("resize unavailable")
        with pytest.raises(WindowTargetError):
            manager.set_targets([resized])
        assert viewport() == (7, 640, 360, 1.5)

        operation.side_effect = resize
        manager.set_targets([resized])
        assert viewport() == (7, 360, 640, 2)
        if transport == "surface":
            backend.producers[-1].render.side_effect = ConnectionError("receiver disconnected")
            next(iter(backend.callbacks.values()))()
        else:
            manager.set_targets([])
        assert manager.preview_bindings == frozenset()

        manager.set_targets([{**resized, "surface_binding_id": 8}])
        assert viewport() == (8, 360, 640, 2)
    finally:
        manager.shutdown()
    assert manager.preview_bindings == frozenset()


def test_graph_contention_skips_frame_without_blocking_graphics_thread(backend):
    guard = threading.RLock()
    resolver = Mock()
    manager = LibobsSurfaceOutput(backend.runtime, guard, resolver)
    manager.set_targets([_target()])
    callback = next(iter(backend.callbacks.values()))
    with guard:
        worker = threading.Thread(target=callback)
        worker.start()
        worker.join(timeout=1)
        completed_without_guard = not worker.is_alive()
    worker.join(timeout=1)
    assert completed_without_guard
    resolver.assert_not_called()
    backend.producers[0].render.assert_not_called()
    manager.shutdown()


def test_reconcile_callback_removal_cannot_deadlock_on_graph_guard(backend):
    manager = _manager(backend)
    manager.set_targets([_target()])
    original_remove = backend.runtime.ob.remove_main_render_callback.side_effect

    def synchronize(token):
        # Model native removal waiting for an already-dispatched gfx callback.
        worker = threading.Thread(target=backend.callbacks[token])
        worker.start()
        worker.join(timeout=1)
        assert not worker.is_alive(), "render callback waited for the reconcile guard"
        original_remove(token)

    backend.runtime.ob.remove_main_render_callback.side_effect = synchronize
    manager.set_targets([])
    backend.producers[0].render.assert_not_called()
    backend.producers[0].close.assert_called_once()
    assert not backend.callbacks


def test_slow_consumer_does_not_prevent_other_targets_rendering(backend):
    manager = _manager(backend)
    manager.set_targets([_target(), _target("two")])
    backend.producers[0].render.return_value = False
    next(iter(backend.callbacks.values()))()
    assert all(producer.render.call_count == 1 for producer in backend.producers)
    manager.shutdown()


def test_disconnected_consumer_does_not_prevent_other_targets_rendering(backend, caplog):
    manager = _manager(backend)
    manager.set_targets([_target(), _target("two")])
    backend.producers[0].render.side_effect = ConnectionError("receiver exited")
    next(iter(backend.callbacks.values()))()
    backend.producers[1].render.assert_called_once()
    assert not caplog.records
    assert len(manager.render_targets) == 1
    manager.shutdown()


def test_closed_receiver_is_retired_once_before_control_thread_cleanup(backend):
    manager = _manager(backend)
    manager.set_targets([_target()])
    producer = backend.producers[0]
    producer.render.side_effect = ConnectionError("receiver exited")
    callback = next(iter(backend.callbacks.values()))

    callback()
    callback()

    assert producer.render.call_count == 1
    assert not manager.render_targets
    producer.close.assert_not_called()
    backend.runtime.ob.remove_main_render_callback.assert_not_called()
    manager.shutdown()


def test_control_poll_closes_retired_owner_and_removes_last_callback(backend, caplog):
    manager = _manager(backend)
    manager.set_targets([_target()])
    producer = backend.producers[0]
    producer.render.side_effect = ConnectionError("window closed")
    next(iter(backend.callbacks.values()))()

    assert manager.poll() == (("one", producer.endpoint, 0),)
    assert manager.poll() == ()
    manager.shutdown()

    producer.close.assert_called_once()
    assert not backend.callbacks
    assert not caplog.records


def test_unexpected_native_failure_is_reported_once_and_retired(backend, caplog):
    manager = _manager(backend)
    manager.set_targets([_target()])
    producer = backend.producers[0]
    producer.render.side_effect = RuntimeError("native render failed")
    callback = next(iter(backend.callbacks.values()))
    callback()
    callback()
    manager.poll()

    assert producer.render.call_count == 1
    producer.close.assert_called_once()
    assert len(caplog.records) == 1
    assert caplog.records[0].levelname == "WARNING"
    assert caplog.records[0].exc_info is not None
    manager.shutdown()


def test_poll_preserves_the_active_callback_for_healthy_receivers(backend):
    manager = _manager(backend)
    manager.set_targets([_target(), _target("healthy")])
    backend.producers[0].render.side_effect = ConnectionError("window closed")
    token, render = next(iter(backend.callbacks.items()))
    render()
    manager.poll()
    assert tuple(backend.callbacks) == (token,)
    render()

    backend.producers[0].close.assert_called_once()
    assert backend.producers[0].render.call_count == 1
    assert backend.producers[1].render.call_count == 2
    assert len(manager.render_targets) == 1
    manager.shutdown()


def test_window_poll_reports_all_new_disconnections_including_anonymous_targets(backend):
    manager = LibobsWindowOutput(backend.runtime, Mock())
    assert manager.poll() == ()
    targets = [_target("receiver", target_id="preview"), _target("anonymous", target_id="")]
    manager.set_targets(targets)
    preview, anonymous = backend.producers
    for producer in backend.producers:
        producer.render.side_effect = ConnectionError("window closed")

    next(iter(backend.callbacks.values()))()
    assert manager.poll() == (("preview", preview.endpoint, 0), (None, anonymous.endpoint, 0))
    assert manager.poll() == ()
    manager.shutdown()
    for producer in backend.producers:
        producer.close.assert_called_once()
    assert not backend.callbacks


def test_failed_identity_waits_for_withdrawal_or_replacement(backend):
    manager = LibobsWindowOutput(backend.runtime, Mock())
    target = _target("receiver", target_id="preview", bus_id="preview")
    display = _display_target(1, "projection")
    manager.set_targets([target, display])
    producer = backend.producers[0]
    producer.render.side_effect = ConnectionError("window closed")
    next(iter(backend.callbacks.values()))()

    with pytest.raises(WindowTargetError) as failure:
        manager.set_targets([target, {**display, "width": 800}])
    assert failure.value.target_ids == ("preview",)
    assert failure.value.unbound_target_ids == ("preview",)
    assert len(backend.producers) == 1 and not backend.callbacks
    assert manager.render_targets == (("projection", ""),)
    producer.close.assert_called_once()
    assert manager.poll() == (("preview", producer.endpoint, 0),)
    assert manager.poll() == ()
    manager.set_targets([_target("replacement")])
    assert len(backend.producers) == 2 and len(backend.callbacks) == 1
    manager.set_targets([])
    manager.set_targets([target])
    assert len(backend.producers) == 3
    manager.shutdown()
    assert all(producer.close.call_count == 1 for producer in backend.producers)


def test_rebound_endpoint_can_render_before_its_old_disconnect_is_drained(backend):
    manager = _manager(backend)
    try:
        target = _target("preview", surface_binding_id=7)
        manager.set_targets([target, _target("projection")])
        previous, projection = backend.producers
        previous.render.side_effect = ConnectionError("receiver closed")
        next(iter(backend.callbacks.values()))()

        manager.set_targets([{**target, "surface_binding_id": 8}, _target("projection")])
        replacement = backend.producers[-1]
        next(iter(backend.callbacks.values()))()

        replacement.render.assert_called_once()
        previous.close.assert_called_once()
        projection.close.assert_not_called()
        assert manager.poll() == (("preview", replacement.endpoint, 7),)
    finally:
        manager.shutdown()


def test_shutdown_and_late_poll_do_not_repeat_native_cleanup(backend):
    manager = _manager(backend)
    manager.set_targets([_target()])
    producer = backend.producers[0]
    manager.shutdown()
    manager.poll()
    manager.shutdown()
    producer.close.assert_called_once()
    assert not backend.callbacks


def test_failed_scene_resolution_is_isolated_to_its_target(backend):
    resolver = Mock(side_effect=[LookupError("scene was removed"), object()])
    manager = _manager(backend, resolver)
    manager.set_targets([_target(), _target("two")])
    next(iter(backend.callbacks.values()))()
    backend.producers[0].render.assert_not_called()
    backend.producers[1].render.assert_called_once()
    manager.shutdown()


def test_route_update_reuses_producer_but_re_resolves_scene(backend):
    resolver = Mock()
    manager = _manager(backend, resolver)
    manager.set_targets([_target(scene_id="first")])
    manager.set_targets([_target(scene_id="second")])
    next(iter(backend.callbacks.values()))()
    assert len(backend.producers) == 1
    assert resolver.call_args.args == ("scene", "second")
    assert len(backend.callbacks) == 1
    manager.shutdown()


def test_endpoint_replacement_and_canvas_resize_recreate_owned_producers(backend):
    manager = _manager(backend)
    manager.set_targets([_target()])
    manager.set_targets([_target("replacement")])
    backend.producers[0].close.assert_called_once()
    backend.runtime.video.width = 1920
    backend.runtime.video.height = 1080
    manager.set_targets([_target("replacement")])
    backend.producers[1].close.assert_called_once()
    assert len(backend.producers) == 3
    backend.factory.assert_called_with("org.pylibobs.surfaces.replacement", 1920, 1080)
    manager.shutdown()


def test_disabled_targets_release_resources_and_callbacks_then_can_reenable(backend):
    manager = _manager(backend)
    manager.set_targets([_target()])
    manager.set_targets([_target(visible=False)])
    backend.producers[0].close.assert_called_once()
    assert not backend.callbacks and not manager.render_targets
    manager.set_targets([_target()])
    assert len(backend.producers) == 2 and len(backend.callbacks) == 1
    manager.shutdown()
    manager.shutdown()
    backend.producers[1].close.assert_called_once()
    assert not backend.callbacks


def test_surface_target_serializes_connection_metadata_and_zero_native_handle():
    from solin.core.scenes.engine import OutputWindowTarget
    from solin.core.scenes.model import BusId
    from solin.core.scenes.process_engine import _window_target_record

    values = dict(bus_id=BusId.MEDIA_WINDOWS, target_id="projection", screen_id="screen",
                  native_handle=0, surface_endpoint="org.pylibobs.surfaces.example", surface_binding_id=7,
                  x=0, y=0, width=640, height=360, device_pixel_ratio=2)
    target = OutputWindowTarget(**values)
    record = _window_target_record(target)
    assert record["native_handle"] == 0
    assert record["surface_endpoint"] == target.surface_endpoint
    assert record["surface_binding_id"] == target.surface_binding_id
    with pytest.raises(ValueError, match="no native handle"):
        OutputWindowTarget(**{**values, "native_handle": 0x123456})


def test_unavailable_endpoint_does_not_prevent_healthy_window_connection(backend):
    manager = _manager(backend)
    create = backend.factory.side_effect

    def connect(endpoint, width, height):
        if endpoint.endswith(".unavailable"):
            raise ConnectionError("receiver closed before request arrived")
        return create(endpoint, width, height)

    backend.factory.side_effect = connect
    with pytest.raises(WindowTargetError) as failure:
        manager.set_targets([_target("unavailable"), _target("healthy")])
    assert failure.value.target_ids == ("unavailable",)
    assert len(backend.producers) == 1
    assert backend.producers[0].endpoint.endswith(".healthy")
    next(iter(backend.callbacks.values()))()
    backend.producers[0].render.assert_called_once()
    manager.shutdown()


def test_native_render_cadence_does_not_drop_frames_under_clock_jitter(backend, monkeypatch):
    import time
    ticks = iter(100 + i / 30 + (0.0001 if i % 2 else 0) for i in range(300))
    monkeypatch.setattr(time, "monotonic", lambda: next(ticks))
    manager = _manager(backend)
    manager.set_targets([_target()])
    render = next(iter(backend.callbacks.values()))
    for _ in range(300):
        render()
    assert backend.producers[0].render.call_count == 300
    manager.shutdown()


def test_failed_connection_reports_error_and_can_retry_without_losing_healthy_target(backend):
    manager = _manager(backend)
    create = backend.factory.side_effect
    failed = True

    def connect(endpoint, width, height):
        if endpoint.endswith(".unavailable") and failed:
            raise RuntimeError("native allocation failed")
        return create(endpoint, width, height)

    backend.factory.side_effect = connect
    targets = [_target("unavailable"), _target("healthy")]
    with pytest.raises(WindowTargetError) as failure:
        manager.set_targets(targets)
    assert failure.value.target_ids == ("unavailable",)
    assert len(manager.render_targets) == 1
    healthy = backend.producers[0]
    failed = False
    manager.set_targets(targets)
    assert len(manager.render_targets) == 2
    next(iter(backend.callbacks.values()))()
    healthy.render.assert_called_once()
    assert backend.producers.count(healthy) == 1
    manager.shutdown()


def test_unchanged_targets_preserve_native_callback_and_owned_producer(backend):
    manager = _manager(backend)
    manager.set_targets([_target()])
    tokens = tuple(backend.callbacks)
    manager.set_targets([_target()])
    assert tuple(backend.callbacks) == tokens
    backend.runtime.ob.remove_main_render_callback.assert_not_called()
    assert len(backend.producers) == 1
    manager.shutdown()


def test_withdrawal_after_retirement_releases_the_failed_identity(backend):
    manager = _manager(backend)
    manager.set_targets([_target()])
    backend.producers[0].render.side_effect = ConnectionError("window closed")
    next(iter(backend.callbacks.values()))()
    manager.poll()
    manager.set_targets([])
    manager.set_targets([_target()])
    assert len(manager.render_targets) == 1
    assert len(backend.producers) == 2
    manager.shutdown()
