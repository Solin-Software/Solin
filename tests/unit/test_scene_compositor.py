"""Scene routing contracts independent of the graphics driver and capture hardware."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, nullcontext
from queue import SimpleQueue
from threading import Event
from unittest.mock import Mock, patch

import pytest

from solin.core.cameras.identity import device_key
from solin.core.media.sidecar.composition import Canvas, Selection
from solin.core.media.sidecar.graph import Graph
from solin.core.media.sidecar.runtime import CANVAS_FPS
from solin.core.media.sidecar.scene_commands import SceneCommands, SceneReply
from solin.core.media.sidecar.surface import Surface
from solin.core.media.sidecar.transitions import Transition, interpolate
from solin.core.scenes.framing import fitted_frame
from solin.core.scenes.room import ROOM_SCENE_PREFIX, RoomLayout

_NO_CROP = dict(left=0, top=0, right=0, bottom=0)
_LAYER = dict(
    id="input",
    kind="content",
    sourceId="content",
    visible=True,
    x=0,
    y=0,
    width=1,
    height=1,
    rotation=0,
    mirror=False,
    fit="contain",
    crop=_NO_CROP,
)
_CAMERA = _LAYER | dict(id="camera", kind="camera", sourceId="device")
_NESTED = _LAYER | dict(id="outer", kind="scene", sourceId="inner")


def _window(key: str = "a" * 32, **options) -> dict:
    settings = dict(
        platform="windows",
        target="private:opaque:target",
        label="private label",
        priority="title",
        cursor=True,
        clientArea=True,
        method="auto",
    )
    return _LAYER | dict(id=key, kind="window", sourceId=key, window=settings | options)


def _message(*layers: dict, editor: str = "root", live: str = "root") -> dict:
    scenes = [
        dict(id="root", layers=list(layers), transition=None),
        dict(id="inner", layers=[_LAYER], transition=None),
    ]
    document = dict(
        scenes=scenes,
        cameras=[dict(id="device", kind="local", deviceId="Webcam:PATH", mode={})],
        transition=dict(kind="cut", duration=0),
    )
    return dict(document=document, sceneId=editor, liveId=live, profileId="profile", layerId="")


def test_automatic_mode_follows_the_physical_device_without_changing_the_document() -> None:
    message = _message(_CAMERA)
    camera = message["document"]["cameras"][0]
    preferred = dict(width=1920, height=1080)
    preferences = {device_key(camera["deviceId"]): preferred, "other": dict(width=640)}

    assert Selection(message).cameras[0]["automaticMode"] == {}
    message["automaticModes"] = {"other": preferred}
    assert Selection(message).cameras[0]["automaticMode"] == {}
    message["automaticModes"] = preferences
    assert Selection(message).cameras[0]["automaticMode"] == preferred
    assert camera["mode"] == {} and "automaticMode" not in camera

    camera["mode"] = dict(width=1280, height=720)
    assert "automaticMode" not in Selection(message).cameras[0]
    camera.update(kind="rtsp", deviceId="", mode={})
    assert "automaticMode" not in Selection(message).cameras[0]


@pytest.fixture(autouse=True)
def _mock_still_upload(monkeypatch):
    monkeypatch.setattr(
        "solin.core.media.sidecar.room_grid.still_source", lambda *_: Mock(width=160, height=90)
    )


def _runtime() -> Mock:
    runtime = Mock()
    runtime.lib.obs_obj_invalid.return_value = False
    runtime.graphics.side_effect = nullcontext
    runtime.ob.BoundsType.configure_mock(SCALE_INNER=2, SCALE_OUTER=3, STRETCH=1)
    runtime.ob.Alignment.CENTER = 0

    def scene(_name: str) -> Mock:
        result = Mock()
        result.add.side_effect = lambda source: Mock(source=source)
        result.as_source.return_value.configure_mock(width=1920, height=1080)
        return result

    runtime.ob.Scene.create_private.side_effect = scene
    return runtime


def test_pending_and_empty_projection_never_borrow_the_operator_input() -> None:
    graph = Graph(_runtime())
    graph.attach(Mock(width=100, height=50))
    graph.route(False)
    live = graph.add(160, 90, pytest.fail, audience=True, awaiting_scene=True)
    assert graph.program_frame(live)[0] is None
    graph.configure(_message(_LAYER))
    assert graph.program_frame(live)[0] is not None
    graph.configure(_message(_LAYER, live="", editor=""))
    assert graph.program_frame(live)[0] is None
    graph.remove(live)
    graph.shutdown()


def test_editor_only_idle_demand_tracks_visible_nested_content_and_source_isolation() -> None:
    graph = Graph(_runtime())
    editor = graph.add(160, 90, pytest.fail, editor=True)
    graph.replace_idle(Mock(width=32, height=24), static=False)
    graph.configure(_message(_NESTED, live=""))
    assert graph.idle_live
    message = _message(_NESTED | dict(visible=False), live="")
    graph.configure(message)
    assert not graph.idle_live
    graph.configure(message | dict(layerId="outer"))
    assert graph.idle_live
    graph.remove(editor)
    assert not graph.idle_live
    graph.shutdown()


def test_static_frame_cache_is_invalidated_only_for_the_edited_target() -> None:
    graph = Graph(_runtime())
    live = graph.add(160, 90, pytest.fail, audience=True)
    editor = graph.add(160, 90, pytest.fail, editor=True)
    graph.replace_idle(Mock(width=32, height=24), static=True)
    graph.configure(_message(_LAYER))
    program = graph.program_frame(live)
    _, token = graph.program_frame(editor)
    assert token and graph.program_frame(editor)[1] is token
    for layer in (_LAYER | dict(x=0.5), {}):
        graph.draft(layer)
        new = graph.program_frame(editor)[1]
        assert new is not token and new is not None
        token = new
        assert graph.program_frame(live) == program
    graph.remove(live)
    graph.remove(editor)
    graph.shutdown()


def test_rejected_idle_replacement_keeps_the_source_and_static_frame() -> None:
    runtime = _runtime()
    graph = Graph(runtime)
    live = graph.add(160, 90, pytest.fail, audience=True)
    graph.configure(_message(_LAYER))
    graph.replace_idle(Mock(width=32, height=24), static=True)
    before = graph.program_frame(live)
    runtime.ob.Scene.create_private.side_effect = RuntimeError
    with pytest.raises(RuntimeError):
        graph.replace_idle(Mock(width=640, height=480), static=False)
    assert graph.program_frame(live) == before
    assert graph.status()["sizes"]["input"] == dict(width=32, height=24)
    graph.remove(live)
    graph.shutdown()


def test_bad_reference_or_failed_build_keeps_the_previous_scene() -> None:
    runtime = _runtime()
    graph = Graph(runtime)
    live = graph.add(160, 90, pytest.fail, audience=True)
    graph.configure(_message(_LAYER))
    before = graph.program_frame(live)
    with pytest.raises(ValueError):
        graph.configure(_message(_NESTED | dict(sourceId="root")))
    runtime.ob.Scene.create_private.side_effect = RuntimeError
    with pytest.raises(RuntimeError):
        graph.configure(_message(_NESTED))
    assert graph.program_frame(live) == before
    graph.remove(live)
    graph.shutdown()


def test_slow_camera_open_does_not_block_player_or_publish_retired_media() -> None:
    graph = Graph(_runtime())
    live = graph.add(160, 90, pytest.fail, audience=True)
    graph.attach(Mock(width=100, height=50))
    graph.route(False)
    graph.configure(_message(_LAYER))
    before = graph.program_frame(live)
    entered, release = Event(), Event()

    def open_camera(camera: dict) -> Mock:
        assert camera["profileId"] == "profile"
        entered.set()
        assert release.wait(5)
        return Mock(width=64, height=24)

    captures = Mock()
    captures.get.side_effect = open_camera
    captures.issue.return_value = None
    graph._captures = captures
    with ThreadPoolExecutor(1) as worker:
        pending = worker.submit(graph.configure, _message(_LAYER, _CAMERA))
        try:
            assert entered.wait(5)
            assert graph.program_frame(live) == before
            graph.close()
            graph.attach(Mock(width=200, height=100))
        finally:
            release.set()
        assert pending.result(timeout=5)["sizes"]["input"]["width"] == 200
    captures.get.assert_called_once()
    graph.remove(live)
    graph.close()
    graph.shutdown()
    captures.close.assert_called_once()


def test_camera_sizing_and_health_report_edges_without_leaking_native_errors() -> None:
    graph = Graph(_runtime())
    editor = graph.add(160, 90, pytest.fail, editor=True)
    captures = Mock()
    graph._captures = captures
    captures.get.side_effect = RuntimeError("private endpoint")
    notify = Mock()
    graph.on_sizes_changed = notify
    message = _message(_CAMERA, live="")
    result = graph.configure(message)
    assert result["errors"] == {"device": "camera_unavailable"} and "private" not in str(result)
    captures.get.side_effect = None
    source = captures.get.return_value
    source.width, source.height = 0, 0
    captures.issue.return_value = None
    status = graph.reconcile()
    assert not status["sizes"] and not status["errors"]
    source.width, source.height = 640, 480
    graph.program_frame(editor)
    assert graph.status()["sizes"]["camera"] == dict(width=640, height=480)
    graph.program_frame(editor)
    notify.assert_called_once()
    for issue in ("camera_no_frames", "camera_mode_mismatch", None):
        notify.reset_mock()
        captures.issue.return_value = issue
        graph.program_frame(editor)
        graph.program_frame(editor)
        notify.assert_called_once()
        assert graph.status()["errors"] == ({"device": issue} if issue else {})
    graph.remove(editor)
    graph.shutdown()


def test_missing_image_filters_keep_camera_available_and_skip_preview_effects():
    runtime = _runtime()
    runtime.image_adjustments_available = False
    graph = Graph(runtime)
    graph._captures = captures = Mock()
    captures.issue.return_value = None
    captures.get.return_value = Mock(width=640, height=480)
    live = graph.add(160, 90, pytest.fail, audience=True)
    target = "@feed:image"
    preview = graph.add(160, 90, pytest.fail, feed=target)
    message: dict = _message(_CAMERA) | dict(feeds={target: "@camera:device"}, imageDrafts={target: {}})
    message["document"]["cameras"][0]["image"] = dict(contrast=25)
    try:
        status = graph.configure(message)
        assert not status["imageAdjustmentsAvailable"] and not status["errors"]
        graph.image_draft({target: dict(sharpness=30)})
        for view in live, preview:
            assert graph.program_frame(view)[0] is not None
        runtime.ob.Source.create_private.assert_not_called()
    finally:
        graph.remove(preview)
        graph.remove(live)
        graph.shutdown()


def test_invalid_shader_rolls_back_partial_chain_and_leaves_raw_camera_usable():
    runtime = _runtime()
    branch, color, invalid = Mock(width=640, height=480), Mock(), Mock()
    runtime.ob.Source.create_private.side_effect = [branch, color, invalid]
    runtime.lib.obs_obj_invalid.side_effect = lambda ptr: ptr is invalid._ptr
    graph = Graph(runtime)
    graph._captures = captures = Mock()
    captures.issue.return_value = None
    captures.get.return_value = Mock(width=640, height=480)
    live = graph.add(160, 90, pytest.fail, audience=True)
    message = _message(_CAMERA, editor="")
    message["document"]["cameras"][0]["image"] = dict(contrast=25, sharpness=15)
    try:
        status = graph.configure(message)
        assert not status["imageAdjustmentsAvailable"] and not status["errors"]
        assert graph.program_frame(live)[0] is not None
        branch.remove_filter.assert_called_once_with(color)
        for source in branch, color, invalid:
            source.release.assert_called_once()
    finally:
        graph.remove(live)
        graph.shutdown()


def test_adjusted_source_survives_transition_and_releases_before_camera(monkeypatch):
    clock = _transition_clock(monkeypatch)
    runtime = _runtime()
    branch, effect = Mock(width=640, height=480), Mock()
    runtime.ob.Source.create_private.side_effect = [branch, effect]
    graph = Graph(runtime)
    graph._captures = captures = Mock()
    captures.issue.return_value = None
    raw = captures.get.return_value = Mock(width=640, height=480)
    live = graph.add(160, 90, pytest.fail, audience=True)
    message = _message(_CAMERA, editor="")
    message["document"]["cameras"][0]["image"] = dict(sharpness=25)
    try:
        graph.configure(message)
        graph.configure(message)
        branch.add_filter.assert_called_once_with(effect)
        switch = _message(_CAMERA, editor="", live="inner")
        switch["document"]["transition"] = dict(kind="dissolve", duration=300)
        graph.configure(switch)
        assert id(raw) in captures.retain.call_args.args[0]
        branch.release.assert_not_called()
        clock.return_value = 2.0
        graph.program_frame(live)
        graph.retire_captures()
        branch.remove_filter.assert_called_once_with(effect)
        effect.release.assert_called_once()
        branch.release.assert_called_once()
        captures.retain.assert_called_with(set())
    finally:
        graph.remove(live)
        graph.shutdown()


def test_feed_camera_warning_follows_visible_nested_layers_and_recovers() -> None:
    graph = Graph(_runtime())
    captures = Mock()
    graph._captures = captures
    captures.get.return_value = Mock(width=640, height=480)
    captures.issue.return_value = "camera_no_frames"
    message = _message(_NESTED, live="", editor="")
    message["document"]["scenes"][1]["layers"] = [_CAMERA]
    message["document"]["scenes"].append(
        dict(id="hidden", layers=[_CAMERA | {"visible": False}], transition=None)
    )
    message["feeds"] = {"card": "root", "nested": "inner", "other": "hidden"}
    try:
        assert set(graph.configure(message)["failedSceneIds"]) == {"root", "inner"}
        captures.issue.return_value = None
        assert not graph.status()["failedSceneIds"]
    finally:
        graph.shutdown()


def test_output_usage_excludes_hidden_and_preview_only_cameras_and_follows_nested_scenes():
    graph = Graph(_runtime())
    captures = graph._captures = Mock()
    captures.issue.return_value = None
    captures.get.return_value = Mock(width=640, height=480)
    audience = graph.add(160, 90, pytest.fail, audience=True)
    message = _message(_NESTED, editor="inner")
    message["document"]["scenes"][1]["layers"] = [_CAMERA]
    message["document"]["scenes"].append(
        dict(id="hidden", layers=[_NESTED | {"visible": False}], transition=None)
    )
    try:
        status = graph.configure(message | dict(programId="hidden"))
        assert status["projectionCameras"] == ["device"] and not status["programCameras"]
        status = graph.configure(message | dict(liveId="hidden", programId="root"))
        assert status["programCameras"] == ["device"] and not status["projectionCameras"]
        status = graph.configure(message | dict(liveId="hidden", programId="hidden"))
        assert not status["projectionCameras"] and not status["programCameras"]
    finally:
        graph.remove(audience)
        graph.shutdown()


@pytest.fixture
def canvas():
    runtime = _runtime()
    runtime.ob.TransformInfo.side_effect = lambda **fields: fields
    with ExitStack() as stack:
        yield Canvas(runtime, (1920, 1080), stack)


@pytest.mark.parametrize(
    "source,fit,edge,distance,expected_crop,expected_center,expected_size",
    [
        ((1440, 1080), "contain", "left", 192, (0, 0, 0, 0), (960, 540), (1440, 1080)),
        ((1440, 1080), "contain", "left", 480, (240, 0, 0, 0), (1080, 540), (1200, 1080)),
        ((1080, 1080), "contain", "right", 528, (0, 0, 108, 0), (906, 540), (972, 1080)),
        ((1920, 800), "contain", "top", 180, (0, 40, 0, 0), (960, 560), (1920, 760)),
        ((1440, 1080), "cover", "bottom", 108, (0, 135, 0, 216), (960, 486), (1920, 972)),
    ],
)
def test_visual_crop_keeps_the_fitted_picture_stationary(
    canvas, source, fit, edge, distance, expected_crop, expected_center, expected_size
):
    layer = _LAYER | dict(fit=fit)
    placed = canvas.add(Mock(width=source[0], height=source[1]), layer)
    horizontal = edge in ("left", "right")
    delta = distance / (1920 if horizontal else 1080)
    crop = _NO_CROP | {edge: delta, "beforeFit": _NO_CROP}
    placed.apply(
        layer
        | dict(
            crop=crop,
            x=delta if edge == "left" else 0,
            y=delta if edge == "top" else 0,
            width=1 - delta if horizontal else 1,
            height=1 if horizontal else 1 - delta,
        )
    )
    transform = placed.item.set_transform.call_args.args[0]
    assert placed.item.crop == expected_crop
    left, top, right, bottom = placed.item.crop
    sx, sy = transform["scale"]
    width, height = (source[0] - left - right) * sx, (source[1] - top - bottom) * sy
    x, y = transform["pos"]
    assert (x + width / 2, y + height / 2) == pytest.approx(expected_center)
    assert (width, height) == pytest.approx(expected_size)


@pytest.mark.parametrize("top", [0.05, 1 - 0.85])
def test_cover_crop_preserves_partial_rows_at_every_output_scale(top):
    layer = _LAYER | dict(
        fit="cover", y=top, height=1 - top, crop=_NO_CROP | dict(top=top, beforeFit=_NO_CROP)
    )
    frame = fitted_frame(layer, (160, 120), 16 / 9)
    assert frame is not None
    # The visible 90 source rows start at row 15 before the Alt gesture.
    assert frame.crop == pytest.approx((0, 15 + 90 * top, 0, 15))
    for width, height in ((960, 540), (1280, 720), (1920, 1080), (3840, 2160)):
        runtime = _runtime()
        runtime.ob.TransformInfo.side_effect = lambda **fields: fields
        with ExitStack() as stack:
            output = Canvas(runtime, (width, height), stack)
            placed = output.add(Mock(width=160, height=120), layer)
            outer = placed.item.set_transform.call_args.args[0]
            assert outer["pos"] == pytest.approx((0, top * height))
            assert (height - placed.item.crop[3]) * outer["scale"][1] == pytest.approx(frame.height * height)


def test_viewport_failure_leaves_the_previous_draft_visible_and_can_retry(canvas):
    source = Mock(width=64, height=64)
    placed = canvas.add(source, _LAYER)
    original = placed.item
    original.visible = True
    layer = _LAYER | dict(x=0.3, width=0.7, crop=_NO_CROP | dict(left=0.3, beforeFit=_NO_CROP))
    with patch.object(canvas.scene, "add", side_effect=RuntimeError), pytest.raises(RuntimeError):
        placed.apply(layer)
    assert original.visible
    placed.apply(layer)
    viewport = placed.item
    assert viewport.visible and not original.visible
    placed.apply(_LAYER)
    assert original.visible and not viewport.visible


def test_mirrored_rotated_crop_tracks_an_active_draft_when_a_window_resizes(canvas):
    layer = _window() | dict(rotation=90, mirror=True)
    placed = canvas.add(Mock(width=1440, height=1080), layer)
    item = placed.item
    crop = _NO_CROP | dict(right=0.1, beforeFit=_NO_CROP)
    placed.apply(layer | dict(x=0.05, y=96 / 1080, width=0.9, crop=crop))
    # The mirrored top-left corner is at the bottom right after a quarter turn.
    assert item.set_transform.call_args.args[0]["pos"] == pytest.approx((1500, 1260))
    assert item.crop == (0, 0, 0, 0)
    item.source.width = 1920
    assert placed.refresh()
    assert item.crop == (0, 0, 192, 0)
    assert item.set_transform.call_args.args[0]["pos"] == pytest.approx((1500, 1500))
    placed.apply(layer)
    assert item.crop == (0, 0, 0, 0)
    assert item.set_transform.call_args.args[0]["pos"] == pytest.approx((960, 540))


def test_empty_crop_keeps_capture_active_until_recovery_or_teardown():
    runtime = _runtime()
    source = Mock(width=1080, height=1080)
    crop = _NO_CROP | dict(left=0.8, beforeFit=_NO_CROP)
    with ExitStack() as stack:
        canvas = Canvas(runtime, (1920, 1080), stack)
        placed = canvas.add(source, _window() | dict(x=0.8, width=0.2, crop=crop))
        assert not placed.item.visible
        runtime.lib.obs_source_inc_showing.assert_called_once_with(source._ptr)
        source.width = 1920
        assert placed.refresh()
        assert placed.item.visible and placed.item.crop == (1536, 0, 0, 0)
        runtime.lib.obs_source_dec_showing.assert_called_once_with(source._ptr)
        source.width = 1080
        assert placed.refresh()
        assert not placed.item.visible
    assert runtime.lib.obs_source_inc_showing.call_count == runtime.lib.obs_source_dec_showing.call_count == 2


@pytest.mark.parametrize("entering", [True, False])
def test_merge_keeps_an_empty_crop_hidden_and_respects_the_fade_on_recovery(canvas, entering):
    shared = canvas.add(Mock(width=1920, height=1080), _LAYER)
    source = Mock(width=1080, height=1080)
    crop = _NO_CROP | dict(left=0.8, beforeFit=_NO_CROP)
    trimmed = canvas.add(source, _window() | dict(width=0.2, crop=crop))
    single = Mock(root=Mock(items=[shared], size=canvas.size))
    both = Mock(root=Mock(items=[shared, trimmed], size=canvas.size))
    start, end = (single, both) if entering else (both, single)
    transition = Transition(canvas.runtime, start, end, dict(kind="merge", duration=400))
    with transition.lifetime:
        placed, _, _ = transition.fades[0]
        assert not placed.item.visible
        transition.start(0)
        assert not placed.item.visible
        source.width = 1920
        assert placed.refresh()
        assert placed.item.visible is entering


def test_merge_from_a_source_crop_preserves_the_fit_at_both_ends():
    basis = _NO_CROP | dict(left=0.1)
    start = _LAYER | dict(crop=basis)
    end = _LAYER | dict(crop=basis | dict(left=0.4, beforeFit=_NO_CROP))
    middle = interpolate(start, end, 0.5)
    assert middle["crop"]["left"] == pytest.approx(0.25)
    assert middle["crop"]["beforeFit"]["left"] == pytest.approx(0.05)


def test_merge_uses_short_rotation_and_interpolates_fractional_crop() -> None:
    start = _LAYER | dict(rotation=350)
    end = _LAYER | dict(rotation=10, x=0.5, crop=dict(left=0.3))
    middle = interpolate(start, end, 0.5)
    assert middle["rotation"] % 360 == 0
    assert middle["x"] == 0.25 and middle["crop"]["left"] == 0.15


def _transition_clock(monkeypatch) -> Mock:
    clock = Mock(return_value=1.0)
    monkeypatch.setattr("solin.core.media.sidecar.graph.monotonic", clock)
    monkeypatch.setattr("solin.core.media.sidecar.transitions.monotonic", clock)
    return clock


@pytest.fixture
def window_source():
    with patch("solin.core.media.sidecar.window_capture.create_source") as create:
        create.return_value = Mock(width=800, height=600)
        yield create


def test_shared_window_resizes_across_nested_outputs_full_editor_and_committed_previews(window_source):
    runtime = _runtime()
    graph = Graph(runtime)
    layer: dict = _window() | dict(crop=dict(left=0.25), mirror=True, rotation=90)
    message = _message(_NESTED, editor="inner")
    message["document"]["scenes"][1]["layers"] = [layer]
    message.update(
        programId="root",
        layerId=layer["id"],
        feeds={"tile": "inner", "@preview:root": "root"},
        previewToken="token",
    )
    with ExitStack() as stack:
        stack.callback(graph.shutdown)
        editor = graph.add(320, 180, pytest.fail, editor=True)
        live = graph.add(640, 360, pytest.fail, audience=True)
        tile = graph.add(160, 90, pytest.fail, feed="tile")
        for view in (editor, live, tile):
            stack.callback(graph.remove, view)
        graph.replace_idle(Mock(width=320, height=180), static=True)
        status = graph.configure(message)
        assert not status["programCameras"] and not status["projectionCameras"]
        assert "private" not in str(status)
        assert graph.preview_subscription() == dict(previewToken="token", feeds={"@preview:root": "root"})
        assert graph.preview("token", layer["sourceId"]) is None
        assert graph.preview("token", "root")
        for view in (live, tile, editor):
            picture, static = graph.program_frame(view)
            assert picture is not None and static is None
        assert graph._outputs[editor].scene.dynamic[0].item.crop == (0, 0, 0, 0)
        placed = graph._outputs[live].scene.dynamic[0]
        assert placed.item.crop == (200, 0, 0, 0)
        graph.on_sizes_changed = notify = Mock()
        source = window_source.return_value
        source.width = 1200
        graph.program_frame(live)
        graph.program_frame(tile)
        assert placed.item.crop == (300, 0, 0, 0)
        assert graph.sizes()[layer["id"]] == dict(width=1200, height=600)
        notify.assert_called_once()
        source.height = 0
        assert graph.program_frame(tile) == (None, tile)
        assert graph.preview("token", "root") is None
        assert graph.status()["missingWindowLayerIds"] == [layer["id"]]
        source.height = 600
        assert graph.preview("token", "root")
        assert not graph.status()["missingWindowLayerIds"]
        assert notify.call_count == 3
        window_source.assert_called_once_with(runtime, layer["window"])
    source.release.assert_called_once()


def test_unavailable_window_isolated_from_camera_diagnostics_and_retried_only_on_request(window_source):
    graph = Graph(_runtime())
    graph._captures = captures = Mock()
    captures.get.return_value = Mock(width=640, height=480)
    captures.issue.return_value = None
    first, second = _window(), _window("b" * 32, label="renamed")
    message = _message(first, second, _CAMERA, _window("c" * 32, cursor=False) | dict(visible=False))
    message.update(feeds={"tile": "root"}, prepareId="root")
    window_source.side_effect = RuntimeError("private native details")
    tile = graph.add(160, 90, pytest.fail, feed="tile")
    try:
        status = graph.configure(message)
        assert status["missingWindowLayerIds"] == [first["id"], second["id"]]
        assert not status["preparedId"] and not status["errors"] and not status["failedSceneIds"]
        assert "private" not in str(status)
        for _ in range(3):
            assert graph.program_frame(tile)[0] is not None
        window_source.assert_called_once()
        window_source.side_effect = None
        recovered = graph.reconcile()
        assert recovered["preparedId"] == "root" and not recovered["missingWindowLayerIds"]
        assert window_source.call_count == 2
    finally:
        graph.remove(tile)
        graph.shutdown()


def test_window_preparation_observes_dimensions_without_an_attached_view(window_source):
    runtime = _runtime()
    graph = Graph(runtime)
    first, second = _window(), _window("b" * 32)
    source = window_source.return_value
    source.width = 0
    message = _message(first, second, editor="", live="")
    try:
        status = graph.configure(message | dict(prepareId="root"))
        assert not status["preparedId"]
        runtime.lib.obs_source_inc_showing.assert_called_once_with(source._ptr)
        render = runtime.ob.add_main_render_callback.call_args.args[0]
        graph.on_sizes_changed = notify = Mock()
        source.width = 800
        render(1920, 1080)
        render(1920, 1080)
        notify.assert_called_once()
        assert graph.routes()["preparedId"] == "root"
        graph.configure(message | dict(programId="root"))
        runtime.lib.obs_source_dec_showing.assert_any_call(source._ptr)
        window_source.assert_called_once()
        source.release.assert_not_called()
        graph.configure(message)
        source.release.assert_called_once()
    finally:
        graph.shutdown()


def test_remote_only_window_recovery_and_unsubscribe_do_not_enable_raw_access(window_source):
    runtime = _runtime()
    graph = Graph(runtime)
    layer = _window()
    key = layer["id"]
    request = _message(layer, editor="", live="")
    request.update(previewToken="token", feeds={"@preview:root": "root", "@preview:" + key: key})
    window_source.side_effect = RuntimeError("unavailable")
    try:
        status = graph.configure(request)
        assert status["missingWindowLayerIds"] == [key]
        assert not status["failedSceneIds"]
        assert graph.preview("token", "root") is None
        runtime.ob.render_source_to_bgra.assert_not_called()
        window_source.side_effect = None
        assert not graph.reconcile()["missingWindowLayerIds"]
        assert graph.preview("token", "root")
        assert graph.preview("token", key) is None
        assert graph.preview_subscription()["feeds"] == {"@preview:root": "root"}
        graph.configure(request | dict(previewToken="", feeds={}))
        assert graph.preview("token", "root") is None
        window_source.return_value.release.assert_called_once()
    finally:
        graph.shutdown()


def test_merge_pairs_duplicate_window_layers_and_retains_capture_until_last_output_finishes(
    window_source, monkeypatch
):
    clock = _transition_clock(monkeypatch)
    runtime = _runtime()
    graph = Graph(runtime)
    message = _message(_window(), editor="")
    message["document"]["scenes"][1]["layers"] = [_window("b" * 32, label="other") | dict(x=0.5)]
    message["document"]["transition"] = dict(kind="merge", duration=400)
    live = graph.add(160, 90, pytest.fail, audience=True)
    source = window_source.return_value
    try:
        graph.configure(message | dict(programId="root"))
        graph.configure(message | dict(programId="inner", liveId="inner"))
        render = runtime.ob.add_main_render_callback.call_args.args[0]
        clock.return_value += 0.2
        graph.program_frame(live)
        assert runtime.ob.TransformInfo.call_args.kwargs["pos"] == pytest.approx((120, 45))
        window_source.assert_called_once()
        switch: dict = _message(_LAYER, editor="") | dict(programId="root")
        switch["document"]["transition"] = dict(kind="dissolve", duration=400)
        graph.configure(switch)
        clock.return_value += 0.5
        graph.program_frame(live)
        graph.retire_captures()
        source.release.assert_not_called()
        graph.on_retire = retire = Mock()
        render(1920, 1080)
        retire.assert_called_once()
        graph.retire_captures()
        source.release.assert_called_once()
    finally:
        graph.remove(live)
        graph.shutdown()


def test_window_retarget_is_transactional_and_profile_scoped(window_source):
    runtime = _runtime()
    graph = Graph(runtime)
    original, rejected, replacement, other = (Mock(width=800, height=600) for _ in range(4))
    window_source.side_effect = [original, rejected, replacement, other]
    live = graph.add(160, 90, pytest.fail, audience=True)
    changed = _message(_window(cursor=False))
    try:
        graph.configure(_message(_window()))
        before = graph.program_frame(live)
        with (
            patch.object(runtime.ob.Scene, "create_private", side_effect=RuntimeError),
            pytest.raises(RuntimeError),
        ):
            graph.configure(changed)
        rejected.release.assert_called_once()
        original.release.assert_not_called()
        assert graph.program_frame(live) == before
        graph.configure(changed)
        original.release.assert_called_once()
        graph.configure(changed | dict(profileId="other"))
        replacement.release.assert_called_once()
        other.release.assert_not_called()
    finally:
        graph.remove(live)
        graph.shutdown()
    other.release.assert_called_once()


def test_outgoing_camera_is_borrowed_until_last_dissolve_frame(monkeypatch):
    clock = _transition_clock(monkeypatch)
    graph = Graph(_runtime())
    graph.on_retire = notify = Mock()
    captures = Mock()
    source = captures.get.return_value
    source.width, source.height = 640, 480
    captures.issue.return_value = None
    graph._captures = captures
    output = graph.add(160, 90, pytest.fail, audience=True)
    graph.configure(_message(_CAMERA, editor=""))
    switch = _message(_CAMERA, editor="", live="inner")
    switch["document"]["transition"] = dict(kind="dissolve", duration=300)
    assert graph.configure(switch)["projectionCameras"] == ["device"]
    captures.retain.assert_called_with({id(source)})
    graph.program_frame(output)
    notify.assert_not_called()
    clock.return_value = 2.0
    graph.program_frame(output)
    notify.assert_called_once()
    assert not graph.status()["projectionCameras"]
    graph.retire_captures()
    captures.retain.assert_called_with(set())
    graph.remove(output)
    graph.shutdown()


def test_automatic_switch_keeps_previous_content_until_the_destination_is_ready():
    graph = Graph(_runtime())
    output = graph.add(160, 90, pytest.fail, audience=True)
    initial = Mock(width=160, height=90)
    graph.replace_idle(initial, static=True)
    message: dict = _message(_LAYER, editor="") | {"visualRoute": False}
    message["document"]["transition"] = dict(kind="dissolve", duration=400)
    graph.configure(message)
    old = graph.program_frame(output)[0]
    graph.attach(Mock(width=160, height=90), presentation=1)
    graph.route(False)
    assert graph.program_frame(output)[0] is old
    graph.configure(message | {"liveId": "inner", "visualRoute": True})
    assert graph.idle_live
    graph.remove(output)
    graph.shutdown()


def test_decoder_replacement_for_seek_does_not_animate_but_new_presentation_does():
    runtime = _runtime()
    graph = Graph(runtime)
    output = graph.add(160, 90, pytest.fail, audience=True)
    graph.attach(Mock(width=160, height=90), presentation=1)
    graph.route(False)
    message = _message(_LAYER, editor="")
    message["document"]["transition"] = dict(kind="dissolve", duration=400)
    graph.configure(message)
    graph.close()
    graph.attach(Mock(width=160, height=90), presentation=1)
    runtime.ob.Transition.create.assert_not_called()
    graph.close()
    graph.attach(Mock(width=160, height=90), presentation=2)
    runtime.ob.Transition.create.assert_called_once()
    graph.remove(output)
    graph.shutdown()


def test_program_tracks_its_own_visual_edge_without_any_surfaces():
    runtime = _runtime()
    graph = Graph(runtime)
    graph.on_sizes_changed = changed = Mock()
    route = runtime.lib.obs_set_output_source
    message = _message(_LAYER, editor="", live="") | dict(programId="root", programVisual=False)
    status = graph.configure(message)
    assert status["programId"] == "root"
    assert graph.idle_live
    assert route.call_args.args[0] == 0
    original = route.call_args.args[1]
    graph.configure(message | dict(programId="inner", programVisual=True))
    assert graph.status()["programId"] == "root"
    route.assert_called_once_with(0, original)
    changed.reset_mock()
    graph.attach(Mock(width=640, height=480))
    graph.route(False)
    assert changed.called
    assert graph.status()["programId"] == "inner"
    assert route.call_args.args[1] != original
    assert not graph.idle_live
    graph.close()
    assert graph.status()["programId"] == "inner"
    status = graph.configure(message | dict(programId=""))
    assert status["programId"] == ""
    route.assert_called_with(0, runtime.ffi.NULL)
    runtime.ob.remove_main_render_callback.assert_called_once_with(
        runtime.ob.add_main_render_callback.return_value
    )
    graph.shutdown()


def test_projection_and_program_finish_independently_and_protect_outgoing_scenes(monkeypatch):
    clock = _transition_clock(monkeypatch)
    runtime = _runtime()
    graph = Graph(runtime)
    audience = graph.add(160, 90, pytest.fail, audience=True)
    message: dict = _message(_LAYER, editor="") | dict(programId="inner")
    message["document"]["scenes"][0]["transition"] = dict(kind="dissolve", duration=200)
    message["document"]["transition"] = dict(kind="fade_to_black", duration=800)
    graph.configure(message)
    render = runtime.ob.add_main_render_callback.call_args.args[0]
    status = graph.configure(message | dict(liveId="inner", programId="root"))
    assert set(status["outgoingIds"]) == {"root", "inner"}
    assert {c.args[0] for c in runtime.ob.Transition.create.call_args_list} == {
        "fade_transition",
        "fade_to_color_transition",
    }
    graph.on_sizes_changed = notify = Mock()
    clock.return_value = 1.3
    render(1920, 1080)
    assert graph.status()["outgoingIds"] == ["root"]
    program = runtime.lib.obs_set_output_source.call_args
    notify.assert_called_once()
    graph.program_frame(audience)
    assert graph.status()["outgoingIds"] == ["root"]
    graph.remove(audience)
    assert not graph.status()["outgoingIds"]
    assert notify.call_count == 2
    assert runtime.lib.obs_set_output_source.call_args == program
    graph.shutdown()
    runtime.lib.obs_set_output_source.assert_called_with(0, runtime.ffi.NULL)


def test_camera_prewarm_is_shared_with_feeds_and_retired_after_take(monkeypatch):
    clock = _transition_clock(monkeypatch)
    runtime = _runtime()
    graph = Graph(runtime)
    graph.on_retire = retire = Mock()
    graph._captures = captures = Mock()
    camera = captures.get.return_value
    camera.width, camera.height = 640, 480
    captures.issue.return_value = None
    message: dict = _message(_CAMERA, editor="", live="") | dict(programId="inner")
    graph.configure(message)
    route = runtime.lib.obs_set_output_source
    original = route.call_args.args[1]
    status = graph.configure(message | dict(prepareId="root"))
    route.assert_called_once_with(0, original)
    assert not status["programCameras"]
    assert status["programId"] == "inner" and status["preparedId"] == "root"
    runtime.lib.obs_source_inc_showing.assert_any_call(camera._ptr)
    captures.retain.assert_called_with({id(camera)})
    feed = graph.add(160, 90, pytest.fail, feed="still")
    assert graph.program_frame(feed)[0] is None
    captures.get.reset_mock()
    status = graph.configure(message | dict(programId="root", feeds={"still": "@camera:device"}))
    assert status["preparedId"] == ""
    assert status["programCameras"] == ["device"]
    captures.get.assert_called_once()
    assert graph.program_frame(feed)[0] is not None
    assert graph.program_frame(feed)[1] is None
    runtime.lib.obs_source_dec_showing.assert_any_call(camera._ptr)
    graph.remove(feed)
    message["document"]["transition"] = dict(kind="dissolve", duration=200)
    assert graph.configure(message)["outgoingIds"] == ["root"]
    captures.retain.assert_called_with({id(camera)})
    retire.reset_mock()
    clock.return_value = 2.0
    runtime.ob.add_main_render_callback.call_args.args[0](1920, 1080)
    retire.assert_called_once()
    graph.retire_captures()
    captures.retain.assert_called_with(set())
    graph.shutdown()


def test_preview_only_publishes_the_requested_feed_even_during_decoder_replacement():
    runtime = _runtime()
    graph = Graph(runtime)
    graph.attach(Mock(width=640, height=480))
    graph.route(False)
    feed = graph.add(160, 90, pytest.fail, feed="tile")
    blank = graph.program_frame(feed)
    assert blank[0] is None and blank[1] is not None
    message = _message(_LAYER)
    message["document"]["transition"] = dict(kind="dissolve", duration=500)
    graph.configure(message)
    assert graph.program_frame(feed) == blank
    graph.configure(message | dict(feeds={"tile": "inner"}))
    assert graph.program_frame(feed)[0] is not None
    graph.close()
    graph.configure(message | dict(feeds={"tile": "root"}))
    assert graph.program_frame(feed)[0] is None and graph.program_frame(feed)[1] is not None
    graph.attach(Mock(width=640, height=480))
    assert graph.program_frame(feed)[0] is not None
    graph.configure(message | dict(feeds={"other": "root"}))
    assert graph.program_frame(feed) == blank
    runtime.ob.Transition.create.assert_not_called()
    graph.remove(feed)
    graph.shutdown()


def test_rejected_preparation_does_not_acknowledge_or_replace_program():
    runtime = _runtime()
    graph = Graph(runtime)
    graph._captures = captures = Mock()
    captures.get.side_effect = RuntimeError("secret")
    message: dict = _message(_CAMERA, editor="", live="") | dict(programId="inner")
    graph.configure(message)
    status = graph.configure(message | dict(prepareId="root"))
    assert not status["preparedId"] and status["errors"]
    assert status["programId"] == "inner"
    runtime.lib.obs_set_output_source.assert_called_once()
    graph.shutdown()


def test_feed_does_not_publish_a_placeholder_before_the_first_camera_frame(monkeypatch):
    runtime = _runtime()
    runtime.ffi.cast.return_value = 1
    publisher = Mock()
    monkeypatch.setattr("solin.core.media.sidecar.surface._Publisher", lambda *_: publisher)
    graph = Graph(runtime)
    graph._captures = captures = Mock()
    camera = captures.get.return_value
    camera.width, camera.height = 0, 0
    captures.issue.return_value = None
    surface = Surface(runtime, graph, "endpoint", 160, 90, pytest.fail, feed="still")
    render = runtime.ob.add_main_render_callback.call_args.args[0]
    render(1920, 1080)
    message = _message(_LAYER, editor="", live="")
    graph.configure(message | dict(feeds={"still": "@camera:missing"}))
    render(1920, 1080)
    graph.configure(message | dict(feeds={"still": "@camera:device"}))
    render(1920, 1080)
    camera.width = 640
    render(1920, 1080)
    publisher.publish.assert_not_called()
    camera.height = 480
    captures.issue.return_value = "camera_no_frames"
    render(1920, 1080)
    publisher.publish.assert_not_called()
    captures.issue.return_value = None
    render(1920, 1080)
    publisher.publish.assert_called_once()
    runtime.lib.obs_source_video_render.assert_called_once()
    graph.configure(message)
    render(1920, 1080)
    render(1920, 1080)
    assert publisher.publish.call_count == 2
    runtime.lib.obs_source_video_render.assert_called_once()
    surface.close()
    graph.shutdown()


def test_rendering_follows_actual_content_including_outgoing_program(monkeypatch):
    clock = _transition_clock(monkeypatch)
    runtime = _runtime()
    graph = Graph(runtime)
    graph.attach(Mock(width=64, height=48))
    graph.route(False)
    feed = graph.add(160, 90, pytest.fail, feed="tile")
    assert not graph.rendering
    message: dict = _message(editor="", live="") | dict(programId="inner")
    message["document"]["transition"] = dict(kind="dissolve", duration=200)
    graph.configure(message)
    assert graph.rendering
    graph.configure(message | dict(programId="root"))
    assert graph.rendering
    clock.return_value = 2.0
    runtime.ob.add_main_render_callback.call_args.args[0](1920, 1080)
    assert not graph.rendering
    graph.configure(message | dict(programId="", feeds={"tile": "inner"}))
    assert graph.rendering
    graph.remove(feed)
    assert not graph.rendering
    graph.close()
    graph.shutdown()


def test_transition_finishing_during_camera_retirement_signals_the_committed_serial(monkeypatch):
    clock = _transition_clock(monkeypatch)
    runtime = _runtime()
    graph = Graph(runtime)
    replies: SimpleQueue[SceneReply] = SimpleQueue()
    commands = SceneCommands(graph, replies.put)
    graph._captures = captures = Mock()
    message: dict = _message(_LAYER, editor="", live="") | dict(type="scenes", programId="inner", serial=1)
    message["document"]["transition"] = dict(kind="dissolve", duration=100)
    try:
        commands.submit(message)
        assert replies.get(timeout=3).message["programId"] == "inner"

        def finish(_borrowed):
            clock.return_value = 2.0
            runtime.ob.add_main_render_callback.call_args.args[0](1920, 1080)

        captures.retain.side_effect = finish
        commands.submit(message | dict(serial=2, programId="root"))
        result = replies.get(timeout=3).message
        assert result["type"] == "scene_result" and result["serial"] == 2
        if result["outgoingIds"]:
            event = replies.get(timeout=3).message
            assert event["type"] == "scene_status" and event["serial"] == 2
        assert not graph.status()["outgoingIds"]
    finally:
        commands.close()
        graph.shutdown()


def test_binding_a_feed_during_seek_keeps_the_program_picture():
    runtime = _runtime()
    graph = Graph(runtime)
    graph.attach(Mock(width=160, height=90))
    graph.route(False)
    message = _message(_LAYER, editor="", live="") | dict(programId="root", feeds={"tile": "inner"})
    graph.configure(message)
    graph.close()
    tile = graph.add(160, 90, pytest.fail, feed="tile")
    runtime.lib.obs_set_output_source.assert_called_once()
    assert graph.program_frame(tile)[0] is None
    graph.attach(Mock(width=160, height=90))
    assert graph.program_frame(tile)[0] is not None
    assert runtime.lib.obs_set_output_source.call_count == 2
    graph.remove(tile)
    graph.close()
    graph.shutdown()


def test_failed_program_start_releases_callback_and_leaves_projection_unchanged():
    runtime = _runtime()
    graph = Graph(runtime)
    output = graph.add(160, 90, pytest.fail, audience=True)
    message = _message(_LAYER, editor="")
    graph.configure(message)
    before = graph.program_frame(output)
    runtime.ob.Scene.create_private.side_effect = RuntimeError
    with pytest.raises(RuntimeError):
        graph.configure(message | dict(programId="inner"))
    assert not graph.status()["programId"]
    assert graph.program_frame(output) == before
    runtime.lib.obs_set_output_source.assert_not_called()
    runtime.ob.remove_main_render_callback.assert_called_once()
    graph.remove(output)
    graph.shutdown()


@pytest.mark.parametrize("program", ["", "inner"])
def test_preparation_waits_for_camera_dimensions_and_health_without_preview(program):
    runtime = _runtime()
    graph = Graph(runtime)
    graph._captures = captures = Mock()
    source = captures.get.return_value
    source.width, source.height = 0, 0
    captures.issue.return_value = None
    message: dict = _message(_CAMERA, editor="", live="") | dict(programId=program, prepareId="root")
    message["document"]["scenes"][1]["layers"] = []
    status = graph.configure(message)
    assert not status["preparedId"] and not status["errors"]
    render = runtime.ob.add_main_render_callback.call_args.args[0]
    graph.on_sizes_changed = notify = Mock()
    render(1920, 1080)
    notify.assert_not_called()
    # Captures owns the visible-frame timeout and its recovery.
    captures.issue.return_value = "camera_no_frames"
    render(1920, 1080)
    notify.assert_called_once()
    assert graph.status()["errors"] and not graph.status()["preparedId"]
    source.width, source.height = 640, 480
    captures.issue.return_value = None
    render(1920, 1080)
    render(1920, 1080)
    assert notify.call_count == 2
    assert graph.status()["preparedId"] == "root"
    assert graph.status()["programId"] == program
    source.width = 0
    render(1920, 1080)
    assert notify.call_count == 3
    assert not graph.status()["preparedId"]
    graph.configure(message | dict(prepareId=""))
    captures.retain.assert_called_with(set())
    graph.shutdown()
    runtime.ob.remove_main_render_callback.assert_called_once()


def test_only_thumbnail_targets_skip_render_and_publication_on_the_shared_clock(monkeypatch):
    runtime = _runtime()
    runtime.ffi.cast.return_value = 1
    thumbnails = ("@feed:thumbnail:a", "@feed:thumbnail:b")
    feeds = dict.fromkeys((*thumbnails, "@feed:detail", "@feed:window"), "root")
    publishers = {name: Mock() for name in (*feeds, "player", "audience", "editor")}
    monkeypatch.setattr("solin.core.media.sidecar.surface._Publisher", lambda name, *_: publishers[name])
    graph = Graph(runtime)
    graph.attach(Mock(width=640, height=480))
    graph.route(False)
    graph.configure(_message(_LAYER) | dict(feeds=feeds))
    with ExitStack() as stack:
        stack.callback(graph.shutdown)
        stack.callback(graph.close)
        renders = []
        for name in publishers:
            surface = Surface(
                runtime,
                graph,
                name,
                160,
                90,
                pytest.fail,
                feed=name if name in feeds else "",
                audience=name == "audience",
                editor=name == "editor",
            )
            stack.callback(surface.close)
            renders.append(runtime.ob.add_main_render_callback.call_args.args[0])
        for frame in range(CANVAS_FPS):
            runtime.lib.obs_get_video_frame_time.return_value = frame * 1_000_000_000 // CANVAS_FPS
            for render in renders:
                render(1920, 1080)

        published = {name: output.publish.call_count for name, output in publishers.items()}
        assert all(published[name] <= CANVAS_FPS // 2 for name in thumbnails)
        assert all(published[name] == CANVAS_FPS for name in publishers.keys() - set(thumbnails))
        assert runtime.lib.gs_texrender_begin.call_count == sum(published.values())
        assert runtime.lib.obs_source_video_render.call_count == sum(published.values())


def test_thumbnail_samples_each_phase_of_slower_async_inputs():
    # OBS discards an unrendered async frame at the next tick. A fixed divisor
    # can miss every frame of a camera when only its thumbnail is showing.
    runtime = _runtime()
    graph = Graph(runtime)
    target = "@feed:thumbnail:tile"
    view = graph.add(160, 90, pytest.fail, feed=target)
    try:
        graph.replace_idle(Mock(width=160, height=90), static=False)
        graph.configure(_message(_LAYER, editor="", live="") | dict(feeds={target: "root"}))
        sampled = []
        for tick in range(3 * CANVAS_FPS):
            now = 1_000_000_000 + tick * 1_000_000_000 // CANVAS_FPS
            runtime.lib.obs_get_video_frame_time.return_value = now
            if graph.program_frame(view)[0] is not None:
                sampled.append(tick)
        for fps in (15, 10, 6, 5):
            period = CANVAS_FPS // fps
            assert {tick % period for tick in sampled} == set(range(period))
    finally:
        graph.remove(view)
        graph.shutdown()


def test_thumbnail_cadence_follows_the_current_picture_without_catch_up():
    runtime = _runtime()
    graph = Graph(runtime)
    target = "@feed:thumbnail:tile"
    view = graph.add(160, 90, pytest.fail, feed=target)
    content = Mock(width=0, height=0)
    graph.replace_idle(content, static=False)
    message = _message(_LAYER, editor="", live="")
    mapped = message | dict(feeds={target: "root"})

    def frame(ms: int):
        runtime.lib.obs_get_video_frame_time.return_value = 1_000_000_000 + ms * 1_000_000
        return graph.program_frame(view)

    try:
        blank = frame(0)
        graph.configure(mapped)
        assert frame(1) == blank
        content.width, content.height = 160, 90
        first, _ = frame(2)
        assert first is not None
        graph.configure(mapped)
        assert frame(51) == (None, None)
        assert frame(52)[0] is first
        assert frame(500)[0] is first
        assert frame(501) == (None, None)
        graph.configure(message | dict(feeds={target: "inner"}))
        replacement, _ = frame(502)
        assert replacement is not None and replacement is not first
        graph.configure(message)
        assert frame(503) == blank
    finally:
        graph.remove(view)
        graph.shutdown()


def test_empty_scene_feed_publishes_one_black_frame_even_with_foreground_playback(monkeypatch):
    runtime = _runtime()
    runtime.ffi.cast.return_value = 1
    publisher = Mock()
    monkeypatch.setattr("solin.core.media.sidecar.surface._Publisher", lambda *_: publisher)
    graph = Graph(runtime)
    graph.attach(Mock(width=160, height=90))
    graph.route(False)
    surface = Surface(runtime, graph, "endpoint", 160, 90, pytest.fail, feed="tile")
    render = runtime.ob.add_main_render_callback.call_args.args[0]
    render(1920, 1080)
    publisher.publish.assert_not_called()
    graph.configure(_message(editor="", live="") | dict(feeds={"tile": "root"}))
    render(1920, 1080)
    render(1920, 1080)
    publisher.publish.assert_called_once()
    runtime.lib.gs_clear.assert_called_once()
    runtime.lib.obs_source_video_render.assert_not_called()
    surface.close()
    graph.close()
    graph.shutdown()


def test_pending_take_holds_program_through_visual_change_without_freezing_projection():
    runtime = _runtime()
    graph = Graph(runtime)
    graph.replace_idle(Mock(width=32, height=24), static=True)
    output = graph.add(160, 90, pytest.fail, audience=True)
    message = _message(_LAYER, editor="") | dict(programId="inner")
    graph.configure(message)
    before = graph.program_frame(output)
    graph.configure(message | dict(prepareId="root"))
    graph.attach(Mock(width=64, height=48))
    graph.route(False)
    assert graph.program_frame(output) != before
    runtime.lib.obs_set_output_source.assert_called_once()
    assert graph.idle_live
    graph.configure(message | dict(programId="root"))
    assert not graph.idle_live
    graph.remove(output)
    graph.close()
    graph.shutdown()


def test_scene_reply_tracks_visible_projection_across_route_wait_and_window_changes():
    graph = Graph(_runtime())
    replies: SimpleQueue[SceneReply] = SimpleQueue()
    commands = SceneCommands(graph, replies.put)
    initial = _message(_LAYER, editor="") | dict(type="scenes", serial=1)
    pending = initial | dict(liveId="inner", serial=2, visualRoute=True)
    try:
        commands.submit(initial)
        assert replies.get(timeout=3).message["liveId"] == "root"
        first = graph.add(160, 90, pytest.fail, audience=True)
        commands.submit(pending)
        result = replies.get(timeout=3).message
        assert result["type"] == "scene_result" and result["liveId"] == "root"
        second = graph.add(160, 90, pytest.fail, audience=True)
        assert graph.status()["liveId"] == "root"
        graph.remove(first)
        assert graph.status()["liveId"] == ""
        graph.remove(second)
        assert graph.status()["liveId"] == "inner"
        output = graph.add(160, 90, pytest.fail, audience=True)
        assert graph.status()["liveId"] == ""
        graph.attach(Mock(width=160, height=90))
        graph.route(False)
        assert graph.status()["liveId"] == "inner"
        graph.remove(output)
    finally:
        commands.close()
        graph.close()
        graph.shutdown()


_GRID = ROOM_SCENE_PREFIX + "grid"
_MEDIA = ROOM_SCENE_PREFIX + "media"
_PIP = ROOM_SCENE_PREFIX + "pip"
_PARTICIPANTS = _LAYER | dict(id=_GRID, kind="participants", sourceId="participants")


def _room_message(*extra: dict, live: str = "root") -> dict:
    message: dict = _message(_LAYER, live=live, editor="") | dict(programId="inner", virtualCamera=False)
    nested = _NESTED | dict(id=_PIP, sourceId=_GRID, x=0.5, y=0.5, width=0.5, height=0.5)
    message["document"]["scenes"].extend(
        [
            dict(id=_GRID, layers=[_PARTICIPANTS, *extra], transition=None),
            dict(id=_MEDIA, layers=[_LAYER | dict(id=_MEDIA)], transition=None),
            dict(id=_PIP, layers=[_LAYER | dict(id=_PIP + "-content"), nested], transition=None),
        ]
    )
    return message


@pytest.mark.parametrize("slots", [(), (1, 1), (True,), (0,), (5,), (1, 2, 3, 4, 1)])
def test_private_session_requires_unique_valid_slots(slots):
    with pytest.raises(ValueError):
        RoomLayout("@room:part", slots)


@pytest.mark.parametrize("active", [False, True])
def test_participant_draft_only_moves_editor_and_local_cards_use_committed_geometry(active):
    runtime = _runtime()
    runtime.ob.TransformInfo.side_effect = lambda **fields: fields
    graph = Graph(runtime)
    captures = graph._captures = Mock()
    captures.get.return_value = Mock(width=640, height=360)
    captures.issue.return_value = None
    target = "@feed:thumbnail:local"
    message = _room_message() | dict(sceneId=_GRID, feeds={target: _PIP})
    if active:
        message.update(roomId="@room:session", roomSlots=[1])
    editor = graph.add(160, 90, pytest.fail, editor=True)
    card = graph.add(160, 90, pytest.fail, feed=target)
    runtime.lib.obs_get_video_frame_time.return_value = 1
    try:
        result = graph.configure(message)
        assert result["roomReady"] is active and result["sizes"][_GRID]["width"] > 0
        assert not result["programCameras"]
        assert bool(graph.program_frame(card)[0]) is active
        place = graph._outputs[editor].scene.root.items[0].item.set_transform
        nested = graph._outputs[card].scene.nested[_GRID].items[0].item.set_transform
        original, committed = place.call_args, nested.call_args
        graph.draft(_PARTICIPANTS | dict(width=0.5))
        assert place.call_args.args[0]["bounds"] == (80, 90)
        assert nested.call_args == committed
        graph.draft({})
        assert place.call_args == original and nested.call_args == committed
    finally:
        graph.remove(card)
        graph.remove(editor)
        graph.shutdown()


def test_remote_preview_rejects_private_targets_mismatched_keys_and_expired_subscriptions():
    runtime = _runtime()
    graph = Graph(runtime)
    graph._captures = captures = Mock()
    captures.get.return_value = Mock(width=320, height=180)
    captures.issue.return_value = None
    room = "@room:private"
    private = (room, _GRID, _PIP, _MEDIA, "@camera:" + room + ":1", "@program")
    feeds = {"@preview:" + key: key for key in (*private, "root", "missing")}
    feeds.update({"@preview:inner": _PIP, "@feed:raw": "@camera:" + room + ":1"})
    preview = _room_message() | dict(roomId=room, roomSlots=[1], feeds=feeds, previewToken="first")
    try:
        graph.configure(preview)
        assert graph.preview_subscription()["feeds"] == {"@preview:root": "root"}
        assert "@feed:raw" not in Selection(preview).feeds
        assert not graph.preview("first", "inner")
        assert all(graph.preview("first", key) is None for key in private)
        runtime.ob.render_source_to_bgra.assert_not_called()
        assert graph.preview("first", "root")
        graph.configure(preview | dict(previewToken="second"))
        assert graph.preview("first", "root") is None
        assert graph.preview("second", "root")
        graph.configure(preview | dict(previewToken="second", feeds={}))
        assert graph.preview("second", "root") is None
    finally:
        graph.shutdown()


@pytest.mark.parametrize(
    "layer",
    [
        _PARTICIPANTS,
        _NESTED | dict(sourceId=_PIP),
        _NESTED | dict(sourceId="@room:private"),
        _CAMERA | dict(sourceId="@room:private:1"),
    ],
)
def test_application_scene_cannot_reach_private_sources(layer):
    message: dict = _room_message() | dict(roomId="@room:private", roomSlots=[1])
    message["document"]["scenes"][0]["layers"] = [layer]
    with pytest.raises(ValueError):
        Selection(message)


def test_failed_or_spoofed_room_scene_switch_keeps_authorized_outputs():
    runtime = _runtime()
    graph = Graph(runtime)
    graph._captures = captures = Mock()
    captures.get.return_value = Mock(width=320, height=180)
    captures.issue.return_value = None
    room = "@room:private"
    preview = _room_message() | dict(roomId=room, roomSlots=[1, 2])
    take = preview | dict(liveId=_GRID, programId=_GRID)
    audience = graph.add(160, 90, pytest.fail, audience=True)
    try:
        graph.configure(preview)
        graph.configure(take)
        initial = graph.program_frame(audience)
        for change in (
            dict(roomSlots=[2, 1]),
            dict(profileId="other"),
            dict(roomId="@room:old"),
            dict(liveId=_MEDIA),
            dict(programId="inner"),
            dict(liveId=room, programId=room),
        ):
            with pytest.raises(ValueError):
                graph.configure(take | change)
            assert graph.program_frame(audience) == initial
        runtime.ob.Scene.create_private.side_effect = RuntimeError
        with pytest.raises(RuntimeError):
            graph.configure(take | dict(liveId=_PIP, programId=_PIP))
        assert graph.program_frame(audience) == initial
        assert graph.status()["programId"] == _GRID
    finally:
        graph.remove(audience)
        graph.shutdown()


def test_media_only_take_keeps_participants_optional_while_preparing_a_local_camera():
    runtime = _runtime()
    graph = Graph(runtime)
    graph._captures = captures = Mock()
    remote = Mock(width=320, height=180)
    local = Mock(width=0, height=0)
    captures.get.side_effect = lambda camera: remote if camera["kind"] == "participant" else local
    captures.issue.return_value = None
    captures.decoded.return_value = False
    preview = _room_message(_CAMERA, live="") | dict(roomId="@room:private", roomSlots=[3])
    media = preview | dict(programId=_MEDIA)
    try:
        assert graph.configure(preview)["roomReady"]
        status = graph.configure(media)
        assert status["roomReady"] and status["programId"] == _MEDIA
        assert not status["liveId"] and not status["programCameras"]
        captures.retain.assert_called_with({id(remote)})
        pending = graph.configure(media | dict(prepareId=_PIP))
        assert pending["roomReady"] and not pending["preparedId"]
        local.width, local.height = 640, 480
        render = runtime.ob.add_main_render_callback.call_args.args[0]
        render(1920, 1080)
        assert graph.routes()["preparedId"] == _PIP
        captures.issue.side_effect = lambda c: "camera_no_frames" if c["kind"] == "participant" else None
        render(1920, 1080)
        assert graph.routes()["roomReady"] and graph.routes()["preparedId"] == _PIP
    finally:
        graph.shutdown()


def test_room_preparation_holds_both_pictures_and_revocation_clears_them_during_seek():
    runtime = _runtime()
    graph = Graph(runtime)
    graph._captures = captures = Mock()
    captures.get.return_value = Mock(width=320, height=180)
    captures.issue.return_value = None
    audience = graph.add(160, 90, pytest.fail, audience=True)
    base = _room_message()
    preview = base | dict(roomId="@room:part", roomSlots=[1])
    try:
        graph.replace_idle(Mock(width=160, height=90), static=True)
        graph.configure(preview)
        original = graph.program_frame(audience)[0]
        graph.configure(preview | dict(prepareId=_PIP))
        graph.attach(Mock(width=160, height=90))
        graph.route(False)
        assert graph.program_frame(audience)[0] is original
        runtime.lib.obs_set_output_source.assert_called_once()
        graph.configure(preview | dict(programId=_PIP, liveId=_PIP))
        assert graph.program_frame(audience)[0] is not original
        graph.close()
        graph.configure(base)
        assert graph.program_frame(audience) == (None, audience)
        captures.retain.assert_called_with(set())
    finally:
        graph.remove(audience)
        graph.shutdown()


def test_late_room_commands_cannot_reopen_slots_or_overwrite_a_new_take():
    graph = Graph(_runtime())
    graph._captures = captures = Mock()
    captures.get.return_value = Mock(width=320, height=180)
    captures.issue.return_value = None
    replies: SimpleQueue[SceneReply] = SimpleQueue()
    commands = SceneCommands(graph, replies.put)
    base = _room_message() | dict(type="scenes")
    preview = base | dict(roomId="@room:private", roomSlots=[2])
    take = preview | dict(liveId=_GRID, programId=_GRID)

    def apply(message: dict, serial: int) -> dict:
        commands.submit(message | dict(serial=serial))
        return replies.get(timeout=3).message

    try:
        assert apply(preview, 1)["roomReady"]
        assert apply(take, 2)["programId"] == _GRID
        assert apply(take | dict(liveId=_MEDIA, programId=_MEDIA), 3)["programId"] == _MEDIA
        commands.submit(take | dict(serial=2))
        assert apply(dict(type="scene_draft", layer={}), 4)["programId"] == _MEDIA
        assert not apply(base, 5)["roomId"]
        captures.get.reset_mock()
        commands.submit(preview | dict(serial=1))
        assert not apply(dict(type="scene_draft", layer={}), 6)["roomId"]
        captures.get.assert_not_called()
    finally:
        commands.close()
        graph.shutdown()


def test_loss_during_transition_keeps_both_outputs_and_the_authorized_session():
    runtime = _runtime()
    graph = Graph(runtime)
    graph._captures = captures = Mock()
    captures.get.return_value = Mock(width=320, height=180)
    captures.issue.return_value = None
    preview: dict = _room_message() | dict(
        roomId="@room:private", roomSlots=[1], feeds={"@feed:m": "@program"}
    )
    preview["document"]["transition"] = dict(kind="dissolve", duration=500)
    take = preview | dict(liveId=_GRID, programId=_GRID)
    audience = graph.add(160, 90, pytest.fail, audience=True)
    monitor = graph.add(160, 90, pytest.fail, feed="@feed:m")
    try:
        graph.configure(preview)
        assert graph.configure(take)["outgoingIds"]
        captures.issue.return_value = "camera_no_frames"
        runtime.ob.add_main_render_callback.call_args.args[0](1920, 1080)
        assert graph.status()["roomReady"] and graph.status()["outgoingIds"]
        for view in (audience, monitor):
            assert graph.program_frame(view)[0] is not None
        captures.issue.return_value = None
        assert graph.configure(take)["roomReady"]
        assert graph.program_frame(audience)[0] is not None
    finally:
        graph.remove(monitor)
        graph.remove(audience)
        graph.shutdown()


@pytest.mark.parametrize("count", range(1, 5))
def test_room_layout_is_centered_disjoint_and_private(count: int) -> None:
    message = _message(_LAYER, editor="", live="")
    slots = tuple(range(1, count + 1))
    room = "@room:new"
    selection = Selection(
        message
        | dict(
            roomId=room,
            roomSlots=slots,
            feeds={"@feed:local": room, "@preview:" + room: room},
        )
    )
    assert not selection.program and not selection.live
    assert set(selection.feeds) == {"@feed:local"}
    assert [c["slot"] for c in selection.participants.values()] == list(slots)
    assert all(s["id"] != room for s in message["document"]["scenes"])
    assert selection.room
    tiles = selection.room.layers()
    assert len(tiles) == count
    for axis, extent in (("x", "width"), ("y", "height")):
        assert all(0 <= tile[axis] < tile[axis] + tile[extent] <= 1 for tile in tiles)
        assert min(tile[axis] for tile in tiles) + max(tile[axis] + tile[extent] for tile in tiles) == 1
    if count == 3:
        assert tiles[-1]["x"] + tiles[-1]["width"] / 2 == 0.5
    for index, tile in enumerate(tiles):
        assert tile["width"] == tile["height"] == (1 if count == 1 else 0.5)
        for other in tiles[:index]:
            assert (
                abs(tile["x"] - other["x"]) >= tile["width"] or abs(tile["y"] - other["y"]) >= tile["height"]
            )


@pytest.mark.parametrize("kind", ["dissolve", "fade_to_black", "merge", "cut"])
def test_room_take_and_return_use_output_transitions_only_while_authorized(monkeypatch, kind):
    clock = _transition_clock(monkeypatch)
    runtime = _runtime()
    graph = Graph(runtime)
    graph._captures = captures = Mock()
    captures.get.return_value = Mock(width=640, height=360)
    captures.issue.return_value = None
    captures.decoded.return_value = True
    room = "@room:group"
    base = _room_message()
    base["document"]["transition"] = dict(kind=kind, duration=0 if kind == "cut" else 700)
    base["document"]["scenes"][0]["transition"] = dict(kind="dissolve", duration=200)
    preview = base | dict(roomId=room, roomSlots=[1], feeds={"@feed:private": room})
    audience = graph.add(320, 180, pytest.fail, audience=True)
    second = graph.add(640, 360, pytest.fail, audience=True)
    private = graph.add(320, 180, pytest.fail, feed="@feed:private")
    try:
        graph.configure(base)
        original = graph.program_frame(audience)
        status = graph.configure(preview)
        assert status["roomReady"] and not status["outgoingIds"]
        assert graph.program_frame(audience) == original
        assert not status["projectionCameras"] and not status["programCameras"]
        picture = graph.program_frame(private)
        assert picture[0] is not None
        render = runtime.ob.add_main_render_callback.call_args.args[0]
        live = graph.configure(preview | dict(liveId=_GRID, programId=_GRID))
        assert live["outgoingIds"] == ([] if kind == "cut" else ["inner", "root"])
        if kind != "cut":
            # Merge dissolves when no inputs are shared.
            effect = "fade_to_color_transition" if kind == "fade_to_black" else "fade_transition"
            assert [c.args[0] for c in runtime.ob.Transition.create.call_args_list] == [effect] * 3
        clock.return_value += 0.5
        render(1920, 1080)
        graph.program_frame(audience)
        assert graph.status()["outgoingIds"] == live["outgoingIds"]
        clock.return_value += 0.3
        render(1920, 1080)
        graph.program_frame(audience)
        graph.program_frame(second)
        assert not graph.status()["outgoingIds"]

        restored = graph.configure(preview)
        assert (restored["liveId"], restored["programId"]) == ("root", "inner")
        assert restored["outgoingIds"] == [_GRID]
        assert graph.program_frame(private) == picture
        clock.return_value += 0.3
        graph.program_frame(audience)
        render(1920, 1080)
        assert graph.status()["projectionCameras"]
        graph.program_frame(second)
        assert not graph.status()["projectionCameras"]
        assert bool(graph.status()["programCameras"]) == (kind != "cut")
        clock.return_value += 0.5
        render(1920, 1080)
        assert not graph.status()["outgoingIds"]
        graph.configure(base)
        assert graph.program_frame(private)[0] is None
        captures.retain.assert_called_with(set())
    finally:
        graph.remove(private)
        graph.remove(second)
        graph.remove(audience)
        graph.shutdown()


def test_replacing_group_during_return_retires_both_outputs_before_rebinding_slots(monkeypatch):
    _transition_clock(monkeypatch)
    runtime = _runtime()
    graph = Graph(runtime)
    graph._captures = captures = Mock()
    captures.issue.return_value = None
    captures.decoded.return_value = True
    first = Mock(width=640, height=360)
    second = Mock(width=640, height=360)
    captures.get.return_value = first
    room = "@room:first"
    preview: dict = _room_message() | dict(roomId=room, roomSlots=[1], feeds={"@feed:monitor": "@program"})
    preview["document"]["transition"] = dict(kind="dissolve", duration=700)
    audience = graph.add(160, 90, pytest.fail, audience=True)
    monitor = graph.add(160, 90, pytest.fail, feed="@feed:monitor")
    try:
        graph.configure(preview)
        graph.configure(preview | dict(liveId=_GRID, programId=_GRID))
        assert graph.configure(preview)["outgoingIds"] == [_GRID]
        fading = graph.program_frame(monitor)[0]

        def bind(camera):
            captures.retain.assert_called_with(set())
            assert not graph.status()["outgoingIds"]
            assert graph.program_frame(monitor)[0] is not fading
            return second

        captures.get.side_effect = bind
        status = graph.configure(preview | dict(roomId="@room:second"))
        assert status["roomReady"] and not status["outgoingIds"]
        assert not status["projectionCameras"] and not status["programCameras"]
        captures.retain.assert_called_with({id(second)})
    finally:
        graph.remove(monitor)
        graph.remove(audience)
        graph.shutdown()


def test_room_readiness_ignores_participant_health_and_cuts_away_on_release():
    runtime = _runtime()
    graph = Graph(runtime)
    graph._captures = captures = Mock()
    captures.issue.return_value = None
    captures.get.return_value = Mock(width=640, height=360)
    captures.decoded.side_effect = lambda camera: camera["slot"] != 1
    room = "@room:group"
    base = _room_message(_CAMERA | dict(id=ROOM_SCENE_PREFIX + "camera"), live="inner")
    base["document"]["transition"] = dict(kind="dissolve", duration=350)
    preview = base | dict(roomId=room, roomSlots=[4, 1, 2])
    output = graph.add(320, 180, pytest.fail, audience=True)
    try:
        status = graph.configure(preview)
        assert status["roomReady"] and not status["virtualCamera"]
        assert status["programId"] == status["liveId"] == "inner"
        render = runtime.ob.add_main_render_callback.call_args.args[0]
        graph.on_sizes_changed = notify = Mock()
        captures.decoded.side_effect = lambda camera: camera["kind"] == "participant"
        render(1920, 1080)
        render(1920, 1080)
        notify.assert_not_called()
        assert graph.status()["roomReady"]
        live = graph.configure(preview | dict(liveId=_GRID, programId=_GRID))
        assert live["liveId"] == live["programId"] == _GRID
        assert len(live["programCameras"]) == 4 and "device" in live["projectionCameras"]
        captures.issue.return_value = "camera_no_frames"
        render(1920, 1080)
        assert graph.status()["roomReady"]
        restored = graph.configure(base | dict(visualRoute=True, programVisual=True))
        assert restored["liveId"] == restored["programId"] == "inner"
        assert not restored["outgoingIds"] and not restored["programCameras"]
        captures.retain.assert_called_with(set())
    finally:
        graph.remove(output)
        graph.shutdown()


def test_program_monitor_uses_final_channel_during_transition_and_releases_it(monkeypatch):
    clock = _transition_clock(monkeypatch)
    runtime = _runtime()
    graph = Graph(runtime)
    monitor = graph.add(320, 180, pytest.fail, feed="@feed:monitor")
    message: dict = _message(_LAYER, editor="", live="") | dict(
        programId="root", feeds={"@feed:monitor": "@program"}
    )
    message["document"]["transition"] = dict(kind="dissolve", duration=350)
    try:
        graph.configure(message)
        initial, _ = graph.program_frame(monitor)
        assert initial
        status = graph.configure(message | dict(programId="inner"))
        assert status["outgoingIds"] == ["root"]
        transition, _ = graph.program_frame(monitor)
        assert transition and transition is not initial
        destination, effect = graph._monitors[monitor]
        assert effect._item.source._ptr == runtime.lib.obs_set_output_source.call_args.args[1]
        clock.return_value += 1
        runtime.ob.add_main_render_callback.call_args.args[0](1920, 1080)
        assert graph.program_frame(monitor)[0] is destination.source
        assert destination._item.source._ptr == runtime.lib.obs_set_output_source.call_args.args[1]
        assert effect.source is None
        graph.configure(message | dict(programId=""))
        assert graph.program_frame(monitor)[0] is None
        assert destination.source is None
    finally:
        graph.remove(monitor)
        graph.shutdown()


@pytest.mark.parametrize("returning", [False, True])
def test_room_cannot_bypass_preview_and_failed_restore_never_republishes_participants(returning):
    runtime = _runtime()
    graph = Graph(runtime)
    graph._captures = captures = Mock()
    captures.get.return_value = Mock(width=640, height=360)
    captures.issue.return_value = None
    room = "@room:temporary"
    base = _room_message()
    preview = base | dict(roomId=room, roomSlots=[1])
    take = preview | dict(liveId=_GRID, programId=_GRID)
    audience = graph.add(320, 180, pytest.fail, audience=True)
    try:
        with pytest.raises(ValueError):
            graph.configure(take)
        graph.configure(preview)
        graph.configure(take)
        runtime.ob.Scene.create_private.side_effect = RuntimeError
        with pytest.raises(RuntimeError):
            graph.configure(preview if returning else base)
        assert not graph.status()["programId"] and not graph.status()["liveId"]
        assert graph.program_frame(audience)[0] is None
        captures.close.assert_called_once()
    finally:
        graph.remove(audience)
        graph.shutdown()


@pytest.mark.parametrize("mode", ["off", "pending", "failed"])
def test_private_grid_is_deliverable_before_video_and_take_preserves_its_feed(mode):
    runtime = _runtime()
    graph = Graph(runtime)
    graph._captures = captures = Mock()
    captures.get.return_value = Mock(width=0, height=0)
    captures.issue.return_value = None
    captures.decoded.return_value = False
    if mode == "failed":
        captures.get.side_effect = RuntimeError("private endpoint")
    room = "@room:pending"
    feeds = {"@feed:private": room, "@feed:thumbnail:card": _PIP}
    preview = _room_message() | dict(
        roomId=room,
        roomSlots=[4, 2],
        roomVideoSlots=[] if mode == "off" else [2],
        feeds=feeds,
        prepareId=_PIP,
    )
    runtime.lib.obs_get_video_frame_time.return_value = 1
    with ExitStack() as stack:
        stack.callback(graph.shutdown)
        private, card = (graph.add(160, 90, pytest.fail, feed=name) for name in feeds)
        stack.callback(graph.remove, private)
        stack.callback(graph.remove, card)
        status = graph.configure(preview)
        assert status["roomReady"] and status["preparedId"] == _PIP
        assert not status["errors"] and not status["failedSceneIds"]
        frame = graph.program_frame(private)[0]
        assert frame is not None and graph.program_frame(card)[0] is not None
        assert graph.configure(preview | dict(prepareId="", liveId=_PIP, programId=_PIP))["roomReady"]
        assert graph.program_frame(private)[0] is frame
        if mode == "off":
            captures.get.assert_not_called()


@pytest.mark.parametrize(
    "fields",
    [
        dict(roomVideoSlots=[True]),
        dict(roomVideoSlots=[2, 2]),
        dict(roomVideoSlots=[1]),
        dict(roomVideoSlots=None),
        dict(roomVideoGenerations={"1": 3}),
        dict(roomVideoGenerations={"2": True}),
        dict(roomVideoGenerations={"2": -1}),
    ],
)
def test_private_video_permissions_require_unique_bound_slots_and_valid_generations(fields):
    with pytest.raises(ValueError):
        Selection(_room_message() | dict(roomId="@room:private", roomSlots=[2, 3]) | fields)


@pytest.mark.parametrize("target", [_PIP, ROOM_SCENE_PREFIX + "missing"])
@pytest.mark.parametrize("departure", [False, True])
def test_failed_scene_switch_and_camera_reconcile_cannot_restore_a_withdrawn_grant(target, departure):
    runtime = _runtime()
    graph = Graph(runtime)
    graph._captures = captures = Mock()
    captures.issue.return_value = None
    captures.get.return_value = Mock(width=640, height=360)
    preview = _room_message() | dict(roomId="@room:private", roomSlots=[1, 2])
    take = preview | dict(liveId=_GRID, programId=_GRID)
    try:
        graph.configure(preview)
        graph.configure(take)
        captures.get.reset_mock()
        with (
            pytest.raises(RuntimeError if target == _PIP else ValueError),
            patch.object(runtime.ob.Scene, "create_private", side_effect=RuntimeError),
        ):
            change = dict(roomSlots=[2]) if departure else dict(roomVideoSlots=[2])
            graph.configure(take | change | dict(liveId=target, programId=target))
        status = graph.reconcile()
        assert status["programId"] == _GRID
        if departure:
            assert status["programCameras"] == ["@room:private:2"]
            with pytest.raises(ValueError):
                graph.configure(take)
        retired = captures.release_participants.call_args.args[0]
        assert [camera["slot"] for camera in retired] == [1]
        captures.get.assert_not_called()
    finally:
        graph.shutdown()
