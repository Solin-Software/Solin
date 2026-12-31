"""Remote operations over real scene storage and a disposable desktop session."""

import asyncio
import os
from contextlib import closing
from pathlib import Path
from queue import SimpleQueue
from unittest.mock import Mock
from uuid import uuid4

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QObject, Qt, QUrl
from PySide6.QtGui import QGuiApplication, QImage

from solin.core.media import microphone
from solin.core.media.engine import PlaybackEngine
from solin.core.media.paths import runtime_root
from solin.core.media.sidecar.scene_previews import PREFIX, SIZE, STRIDE, PreviewSampler
from solin.core.remote_control.features import MediaRemoteFeatureFlags
from solin.core.remote_control.media.contracts import CommandErrorCode
from solin.core.remote_control.media.scene_previews import PreviewProfile, ScenePreviewDemand
from solin.core.remote_control.media.scenes import parse_scene_command
from solin.features.profiles.repository import ProfileRepository
from solin.features.remote.scenes import RemoteScenesAdapter
from solin.features.remote.scenes_previews import _encode
from solin.features.scenes import recording_files
from solin.features.scenes.commands import fresh
from solin.features.scenes.presenter import Scenes, render_document
from tests.support.playback import Transport
from tests.support.qt import dispose
from tests.support.signals import wait_for_signal, wait_until


@pytest.fixture
def owner():
    app = QGuiApplication.instance() or QGuiApplication([])
    root = QObject(app)
    try:
        yield root
    finally:
        dispose(root)


@pytest.fixture
def workspace(owner, tmp_path):
    path = tmp_path / "profile.sqlite"
    with closing(ProfileRepository(path)) as profiles:
        profile = profiles.create("Test")
    engine = Transport(owner)
    player = Mock(projecting=False, epoch=1, visual_state=False, engine=engine)
    scenes = Scenes(path, profile, player, owner)
    try:
        yield scenes, engine
    finally:
        scenes.shutdown()


@pytest.fixture
def remote(owner, workspace):
    scenes, engine = workspace
    adapter = RemoteScenesAdapter(
        Mock(scenes=scenes), owner, flags=MediaRemoteFeatureFlags(scene_previews=False)
    )
    try:
        adapter.set_active(True)
        scenes.start("Default", "Media", "Camera")
        assert wait_until(
            adapter.snapshot_updated, lambda: adapter.operations.state.snapshot().engine_status == "ready"
        )
        yield adapter, scenes, engine
    finally:
        adapter.shutdown()


def _send(adapter, action, *, snapshot=None, authorized=True, **fields):
    operations = adapter.operations
    state = snapshot or operations.state.snapshot()
    command = parse_scene_command(
        dict(
            commandId=str(uuid4()), contextId=state.context_id, revision=state.revision, type=action, **fields
        )
    )

    async def dispatch():
        # Run the queued Qt delivery after the bridge has registered its waiter.
        asyncio.get_running_loop().call_soon(QCoreApplication.sendPostedEvents, None, QEvent.Type.MetaCall)
        return await operations.execute(command, lambda: authorized)

    result = asyncio.run(dispatch())
    return result.code if result else None


def test_disabled_scenes_do_not_load_the_workspace(owner, workspace):
    scenes, engine = workspace
    adapter = RemoteScenesAdapter(
        Mock(scenes=scenes), owner, flags=MediaRemoteFeatureFlags(allow_scenes=False)
    )
    try:
        scenes.start("Default", "Media", "Camera")
        adapter.set_active(True)
        assert adapter.operations.previews is None
        assert not scenes.ready and not scenes.busy and not adapter.running and not engine.commands
        assert _send(adapter, "set_virtual_camera", enabled=True) is CommandErrorCode.UNAVAILABLE
    finally:
        adapter.shutdown()


def test_remote_snapshot_excludes_window_layer_and_target_metadata(remote):
    adapter, scenes, _ = remote
    settings: dict = dict(
        platform="windows",
        target="private:Editor:editor.exe",
        label="private title",
        priority="title",
        method="auto",
        cursor=False,
        clientArea=True,
    )
    scenes.execute(
        "addLayer", dict(sceneId=scenes.sceneId, kind="window", name="private layer", window=settings)
    )
    wait_for_signal(scenes.saved)
    layer = next(
        layer for scene in scenes.document["scenes"] for layer in scene["layers"] if layer["kind"] == "window"
    )
    # Reopening the remote publishes the committed document synchronously.
    adapter.set_active(False)
    adapter.set_active(True)
    payload = adapter.operations.state.snapshot().to_dict()
    assert payload["scenes"]
    assert all(
        value not in str(payload)
        for value in (layer["id"], layer["name"], settings["target"], settings["label"])
    )


def test_takes_are_independent_and_old_collection_commands_expire(remote):
    adapter, scenes, engine = remote
    initial = adapter.operations.state.snapshot()
    assert not initial.preview_enabled and adapter.operations.previews is None
    assert not scenes.needs_idle and not engine.commands
    target = initial.virtual_camera.output.desired_scene_id
    assert target and target != initial.projection.desired_scene_id
    assert _send(adapter, "select_scene", sceneId=target, output="virtual_camera") is CommandErrorCode.BLOCKED
    assert _send(adapter, "select_scene", sceneId="gone", output="projection") is CommandErrorCode.NOT_FOUND
    assert _send(adapter, "select_scene", sceneId=target, output="projection") is None
    assert wait_until(
        adapter.snapshot_updated,
        lambda: adapter.operations.state.snapshot().projection.desired_scene_id == target,
    )
    assert scenes.desiredProgram == target and scenes.sceneId != target and not engine.commands
    scenes.execute("createCollection", dict(name="Other"))
    wait_for_signal(scenes.saved)
    other = next(
        row["id"] for row in scenes.document["collections"] if row["id"] != scenes.document["collectionId"]
    )
    scenes.execute("activateCollection", dict(id=other))
    wait_for_signal(scenes.saved)
    assert (
        _send(adapter, "select_scene", snapshot=initial, sceneId=target, output="projection")
        is CommandErrorCode.SCENES_STALE
    )
    assert adapter.operations.state.snapshot().context_id != initial.context_id
    scenes.freeze(True)
    assert _send(adapter, "set_virtual_camera", enabled=True) is CommandErrorCode.SCENES_STALE
    assert _send(adapter, "set_virtual_camera", enabled=True) is CommandErrorCode.BLOCKED
    adapter.stop()
    assert _send(adapter, "set_virtual_camera", enabled=True) is CommandErrorCode.UNAVAILABLE


@pytest.fixture
def program(remote, tmp_path):
    adapter, scenes, engine = remote
    state = adapter.operations.state
    recorder = scenes.recorder
    assert wait_until(recorder.changed, lambda: recorder.editable)
    silent = dict(mode="none", device_id="", display_name="")
    recorder.save(360, QUrl.fromLocalFile(str(tmp_path)), recorder.config["microphone"], silent)
    wait_for_signal(recorder.tasks.idle)
    assert _send(adapter, "start_recording") is CommandErrorCode.BLOCKED
    assert (
        _send(adapter, "set_virtual_camera", enabled=True, authorized=False) is CommandErrorCode.UNAVAILABLE
    )
    assert not scenes.programEnabled
    assert _send(adapter, "set_virtual_camera", enabled=True) is None
    wait_for_signal(scenes.saved)
    engine.sceneEvent.emit(
        dict(type="scene_result", serial=engine.commands[-1]["serial"], programId=scenes.desiredProgram)
    )
    engine.sceneEvent.emit(dict(type="program_status", state="ready", error=""))
    assert wait_until(adapter.snapshot_updated, lambda: state.snapshot().recording.can_start)
    return adapter, scenes, engine


def test_cancel_pending_microphone_permission_ignores_late_grant(program, monkeypatch):
    adapter, scenes, engine = program
    app = Mock()
    app.checkPermission.return_value = Qt.PermissionStatus.Undetermined
    monkeypatch.setattr(microphone, "sys", Mock(platform="darwin"))
    monkeypatch.setattr(microphone, "QCoreApplication", Mock(instance=lambda: app))
    assert _send(adapter, "start_recording") is None
    state = adapter.operations.state
    waiting = state.snapshot()
    assert waiting.recording.can_stop and waiting.recording.status == "starting"
    assert _send(adapter, "stop_recording") is None
    assert not scenes.recorder.busy
    permission = Mock()
    permission.status.return_value = Qt.PermissionStatus.Granted
    app.requestPermission.call_args.args[-1](permission)
    assert not scenes.recorder.busy and not scenes.recorder.tasks.running
    assert all(c["action"] != "recording" for c in engine.commands)


@pytest.mark.parametrize("disable", [True, False])
def test_program_disable_requires_confirmation_and_finalization(program, tmp_path, disable, monkeypatch):
    # Isolate admission from the host's disk budget while keeping the real file journal.
    storage = Mock()
    storage.disk_usage.return_value.free = 1024**3
    monkeypatch.setattr(recording_files, "shutil", storage)
    adapter, scenes, engine = program
    state = adapter.operations.state
    recorder = scenes.recorder
    silent = dict(mode="none", device_id="", display_name="")
    recorder.save(360, QUrl.fromLocalFile(str(tmp_path)), silent, silent)
    wait_for_signal(recorder.tasks.idle)
    assert wait_until(adapter.snapshot_updated, lambda: state.snapshot().recording.can_start)
    assert _send(adapter, "start_recording") is None
    assert state.snapshot().recording.status == "starting"
    assert _send(adapter, "set_virtual_camera", enabled=False, confirmStop=True) is CommandErrorCode.BLOCKED
    assert wait_until(recorder.tasks.idle, lambda: not recorder.tasks.running)
    start = engine.commands[-1]
    assert start.get("operation") == "start", recorder.error
    Path(start["path"]).write_bytes(b"fake capture")
    engine.sceneEvent.emit(dict(type="recording", token=start["token"], operation="start", error=""))
    assert wait_until(adapter.snapshot_updated, lambda: state.snapshot().recording.can_stop)
    live = state.snapshot()
    assert live.recording.started_at_epoch_ms and live.recording.started_at_monotonic
    assert str(tmp_path) not in str(live.to_dict())
    assert _send(adapter, "set_virtual_camera", enabled=False) is CommandErrorCode.BLOCKED
    if disable:
        assert _send(adapter, "set_virtual_camera", enabled=False, confirmStop=True) is None
    else:
        assert _send(adapter, "stop_recording") is None
    assert engine.commands[-1]["operation"] == "stop" and scenes.programEnabled
    assert (
        _send(adapter, "set_virtual_camera", enabled=False, confirmStop=True, snapshot=live)
        is CommandErrorCode.SCENES_STALE
    )
    engine.sceneEvent.emit(dict(type="recording", token=start["token"], operation="stop", error=""))
    assert wait_until(
        adapter.snapshot_updated,
        lambda: (
            state.snapshot().recording.status == "idle" and state.snapshot().virtual_camera.enabled != disable
        ),
    )
    assert not recorder.busy and Path(recorder.path).is_file()


def test_sampler_rotates_demand_and_releases_slots():
    samples = SimpleQueue()
    ids = tuple(f"s{i}" for i in range(18))
    color = bytes((10, 20, 230, 255))
    pixels = (color * SIZE[0] + bytes(16)) * SIZE[1]

    def render(token, key):
        return None if key == ids[0] else (pixels, STRIDE + 16)

    sampler = PreviewSampler(render, samples.put)
    try:
        sampler.configure(dict(previewToken="generation", feeds={PREFIX + key: key for key in ids}))
        demand = ScenePreviewDemand(variants=tuple((key, PreviewProfile.LAN) for key in ids))
        first = _encode(samples.get(timeout=3), demand)
        second = _encode(samples.get(timeout=3), demand)
        assert first[demand.variants[0]] == b"" and not first.keys() & second.keys()
        assert set(first) | set(second) == set(demand.variants)
        assert QImage.fromData(second[demand.variants[-1]]).pixelColor(40, 40).red() > 200
    finally:
        sampler.close()


@pytest.mark.skipif(
    os.getenv("SOLIN_TEST_GPU") != "1" or not (runtime_root() / "pylibobs").is_dir(),
    reason="Requires the native GPU runtime",
)
def test_sidecar_previews_follow_committed_idle_pixels_without_outputs(owner, tmp_path):
    engine = PlaybackEngine(owner)
    doc: dict = fresh(("Default", "Media", "Camera"), []) | {"cameras": []}
    config = dict(document=render_document(doc), liveId="", sceneId="", layerId="", profileId="test")
    key = doc["baseId"]
    events = []
    engine.sceneEvent.connect(events.append)
    try:
        for index, color in enumerate((0xFFFF0000, 0xFF0000FF), 1):
            path = str(tmp_path / f"{index}.png")
            image = QImage(80, 45, QImage.Format.Format_RGB32)
            image.fill(color)
            assert image.save(path)
            engine.set_idle(index, path, "image")
            if index == 1:
                engine.command(
                    0, "scenes", serial=1, previewToken="active", feeds={PREFIX + key: key}, **config
                )

            def received(index=index):
                while events:
                    event = events.pop(0)
                    assert not event.get("error"), event
                    if "preview" in event:
                        variant = (key, PreviewProfile.LAN)
                        jpeg = _encode(event["preview"], ScenePreviewDemand(variants=(variant,)))[variant]
                        if jpeg:
                            pixel = QImage.fromData(jpeg).pixelColor(40, 40)
                            if (pixel.red() if index == 1 else pixel.blue()) > 200:
                                return True
                return False

            assert wait_until(engine.sceneEvent, received, timeout_ms=15000)
        engine.command(0, "scenes", serial=2, feeds={}, **config)
        assert wait_until(
            engine.sceneEvent, lambda: any(e.get("serial") == 2 and not e.get("error") for e in events)
        )
    finally:
        engine.wait_for_shutdown()


def test_room_blocks_both_remote_outputs_and_releases_without_persisting(program):
    adapter, scenes, engine = program
    state = adapter.operations.state
    before = state.snapshot()
    assert scenes.preview_room((1,))
    engine.sceneEvent.emit(
        dict(
            type="scene_result",
            serial=engine.commands[-1]["serial"],
            roomId=scenes.roomPreviewId,
            roomReady=True,
        )
    )
    assert scenes.take_room()
    assert wait_until(adapter.snapshot_updated, lambda: not state.snapshot().projection.can_select)
    assert not state.snapshot().virtual_camera.output.can_select
    for output in ("projection", "virtual_camera"):
        assert (
            _send(adapter, "select_scene", sceneId=scenes.sceneId, output=output) is CommandErrorCode.BLOCKED
        )
    assert _send(adapter, "set_virtual_camera", enabled=False) is CommandErrorCode.BLOCKED
    assert state.snapshot().scenes == before.scenes
    scenes.clear_room()
    assert wait_until(adapter.snapshot_updated, lambda: state.snapshot().projection.can_select)
    assert state.snapshot().virtual_camera.output.can_select
