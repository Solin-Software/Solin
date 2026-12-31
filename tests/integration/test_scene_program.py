"""Program preparation, publication and operator preferences at profile boundaries."""

import json
import os
import sqlite3
import sys
from concurrent.futures import Future
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
from PySide6.QtCore import QEvent, QEventLoop, QObject, QProcess, QTimer, QUrl
from PySide6.QtGui import QGuiApplication, QImage

from solin.core.cameras.ptz.engine import PtzRecallResult, PtzRecallStatus
from solin.core.media import protocol
from solin.core.media.engine import PlaybackEngine
from solin.core.media.paths import runtime_root
from solin.core.scenes.room import ROOM_SCENE_PREFIX
from solin.features.profiles.repository import ProfileRepository
from solin.features.room.groups import Groups
from solin.features.scenes.commands import fresh
from solin.features.scenes.devices import DeviceWatch
from solin.features.scenes.operator_state import OperatorState
from solin.features.scenes.operator_store import OperatorStore
from solin.features.scenes.presenter import Scenes, render_document
from solin.features.scenes.program import ProgramGate
from solin.features.scenes.ptz import PtzCoordinator
from solin.features.scenes.recording import ProgramRecording
from solin.features.scenes.store import SceneStore
from tests.support.playback import Transport
from tests.support.qt import dispose
from tests.support.signals import wait_for_signal


@pytest.fixture
def owner():
    app = QGuiApplication.instance() or QGuiApplication([])
    root = QObject(app)
    try:
        yield root
    finally:
        dispose(root)


@pytest.fixture
def operator(owner, tmp_path):
    path = tmp_path / "profile.sqlite"
    with closing(ProfileRepository(path)) as db:
        profile = db.create("Test")
    names = ("Collection", "Screen", "Camera")
    store = SceneStore(path, profile, names)
    screen = store.load()["baseId"]
    camera = dict(
        id="front",
        name="Front",
        kind="local",
        deviceId="fake",
        uri="",
        latency=200,
        mode={},
        transport="tcp",
        credentialRef="",
        ptz=dict(
            protocol="onvif", endpoint="https://camera.invalid/ptz", profileToken="hd", credentialRef=""
        ),
        presets=[dict(id="wide", name="Wide", remoteToken="wide", position=None)],
    )
    store.execute("saveCamera", dict(camera=camera, adding=True, sceneId=screen, name="Front"))
    action = dict(presetId="wide", timeoutMs=4000, onTimeout="keep_current")
    store.execute("setEntryActions", dict(id=screen, entryActions=[action]))
    player = Mock(projecting=False, epoch=1, visual_state=False, engine=Transport(owner))
    executor = Mock()
    executor.recall.side_effect = lambda **_: Future()
    editor = Scenes(path, profile, player, owner)
    with (
        patch.object(DeviceWatch, "start"),
        patch("solin.features.scenes.ptz.create_executor", return_value=executor),
    ):
        try:
            editor.start(*names)
            editor.ensureLoaded()
            wait_for_signal(editor.saved)
            assert editor.ready
            editor.property("ptzService").ensure_executor()
            wait_for_signal(editor.tasks.idle)
            yield editor, player, executor, store
        finally:
            editor.shutdown()


def _finish_recall(future, status=PtzRecallStatus.SUCCEEDED):
    future.set_result(PtzRecallResult("request", "front", "wide", status))
    QGuiApplication.sendPostedEvents(None, QEvent.Type.MetaCall)


def test_projection_recovers_without_a_confirmed_composition(operator):
    editor, player, executor, _ = operator
    player.projecting = True
    editor._sync()
    assert player.engine.commands[-1]["liveId"] == editor.desiredProjection
    player.engine.surfaces.set_state("failed")
    player.engine.sceneEvent.emit(dict(type="scene_offline"))
    _scene_reply(player)
    assert not editor.online and not editor.liveId
    player.engine.commands.clear()

    player.engine.surfaces.set_state("starting")
    assert not player.engine.commands
    player.engine.surfaces.set_state("ready")
    (command,) = player.engine.commands
    assert command["liveId"] == editor.desiredProjection
    assert not command["roomOutput"] and not command["roomId"]
    executor.recall.assert_not_called()


def test_removing_last_feed_while_offline_does_not_restart_or_restore_it(operator):
    editor, player, _, _ = operator
    target = editor.bindFeed(editor.sceneId, "receiver", 320, 180, True)
    assert target
    player.engine.surfaces.set_state("failed")
    player.engine.sceneEvent.emit(dict(type="scene_offline"))
    player.engine.commands.clear()
    editor.detachFeed(target)
    player.engine.surfaces.set_state("ready")
    (release,) = player.engine.commands
    assert release["target"] == target and not release["endpoint"]


def test_background_load_does_not_restart_a_failed_renderer(operator):
    editor, player, _, _ = operator
    player.projecting = True
    player.engine.surfaces.set_state("failed")
    player.engine.sceneEvent.emit(dict(type="scene_offline"))
    player.engine.commands.clear()
    editor._submit("load", {})
    wait_for_signal(editor.saved)
    assert editor.ready and not player.engine.commands


@pytest.mark.parametrize("projecting", [True, False])
def test_explicit_retry_reloads_conflict_and_restores_current_demand(operator, projecting):
    editor, player, executor, writer = operator
    if not editor.operator.ready:
        wait_for_signal(editor.operator.loaded)
    player.projecting = True
    projection = editor.desiredProjection
    editor._sync()
    _scene_reply(player)
    player.engine.surfaces.set_state("failed")
    player.engine.sceneEvent.emit(dict(type="scene_offline"))
    player.engine.commands.clear()
    writer.execute("createScene", dict(name="Other edit"))
    editor.execute("createScene", dict(name="Conflicting edit"))
    wait_for_signal(editor.saved)
    assert editor.error == "conflict" and not player.engine.commands
    reconnect = Mock()
    player.engine.surfaces.retryRequested.connect(reconnect)
    editor.retry()
    player.projecting = projecting
    wait_for_signal(editor.saved)
    assert not editor.error
    if projecting:
        (restored,) = player.engine.commands
        assert restored["liveId"] == projection
        reconnect.assert_not_called()
    else:
        assert not player.engine.commands
        reconnect.assert_called_once_with()
    assert any(scene["name"] == "Other edit" for scene in editor.document["scenes"])
    executor.recall.assert_not_called()


@pytest.mark.parametrize("stage", ["preparing", "moving", "rejected"])
def test_renderer_recovery_keeps_the_authorized_program_until_a_new_take(operator, stage):
    editor, player, executor, _ = operator
    current, target = editor.desiredProgram, editor.desiredProjection
    editor.enableProgram(True)
    wait_for_signal(editor.saved)
    _scene_reply(player)
    assert editor.programId == current
    executor.recall.side_effect = [first := Future(), retry := Future()]
    assert editor.take("program", target)
    wait_for_signal(editor.saved)
    assert player.engine.commands[-1]["prepareId"] == target
    if stage != "preparing":
        _scene_reply(player, preparedId=target)
    if stage == "rejected":
        _finish_recall(first, PtzRecallStatus.FAILED)
    executor.recall.reset_mock()
    player.engine.surfaces.set_state("failed")
    player.engine.sceneEvent.emit(dict(type="scene_offline"))
    player.engine.commands.clear()
    assert not editor.programId
    player.engine.surfaces.set_state("starting")
    player.engine.surfaces.set_state("ready")
    (restored,) = player.engine.commands
    assert restored["programId"] == current and not restored["prepareId"]
    _scene_reply(player)
    if stage == "moving":
        _finish_recall(first)
    assert editor.programId == editor.desiredProgram == current
    executor.recall.assert_not_called()
    assert editor.take("program", target)
    assert player.engine.commands[-1]["prepareId"] == target
    _scene_reply(player, preparedId=target)
    _finish_recall(first if stage == "preparing" else retry)
    assert player.engine.commands[-1]["programId"] == target


def test_disabled_routes_persist_and_recall_without_consumers(operator):
    editor, player, executor, store = operator
    screen, other = editor.desiredProjection, editor.desiredProgram
    editor.take("projection", other)
    assert editor.busy
    editor.take("program", screen)
    wait_for_signal(editor.saved)
    assert editor.desiredProjection == editor.desiredProgram == other
    executor.recall.assert_not_called()
    executor.recall.side_effect = [request := Future()]
    editor.take("program", screen)
    wait_for_signal(editor.saved)
    assert editor.desiredProgram == screen and editor.desiredProjection == other
    saved = store.load()
    assert (saved["baseId"], saved["programId"]) == (other, screen)
    assert not saved["programEnabled"] and editor.programState == "off"
    assert not editor.projecting and not editor.liveId and not editor.programId
    assert not editor.needs_idle
    executor.recall.assert_called_once()
    _finish_recall(request)
    assert not player.engine.commands
    editor.enableProgram(True)
    wait_for_signal(editor.saved)
    assert player.engine.commands[-1]["programId"] == screen
    executor.recall.assert_called_once()


def test_enabling_program_during_recall_keeps_one_request_and_waits_for_it(operator):
    editor, player, executor, _ = operator
    screen, other = editor.desiredProjection, editor.desiredProgram
    executor.recall.side_effect = [request := Future()]
    editor.take("program", screen)
    wait_for_signal(editor.saved)
    editor.enableProgram(True)
    wait_for_signal(editor.saved)
    command = player.engine.commands[-1]
    assert command["programId"] == other
    player.engine.sceneEvent.emit(
        dict(type="scene_result", serial=command["serial"], programId=other, preparedId=screen)
    )
    executor.cancel.assert_not_called()
    executor.recall.assert_called_once()
    _finish_recall(request)
    assert player.engine.commands[-1]["programId"] == screen
    executor.recall.assert_called_once()


def test_image_edits_do_not_interrupt_preparation_or_repeat_a_preset_recall(operator):
    editor, player, executor, _ = operator
    screen, other = editor.desiredProjection, editor.desiredProgram
    executor.recall.side_effect = [request := Future()]
    editor.enableProgram(True)
    wait_for_signal(editor.saved)
    _scene_reply(player)
    editor.take("program", screen)
    wait_for_signal(editor.saved)
    _scene_reply(player)
    for brightness in (10, 20):
        editor.execute("saveCameraImage", dict(cameraId="front", image=dict(brightness=brightness)))
        wait_for_signal(editor.saved)
        command = player.engine.commands[-1]
        assert command["programId"] == other and command["prepareId"] == screen
        assert command["document"]["cameras"][0]["image"]["brightness"] == brightness
        _scene_reply(player, preparedId=screen)
    executor.cancel.assert_not_called()
    executor.recall.assert_called_once()
    _finish_recall(request)
    assert player.engine.commands[-1]["programId"] == screen


def test_explicit_take_during_startup_still_waits_for_preparation(operator):
    editor, player, executor, _ = operator
    screen, other = editor.desiredProjection, editor.desiredProgram
    editor.enableProgram(True)
    wait_for_signal(editor.saved)
    initial = player.engine.commands[-1]
    editor.take("program", screen)
    wait_for_signal(editor.saved)
    player.engine.sceneEvent.emit(dict(type="scene_result", serial=initial["serial"], programId=other))
    pending = player.engine.commands[-1]
    assert pending["programId"] == other and pending["prepareId"] == screen
    executor.recall.assert_not_called()
    player.engine.sceneEvent.emit(
        dict(type="scene_result", serial=pending["serial"], programId=other, preparedId=screen)
    )
    executor.recall.assert_called_once()


def test_late_take_cannot_recall_an_automatic_media_scene_while_disabled(operator):
    editor, player, executor, _ = operator
    screen = editor.desiredProjection
    editor.execute("createScene", dict(name="Stage"))
    wait_for_signal(editor.saved)
    editor.take("program", editor.sceneId)
    player.visual_state = True
    editor._media_changed()
    wait_for_signal(editor.saved)
    assert editor.desiredProgram == screen and editor.document["programId"] == editor.sceneId
    executor.recall.assert_not_called()
    editor.take("program", screen)
    executor.recall.assert_called_once()
    assert not player.engine.commands


def test_manual_override_ends_only_when_next_visual_is_identified(operator):
    editor, player, executor, _ = operator
    media, camera = editor.desiredProjection, editor.desiredProgram
    player.epoch, player.visual_state = 1, True
    editor._media_changed()
    assert editor.desiredProgram == media
    editor.take("program", camera)
    editor._media_changed()  # Pause/resume or change dimensions.
    assert editor.desiredProgram == camera
    player.epoch, player.visual_state = 2, None
    editor._media_changed()
    assert editor.desiredProgram == camera
    player.visual_state = True
    editor._media_changed()
    assert editor.desiredProgram == media
    executor.recall.assert_not_called()


def test_resume_automation_restores_each_return_after_manual_hold(operator):
    editor, player, _, store = operator
    media, camera = editor.desiredProjection, editor.desiredProgram
    player.epoch, player.visual_state = 1, True
    editor._media_changed()
    assert editor.desiredProgram == media
    editor.execute("setAutomatic", dict(enabled=False))
    wait_for_signal(editor.saved)
    assert not editor.document["automatic"] and editor.desiredProgram == media
    editor.execute("setAutomatic", dict(enabled=True))
    wait_for_signal(editor.saved)
    assert editor.document["automatic"] and editor.desiredProgram == media
    player.visual_state = False
    editor._media_changed()
    assert editor.desiredProgram == camera and editor.desiredProjection == media
    assert store.load()["programId"] == camera


def test_disabled_part_take_and_restore_during_media(operator):
    editor, player, executor, _ = operator
    screen, other = editor.desiredProjection, editor.desiredProgram
    editor.execute("setPart", dict(id=screen, enabled=True))
    wait_for_signal(editor.saved)
    player.visual_state = True
    editor._media_changed()
    assert editor.canReturn("program")
    editor.setReturn("program", screen)
    assert editor.busy
    wait_for_signal(editor.saved)
    assert editor.desiredProgram == screen
    editor.setReturn("program", other)
    wait_for_signal(editor.saved)
    assert editor.desiredProgram == screen and editor.document["programId"] == other
    player.visual_state = False
    editor._media_changed()
    assert editor.desiredProgram == other
    executor.recall.assert_not_called()
    executor.recall.side_effect = [request := Future()]
    editor.take("projection", screen)
    wait_for_signal(editor.saved)
    assert editor.desiredProjection == editor.desiredProgram == screen
    executor.recall.assert_called_once()
    editor.take("projection", other)
    wait_for_signal(editor.saved)
    executor.cancel.assert_called_once_with(request)
    _finish_recall(request, PtzRecallStatus.FAILED)
    assert not editor.error and editor.desiredProgram == editor.desiredProjection == other
    assert not player.engine.commands


def test_disabled_take_rejection_and_retry_during_preview(operator):
    editor, player, executor, _ = operator
    screen, other = editor.desiredProjection, editor.desiredProgram
    editor.bindFeed(screen, "preview", 320, 180, True)
    player.engine.sceneEvent.emit(dict(type="scene_result", serial=player.engine.commands[-1]["serial"]))
    executor.recall.side_effect = [first := Future(), retry := Future()]
    editor.take("program", screen)
    assert editor.busy
    wait_for_signal(editor.saved)
    player.engine.sceneEvent.emit(dict(type="program_status", state="off", error=""))
    for command in player.engine.commands:
        if command["action"] == "scenes":
            assert not any(command[key] for key in ("programId", "prepareId", "liveId"))
    _finish_recall(first, PtzRecallStatus.FAILED)
    assert editor.error == "entry" and editor.desiredProgram == other
    editor.retry()
    _finish_recall(retry)
    assert not editor.error and editor.desiredProgram == screen
    assert executor.recall.call_count == 2


def test_disabled_take_waits_for_commit_and_respects_conflict(operator):
    editor, player, executor, writer = operator
    screen, other = editor.desiredProjection, editor.desiredProgram
    writer.execute("createScene", dict(name="New"))
    editor.take("program", screen)
    assert editor.busy
    wait_for_signal(editor.saved)
    assert editor.error == "conflict" and editor.desiredProgram == other
    editor.take("projection", other)
    assert not editor.busy and editor.desiredProjection == screen
    executor.recall.assert_not_called()
    assert not player.engine.commands


def test_media_switch_retires_retry_for_a_different_off_air_target(operator):
    editor, player, executor, _ = operator
    screen = editor.desiredProjection
    editor.execute("duplicateScene", dict(id=screen))
    wait_for_signal(editor.saved)
    executor.recall.side_effect = [request := Future()]
    editor.take("program", editor.sceneId)
    wait_for_signal(editor.saved)
    _finish_recall(request, PtzRecallStatus.FAILED)
    assert editor.error == "entry"
    player.visual_state = True
    editor._media_changed()
    assert editor.desiredProgram == screen and not editor.error
    editor.retry()
    executor.recall.assert_called_once()


def test_late_recall_failure_does_not_unlock_a_conflicted_workspace(operator):
    editor, _, executor, writer = operator
    screen, other = editor.desiredProjection, editor.desiredProgram
    executor.recall.side_effect = [request := Future()]
    editor.take("program", screen)
    wait_for_signal(editor.saved)
    writer.load()
    writer.execute("createScene", dict(name="New"))
    editor.take("projection", other)
    wait_for_signal(editor.saved)
    _finish_recall(request, PtzRecallStatus.FAILED)
    assert editor.error == "conflict"
    editor.take("program", other)
    assert not editor.busy


def test_prepare_once_then_keep_current_or_take_after_acknowledgement(owner):
    ptz = Mock(spec=PtzCoordinator)
    gate = ProgramGate(ptz, owner)
    scenes = [dict(id="a"), dict(id="b", entryActions=[{}])]
    gate.request("a", "", scenes, operate=False)
    gate.request("b", "a", scenes, operate=True)
    assert gate.selected == "a" and gate.pending == "b"
    gate.prepared("a")
    ptz.take.assert_not_called()
    gate.prepared("b")
    gate.prepared("b")
    ptz.take.assert_called_once()
    ptz.take.call_args.args[1](False)
    gate.request("b", "a", scenes, operate=False)
    assert gate.selected == "a" and not gate.pending
    gate.request("b", "a", scenes, operate=True, retry=True)
    gate.prepared("b")
    ptz.take.call_args.args[1](True)
    assert gate.selected == "b" and not gate.pending


def test_superseded_position_cannot_take_program_and_loading_never_moves_camera(owner):
    ptz = Mock(spec=PtzCoordinator)
    gate = ProgramGate(ptz, owner)
    scenes = [dict(id="a"), dict(id="b", entryActions=[{}])]
    gate.request("b", "a", scenes, operate=True)
    gate.prepared("b")
    stale = ptz.take.call_args.args[1]
    gate.request("a", "a", scenes, operate=True)
    stale(True)
    assert gate.selected == "a" and not gate.pending
    gate.request("b", "a", scenes, operate=False)
    assert gate.selected == "b"
    ptz.take.assert_called_once()


def test_rejected_entry_clears_pending_indicator_and_retry_prepares_again(operator):
    editor, player, executor, _ = operator
    first, second = editor.desiredProgram, editor.desiredProjection
    editor.enableProgram(True)
    wait_for_signal(editor.saved)
    _scene_reply(player)
    executor.recall.side_effect = [failed := Future()]
    assert editor.take("program", second)
    wait_for_signal(editor.saved)
    assert editor.desiredProgram == second
    _scene_reply(player, preparedId=second)
    _finish_recall(failed, PtzRecallStatus.FAILED)
    assert editor.desiredProgram == editor.programId == first
    editor.retry()
    assert editor.desiredProgram == second
    assert editor.programId == first


@pytest.mark.parametrize("pending", [False, True])
def test_collection_creation_keeps_editor_selection_and_live_outputs(operator, pending):
    editor, player, executor, store = operator
    screen, program = editor.desiredProjection, editor.desiredProgram
    layer = editor.scene["layers"][0]["id"]
    editor.selectLayer(layer)
    player.projecting = True
    editor.enableProgram(True)
    wait_for_signal(editor.saved)
    engine = player.engine
    engine.sceneEvent.emit(
        dict(type="scene_result", serial=engine.commands[-1]["serial"], liveId=screen, programId=program)
    )
    engine.sceneEvent.emit(dict(type="program_status", state="ready", error=""))
    request = Future()
    if pending:
        executor.recall.side_effect = [request]
        editor.take("program", screen)
        wait_for_signal(editor.saved)
        engine.sceneEvent.emit(
            dict(
                type="scene_result",
                serial=engine.commands[-1]["serial"],
                programId=program,
                preparedId=screen,
            )
        )
        executor.recall.assert_called_once()
    engine.commands.clear()

    editor.execute("createCollection", dict(name="Other"))
    wait_for_signal(editor.saved)
    assert len(editor.document["collections"]) == 2 and store.load() == editor.document
    assert editor.programState == "ready" and editor.needs_idle
    assert editor.programId == program and editor.desiredProgram == (screen if pending else program)
    assert editor.desiredProjection == editor.liveId == screen
    assert editor.sceneId == screen and editor.layerId == layer
    assert not engine.commands
    if pending:
        executor.cancel.assert_not_called()
        _finish_recall(request)
        assert engine.commands[-1]["programId"] == screen
    else:
        executor.recall.assert_not_called()


def test_card_mode_keeps_the_last_committed_choice_on_write_failure(owner, tmp_path):
    path = tmp_path / "profile.sqlite"
    with closing(ProfileRepository(path)) as profiles:
        profile = profiles.create("Test")
    state = OperatorState(path, profile, None, owner)
    state.setCardMode("both")
    assert state.cardMode == "direct" and not state.tasks.running
    state.load()
    wait_for_signal(state.loaded)
    changes = []
    state.changed.connect(lambda: changes.append(state.cardMode))
    failed = Mock()
    state.failed.connect(failed)
    state.setCardMode("unknown")
    state.setCardMode("direct")
    assert not changes and not state.tasks.running
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""
            CREATE TRIGGER reject_controls BEFORE INSERT ON scene_operator
            WHEN NEW.value='controls' BEGIN SELECT RAISE(ABORT, 'write rejected'); END
        """)
    state.setCardMode("both")
    state.setCardMode("controls")
    state.setCardMode("direct")
    wait_for_signal(state.tasks.idle)
    assert state.cardMode == "direct" and changes[-1] == "direct"
    failed.assert_called_once()
    state.setCardMode("both")
    state.setCardMode("controls")
    wait_for_signal(state.tasks.idle)
    assert state.cardMode == "both" and changes[-1] == "both"
    assert failed.call_count == 2
    assert OperatorStore(path, profile).load()["cardMode"] == "both"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TRIGGER reject_controls")
    state.setCardMode("controls")
    wait_for_signal(state.tasks.idle)
    reopened = OperatorState(path, profile, None, owner)
    reopened.load()
    wait_for_signal(reopened.loaded)
    assert reopened.cardMode == "controls"


def test_operator_stills_are_disposable_and_writes_remain_ordered(owner, tmp_path):
    path = tmp_path / "database.sqlite"
    with closing(ProfileRepository(path)) as db:
        profile = db.create("Test")
    state = OperatorState(path, profile, tmp_path, owner)
    state.load()
    wait_for_signal(state.loaded)
    store = OperatorStore(path, profile)
    frame = QImage(160, 90, QImage.Format.Format_RGB32)
    frame.fill(0xFF00FF00)
    state.picture("speaker", frame)
    state.saveWindowGeometry("stage", "one")
    state.saveWindowGeometry("stage", "two")
    wait_for_signal(state.tasks.idle)
    original = Path(QUrl(state.pictures["speaker"]).toLocalFile())
    assert QImage(str(original)).pixelColor(2, 2).green() > 240
    assert store.load()["windows"] == {"stage": "two"}
    assert store.load()["pictures"]["speaker"] == original.stem
    state.picture("speaker", frame)
    wait_for_signal(state.tasks.idle)
    assert not original.exists()
    current = Path(QUrl(state.pictures["speaker"]).toLocalFile())
    current.unlink()
    reopened = OperatorState(path, profile, tmp_path, owner)
    reopened.load()
    wait_for_signal(reopened.loaded)
    assert not reopened.pictures
    reopened.picture("speaker", None)
    wait_for_signal(reopened.tasks.idle)
    assert not store.load()["pictures"]


def test_locked_old_picture_cannot_undo_a_committed_refresh(owner, tmp_path):
    path = tmp_path / "database.sqlite"
    with closing(ProfileRepository(path)) as db:
        profile = db.create("Test")
    state = OperatorState(path, profile, tmp_path, owner)
    state.load()
    wait_for_signal(state.loaded)
    frame = QImage(160, 90, QImage.Format.Format_RGB32)
    frame.fill(0xFF00FF00)
    state.picture("speaker", frame)
    wait_for_signal(state.tasks.idle)
    original = state.pictures["speaker"]
    with patch.object(Path, "unlink", side_effect=PermissionError):
        state.picture("speaker", frame)
        wait_for_signal(state.tasks.idle)
    assert state.pictures["speaker"] != original
    current = Path(QUrl(state.pictures["speaker"]).toLocalFile())
    assert current.is_file() and current.stem == OperatorStore(path, profile).load()["pictures"]["speaker"]


def test_operational_feeds_do_not_share_the_audience_identifier_space():
    target = protocol.FEED_PREFIX + "active"
    assert protocol.surface_target(dict(type="feed", target=target)) == target
    for action, key in [("output", target), ("feed", "audience"), ("feed", protocol.FEED_PREFIX)]:
        with pytest.raises(ValueError):
            protocol.surface_target(dict(type=action, target=key))


@pytest.mark.skipif(
    sys.platform != "win32"
    or os.environ.get("SOLIN_TEST_GPU") != "1"
    or not (runtime_root() / "pylibobs").is_dir(),
    reason="Requires the prepared Windows GPU runtime",
)
def test_virtual_camera_delivers_program_without_any_qml_window(owner, tmp_path):
    probe = (
        Path(__file__).resolve().parents[2]
        / "build/native/foundation/virtual-camera-x64/Release/solin-virtual-camera-broker-probe.exe"
    )
    if not probe.is_file():
        pytest.skip("Build the isolated camera consumer first")
    pipe = rf"\\.\pipe\Solin.Tests.VirtualCamera.{uuid4().hex}"
    script = """
import sys
from solin.core.media.sidecar.virtual_camera import windows
from solin.core.media.sidecar.__main__ import main
windows.pipe_name=lambda *_:sys.argv[1]
sys.exit(main())
"""
    engine = PlaybackEngine(owner, launch=[sys.executable, "-c", script, pipe])
    consumer = QProcess(owner)
    loop = QEventLoop(owner)
    deadline = QTimer(loop, singleShot=True, interval=16000)
    deadline.timeout.connect(loop.quit)
    consumer.readyReadStandardOutput.connect(loop.quit)
    with closing(ProfileRepository(tmp_path / "profile.sqlite")) as db:
        profile = db.create("Test")
    recorder = ProgramRecording(tmp_path / "profile.sqlite", profile, engine, owner)
    recorder.load()
    wait_for_signal(recorder.tasks.idle)
    silent = dict(mode="none", device_id="", display_name="")
    recorder.save(360, QUrl.fromLocalFile(str(tmp_path)), silent, silent)
    wait_for_signal(recorder.tasks.idle)
    recorder.changed.connect(loop.quit)
    recorder.elapsedChanged.connect(loop.quit)
    replies = []
    engine.sceneEvent.connect(replies.append)
    engine.sceneEvent.connect(loop.quit)
    samples = []

    def until(predicate):
        while deadline.isActive():
            while consumer.canReadLine():
                samples.append(json.loads(bytes(consumer.readLine().data())))
            if predicate():
                return
            loop.exec()
        pytest.fail(str((replies[-3:], samples[-1:])))

    try:
        image = QImage(1920, 1080, QImage.Format.Format_RGB32)
        image.fill(0xFFFF0000)
        path = str(tmp_path / "red.png")
        assert image.save(path)
        doc = fresh(("Profile", "Screen", "Camera"), []) | {"cameras": []}
        config = dict(document=render_document(doc), liveId="", sceneId="", layerId="", profileId="test")
        deadline.start()
        engine.set_idle(1, path, "image")
        engine.command(0, "scenes", serial=1, programId=doc["baseId"], **config)
        until(lambda: any(event.get("state") == "ready" for event in replies))
        consumer.start(str(probe), [pipe, "20000"])
        until(lambda: any(s.get("live") and abs(s["bytes"][0] - 63) <= 2 for s in samples))
        recorder.available(True)
        recorder.start()
        until(lambda: recorder.property("elapsed") >= 1 or recorder.property("error"))
        assert recorder.property("state") == "recording", recorder.property("error")
        engine.command(0, "scenes", serial=2, programId=doc["programId"], **config)
        until(lambda: any(event.get("serial") == 2 for event in replies))
        samples.clear()
        until(lambda: any(s.get("live") and abs(s["bytes"][0] - 16) <= 2 for s in samples))
        recorder.retire(True)
        until(lambda: not recorder.draining)
        assert not recorder.property("error"), replies[-4:]
        movie = Path(recorder.property("path"))
        assert movie.suffix == ".mp4" and movie.parent == tmp_path and movie.stat().st_size > 0
        assert not list(tmp_path.glob("*.part"))
        engine.command(0, "scenes", serial=3, programId="", **config)
        until(lambda: any(event.get("state") == "off" for event in replies))
    finally:
        dispose(loop)
        if consumer.state() != QProcess.ProcessState.NotRunning:
            consumer.kill()
            consumer.waitForFinished(5000)
        recorder.close()
        recorder.tasks.shutdown(cancel_pending=False)
        engine.wait_for_shutdown()


def _scene_reply(player, **fields):
    command = player.engine.commands[-1]
    player.engine.sceneEvent.emit(
        dict(
            type="scene_result",
            serial=command["serial"],
            liveId=command["liveId"],
            programId=command["programId"],
            roomId=command.get("roomId", ""),
        )
        | fields
    )


def test_part_without_video_survives_camera_toggle_and_brief_disconnect(operator, owner):
    editor, player, _, _ = operator
    editor.set_room_output(True)
    _scene_reply(player)
    service = Mock(info={"output": "live"})
    service.video_slots_for.return_value = frozenset()
    groups = Groups(service, editor, owner)
    member = dict(device="phone", name="Speaker", connected=True)
    row = dict(member, nextSlot=2, cameraState="off")
    groups.update(dict(attendees=[member], next=[row]))
    assert groups.offered
    groups.review()
    session = editor.roomPreviewId
    assert session
    _scene_reply(player, roomReady=True)
    assert editor.roomReady
    groups.take()
    _scene_reply(player, roomReady=True)
    assert groups.live
    for state in ("failed", "off"):
        groups.update(dict(attendees=[member], next=[row | {"cameraState": state}]))
        assert groups.live
    service.video_slots_for.return_value = frozenset({2})
    groups._video_changed(2, True)
    assert player.engine.commands[-1]["roomVideoSlots"] == (2,)
    generation = player.engine.commands[-1]["roomVideoGenerations"]["2"]
    _scene_reply(player, roomReady=True)
    service.video_slots_for.return_value = frozenset()
    groups._video_changed(2, False)
    assert not player.engine.commands[-1]["roomVideoSlots"]
    groups.update(dict(attendees=[member | {"connected": False}], next=[row | {"connected": False}]))
    _scene_reply(player, roomReady=True)
    assert groups.live and editor.roomPreviewId == session
    groups.update(dict(attendees=[member], next=[row]))
    service.video_slots_for.return_value = frozenset({2})
    groups._video_changed(2, True)
    _scene_reply(player, roomReady=True)
    assert player.engine.commands[-1]["roomVideoGenerations"]["2"] > generation
    assert groups.live and editor.roomPreviewId == session
    service.set_stage_slots.assert_called_once_with((2,), {2: "phone"})
    service.end_part.assert_not_called()
    # A replacement in the same slot must never inherit the old spotlight.
    groups.update(dict(attendees=[member], next=[row | {"device": "other"}]))
    assert not groups.active and not editor.roomPreviewId


def test_video_generations_survive_coalesced_scene_updates(operator):
    editor, player, _, _ = operator
    assert editor.preview_room((1, 2))
    _scene_reply(player, roomReady=True)
    assert editor.roomReady
    editor.set_slot_ready(1, True)
    first = player.engine.commands[-1]["roomVideoGenerations"]["1"]
    editor.set_slot_ready(2, True)
    editor.set_slot_ready(1, False)
    editor.set_slot_ready(1, True)
    _scene_reply(player, roomReady=True)
    command = player.engine.commands[-1]
    assert command["roomVideoSlots"] == (1, 2)
    assert command["roomVideoGenerations"]["1"] > first


def test_live_group_loses_only_expired_members_and_keeps_its_saved_lineup(operator, owner):
    editor, player, _, _ = operator
    editor.set_room_output(True)
    _scene_reply(player)
    service = Mock(info={"output": "live"})
    service.video_slots_for.return_value = frozenset({1, 2, 3, 4})
    groups = Groups(service, editor, owner)
    attendees = [dict(device=d, name=d, connected=True) for d in "abcd"]
    rows = [dict(row, nextSlot=i) for i, row in enumerate(attendees, 1)]
    groups.update(dict(attendees=attendees))
    assert groups.save("", "Panel", list("abcd"))
    groups.prepare(groups.property("items")[0]["key"])
    groups.update(dict(attendees=attendees, next=rows))
    _scene_reply(player, roomReady=True)
    groups.take()
    _scene_reply(player, roomReady=True)
    session = editor.roomPreviewId
    assert groups.live
    rows[1]["connected"] = False
    groups.update(dict(attendees=attendees, next=rows))
    assert groups.property("selection")["count"] == 4
    for remaining in ([rows[0], *rows[2:]], [rows[2]]):
        groups.update(dict(attendees=attendees, next=remaining))
        assert groups.live and editor.roomPreviewId == session and editor.routesLocked
        assert groups.property("selection")["count"] == len(remaining)
        command = player.engine.commands[-1]
        slots = tuple(row["nextSlot"] for row in remaining)
        assert command["roomSlots"] == command["roomVideoSlots"] == slots
        assert set(command["roomVideoGenerations"]) == set(map(str, slots))
        _scene_reply(player, roomReady=True)
    service.set_stage_slots.assert_called_once()
    service.end_part.assert_not_called()
    groups.update(dict(attendees=attendees, next=[]))
    assert not groups.active and not editor.routesLocked
    service.end_part.assert_called_once_with({3: "c"})
    assert groups.property("items")[0]["members"] == list("abcd")


@pytest.mark.parametrize("outcome", ["spotlight", "revoked", "race"])
def test_group_take_requires_output_confirmation_but_no_cameras(operator, owner, outcome):
    editor, player, _, _ = operator
    service = Mock(info={"output": "live"})
    service.video_slots_for.return_value = frozenset()
    groups = Groups(service, editor, owner)
    members = ["a", "b", "c", "d"]
    devices = dict(enumerate(members, 1))
    attendees = [dict(device=d, name=d, connected=True) for d in members]
    rows = [dict(row, nextSlot=i, cameraState="off") for i, row in enumerate(attendees, 1)]
    groups.update(dict(attendees=attendees))
    assert not groups.save("", "Duplicate", ["a", "a"])
    assert not groups.save("", "Five", [*members, "e"])
    assert groups.save("", "Four", members)
    service.prepare_group.assert_not_called()
    editor.set_room_output(True)
    _scene_reply(player)
    prior = editor.desiredProjection, editor.desiredProgram
    groups.prepare(groups.property("items")[0]["key"])
    service.prepare_group.assert_called_once_with(members)
    groups.update(dict(attendees=attendees, next=rows))
    groups.take()
    assert not editor.routesLocked
    _scene_reply(player, roomReady=True)
    groups.take()
    assert editor.routesLocked and not groups.live
    service.set_stage_slots.assert_not_called()
    if outcome == "revoked":
        groups.update(dict(attendees=attendees, next=rows[1:]))
        service.set_stage_slots.assert_not_called()
    else:
        service.set_stage_slots.return_value = outcome != "race"
        _scene_reply(player, roomReady=True)
        service.set_stage_slots.assert_called_once_with((1, 2, 3, 4), devices)
        if outcome == "spotlight":
            assert groups.live
            room = editor.roomEditor
            session = editor.roomPreviewId
            player.visual_state = True
            editor._media_changed()
            _scene_reply(player, roomReady=True)
            assert room.programId == room.document["mediaId"]
            pip = room.document["scenes"][-1]["id"]
            assert room.take("program", pip)
            _scene_reply(player, roomReady=True)
            assert room.programId == pip
            player.visual_state = False
            editor._media_changed()
            _scene_reply(player, roomReady=True)
            assert room.programId == room.document["baseId"]
            assert groups.live and editor.roomPreviewId == session
            service.prepare_group.assert_called_once_with(members)
            service.set_stage_slots.assert_called_once_with((1, 2, 3, 4), devices)
            service.end_part.assert_not_called()
            groups.update(dict(attendees=attendees, next=[]))
    assert not groups.active and not editor.routesLocked
    assert (editor.desiredProjection, editor.desiredProgram) == prior
    service.end_part.assert_called_once_with(devices)


@pytest.mark.parametrize("finish", ["rendered", "disconnect", "shutdown", "failed", "timeout", "missing"])
def test_group_stop_reserves_slots_and_routes_through_the_last_outgoing_frame(operator, owner, finish):
    editor, player, executor, store = operator
    player.projecting = True
    editor.set_room_output(True)
    _scene_reply(player)
    prior = editor.desiredProjection, editor.desiredProgram
    saved = store.load()
    service = Mock(info={"output": "live"})
    service.video_slots_for.return_value = frozenset({1})
    groups = Groups(service, editor, owner)
    member = dict(device="a", name="A", connected=True)
    groups.update(dict(attendees=[member], next=[dict(member, nextSlot=1, cameraState="ready")]))
    groups.review()
    _scene_reply(player, roomReady=True)
    room = editor.roomPreviewId
    groups.take()
    _scene_reply(player, roomReady=True, outgoingIds=list(prior))
    assert groups.live
    on_air = editor.programId
    groups.stop()
    returning = player.engine.commands[-1]
    assert (returning["liveId"], returning["programId"]) == prior
    assert returning["roomId"] == room and editor.routesLocked
    _scene_reply(player, roomReady=True, outgoingIds=[on_air])
    groups.stop()
    editor.take("program", prior[0])
    assert editor.routesLocked and not editor.accepts_commands and groups.active
    assert player.engine.commands[-1] is returning
    service.end_part.assert_not_called()
    if finish == "disconnect":
        groups.update(dict(attendees=[], next=[]))
    elif finish == "shutdown":
        groups.clear()
    elif finish == "failed":
        _scene_reply(player, error="composition")
    elif finish == "timeout":
        groups._timeout.timeout.emit()
    elif finish == "missing":
        _scene_reply(player, roomReady=True, programId="")
    else:
        _scene_reply(player, type="scene_status", roomReady=True, outgoingIds=[])
    assert bool(groups.issue) == (finish not in ("rendered", "shutdown"))
    assert not groups.active and not editor.routesLocked and not editor.roomPreviewId
    assert not player.engine.commands[-1]["roomId"]
    service.end_part.assert_called_once()
    service.set_stage_slots.assert_called_once_with((1,), {1: "a"})
    executor.recall.assert_not_called()
    assert store.load() == saved


def test_moderator_preparation_reuses_assignments_without_assuming_contiguous_slots(operator, owner):
    editor, player, _, _ = operator
    service = Mock(info={"output": "live"})
    service.video_slots_for.return_value = frozenset({2, 4})
    groups = Groups(service, editor, owner)
    members = [dict(device=d, name=d, connected=True) for d in ("a", "b")]
    rows = [dict(row, nextSlot=i, cameraState="ready") for row, i in zip(members, (2, 4), strict=True)]
    editor.set_room_output(True)
    _scene_reply(player)
    groups.update(dict(attendees=members, next=rows))
    assert groups.offered and not editor.roomPreviewId
    groups.review()
    _scene_reply(player, roomReady=True)
    assert editor.roomReady and not editor.routesLocked
    service.prepare_group.assert_not_called()
    service.set_stage_slots.assert_not_called()
    groups.take()
    _scene_reply(player, roomReady=True)
    service.set_stage_slots.assert_called_once_with((2, 4), {2: "a", 4: "b"})
    groups.update(dict(attendees=members, next=[]))
    assert not groups.active and not editor.routesLocked


def test_private_room_requires_composition_before_atomic_take(operator):
    editor, player, executor, store = operator
    saved = store.load()
    screen, other = editor.desiredProjection, editor.desiredProgram
    player.projecting = True
    editor.set_room_output(True)
    _scene_reply(player)
    assert editor.programId == other and not editor.programEnabled
    assert editor.preview_room((2, 1))
    room = editor.roomPreviewId
    preview = player.engine.commands[-1]
    assert room and preview["liveId"] == screen and preview["programId"] == other
    assert not editor.routesLocked and not editor.take_room()
    assert preview["roomVideoSlots"] == ()
    _scene_reply(player, roomReady=True)
    assert editor.roomReady and editor.take_room() and editor.routesLocked
    assert not editor.roomLive and not editor.accepts_commands
    take = player.engine.commands[-1]
    assert take["liveId"] == take["programId"] == ROOM_SCENE_PREFIX + editor.roomEditor.document["baseId"]
    assert take["roomId"] == room and not take["virtualCamera"]
    _scene_reply(player, roomReady=True)
    assert editor.roomLive
    editor.take("projection", other)
    editor.take("program", screen)
    editor.setReturn("program", screen)
    editor.execute("setRoutes", dict(baseId=other, programId=screen))
    editor.execute("setAutomatic", dict(enabled=False))
    editor.enableProgram(True)
    player.visual_state = True
    editor._media_changed()
    assert (
        not editor.busy
        and editor.desiredProjection
        == editor.desiredProgram
        == ROOM_SCENE_PREFIX + editor.roomEditor.document["mediaId"]
    )
    assert not editor.canReturn("program")
    player.visual_state = False
    editor._media_changed()
    editor.clear_room()
    assert not editor.routesLocked and not editor.roomLive and not editor.roomPreviewId
    assert editor.desiredProjection == screen and editor.desiredProgram == other
    assert store.load() == saved
    executor.recall.assert_not_called()


@pytest.mark.parametrize("slots", [(), (True,), (0,), (5,), (2, 2), (1, 2, 3, 4, 5)])
def test_room_rejects_invalid_group_or_fifth_source_before_opening_captures(operator, slots):
    editor, player, _, _ = operator
    assert not editor.preview_room(slots)
    assert not player.engine.commands


def test_room_stale_reply_loss_and_sidecar_retirement(operator):
    editor, player, _, _ = operator
    failed = Mock()
    editor.roomFailed.connect(failed)
    assert editor.preview_room((1,), video_slots=frozenset({1}))
    previous = editor.roomPreviewId
    editor.clear_room()
    assert editor.preview_room((1,))
    _scene_reply(player, roomReady=True)
    assert not editor.roomReady and editor.roomPreviewId != previous
    assert player.engine.commands[-1]["roomVideoSlots"] == ()
    _scene_reply(player, roomReady=True)
    assert editor.take_room()
    _scene_reply(player, roomReady=True)
    assert editor.roomLive and not editor.programEnabled
    player.engine.surfaces.set_state("failed")
    player.engine.sceneEvent.emit(dict(type="scene_offline"))
    assert not editor.routesLocked and not editor.roomLive
    failed.assert_called_once_with("offline")
    assert not editor.needs_idle
    player.engine.commands.clear()
    player.engine.surfaces.set_state("ready")
    assert not player.engine.commands


@pytest.mark.parametrize("failure", ["missing_projection", "missing_program", "composition"])
def test_room_failed_take_restores_independent_routes(operator, failure):
    editor, player, _, _ = operator
    player.projecting = True
    editor.set_room_output(True)
    _scene_reply(player)
    target = editor.desiredProjection, editor.desiredProgram
    assert editor.preview_room((1,), video_slots=frozenset({1}))
    _scene_reply(player, roomReady=True)
    assert editor.take_room()
    fail = Mock()
    editor.roomFailed.connect(fail)
    reply = {
        "missing_projection": {"liveId": ""},
        "missing_program": {"programId": ""},
        "composition": {"error": "composition"},
    }
    _scene_reply(player, roomReady=True, **reply[failure])
    assert not editor.roomLive and not editor.routesLocked
    assert (editor.desiredProjection, editor.desiredProgram) == target
    fail.assert_called_once()
    restored = player.engine.commands[-1]
    assert not restored["roomId"] and (restored["liveId"], restored["programId"]) == target


def test_deleting_local_scene_preserves_the_private_preview(operator):
    editor, player, _, _ = operator
    original = editor.sceneId
    editor.execute("createScene", dict(name="Local"))
    wait_for_signal(editor.saved)
    assert editor.preview_room((1,))
    _scene_reply(player, roomReady=True)
    failed = Mock()
    editor.roomFailed.connect(failed)
    editor.execute("deleteScene", dict(id=editor.sceneId, replacementId=original))
    wait_for_signal(editor.saved)
    failed.assert_not_called()
    assert editor.roomPreviewId and editor.roomReady


def _take_group(editor, player, slots=(1,)):
    assert editor.preview_room(slots, video_slots=frozenset(slots))
    _scene_reply(player, roomReady=True)
    assert editor.take_room()
    _scene_reply(player, roomReady=True)
    assert editor.roomLive


def test_room_overrides_follow_confirmed_media_and_return_on_the_same_epoch(operator):
    editor, player, executor, _ = operator
    editor.execute("setEntryActions", dict(id=editor.document["mediaId"], entryActions=[]))
    wait_for_signal(editor.saved)
    room = editor.roomEditor
    people, media, pip = [scene["id"] for scene in room.document["scenes"]]
    player.projecting = True
    editor.set_room_output(True)
    _scene_reply(player)
    previous = editor.desiredProjection, editor.desiredProgram
    player.visual_state = True
    editor._media_changed()
    _scene_reply(player)
    app_media = editor.document["mediaId"]
    assert editor.take("projection", previous[1])
    if editor.busy:
        wait_for_signal(editor.saved)
    _scene_reply(player)
    _take_group(editor, player, (1, 2, 3, 4))
    session = editor.roomPreviewId
    assert room.programId == media
    assert room.take("program", pip)
    command = player.engine.commands[-1]
    assert command["programId"] == command["liveId"] == ROOM_SCENE_PREFIX + pip
    assert command["roomId"] == session
    assert room.programId == media
    _scene_reply(player, roomReady=True)
    assert room.programId == pip
    editor._media_changed()
    player.epoch += 1
    player.visual_state = None
    editor._media_changed()
    assert room.desiredProgram == pip
    player.visual_state = True
    editor._media_changed()
    _scene_reply(player, roomReady=True)
    assert room.programId == media
    player.visual_state = False
    editor._media_changed()
    _scene_reply(player, roomReady=True)
    assert room.programId == people
    player.visual_state = True
    player.epoch += 1
    editor._media_changed()
    _scene_reply(player, roomReady=True)
    assert room.take("program", pip)
    _scene_reply(player, roomReady=True)
    editor.return_room()
    returning = player.engine.commands[-1]
    assert returning["liveId"] == returning["programId"] == app_media
    assert editor.routesLocked and not room.take("program", people)
    _scene_reply(player, roomReady=True)
    editor.clear_room()
    assert not room.programId
    executor.recall.assert_not_called()


def _assign_room_preset(room):
    room.execute("addLayer", dict(kind="camera", sourceId="front", name="Interpreter"))
    wait_for_signal(room.saved)
    room.execute(
        "setEntryActions",
        dict(id=room.sceneId, entryActions=[dict(presetId="wide", timeoutMs=4000, onTimeout="keep_current")]),
    )
    wait_for_signal(room.saved)
    assert not room.error


@pytest.mark.parametrize("visual", [False, True])
def test_room_disabling_automation_after_ptz_rejection_keeps_both_outputs_on_air(operator, visual):
    editor, player, executor, _ = operator
    room = editor.roomEditor
    target = room.document["mediaId"]
    room.selectScene(target)
    _assign_room_preset(room)
    player.projecting = True
    editor.set_room_output(True)
    _scene_reply(player)
    _take_group(editor, player)
    prior = room.programId
    executor.recall.side_effect = [failed := Future()]
    if visual:
        player.visual_state = True
        editor._media_changed()
    else:
        assert room.take("program", target)
        wait_for_signal(room.saved)
    assert player.engine.commands[-1]["prepareId"] == room.renderId(target)
    _scene_reply(player, roomReady=True, preparedId=room.renderId(target))
    _finish_recall(failed, PtzRecallStatus.FAILED)
    _scene_reply(player, roomReady=True)
    assert room.error == "entry" and room.programId == room.liveId == prior

    room.execute("setAutomatic", {"enabled": False})
    wait_for_signal(room.saved)
    assert not room.error
    assert not room.document["automatic"]
    assert room.document["programId"] == room.document["baseId"] == prior
    _scene_reply(player, roomReady=True)
    assert editor.roomLive and room.programId == room.liveId == prior
    executor.recall.assert_called_once()


def test_camera_references_are_local_but_live_status_is_shared(operator):
    editor, player, _, _ = operator
    room = editor.roomEditor
    app_scene = next(s for s in editor.document["scenes"] if s["id"] == editor.document["baseId"])
    room.execute("addLayer", dict(kind="camera", sourceId="front", name="Interpreter"))
    wait_for_signal(room.saved)
    editor.set_room_output(True)
    _scene_reply(player, projectionCameras=[], programCameras=["front"], errors={"front": "camera_no_frames"})
    for view, scene in ((editor, app_scene), (room, room.scene)):
        diagnostic = view.property("cameraDiagnostics")["front"]
        assert diagnostic["scenes"] == [scene["name"]]
        assert diagnostic["program"] and not diagnostic["projection"]
        assert diagnostic["error"] == "camera_no_frames"
    player.engine.sceneEvent.emit(dict(type="scene_offline"))
    for view in (editor, room):
        assert not view.property("cameraDiagnostics")["front"]["program"]


@pytest.mark.parametrize("outcome", ["success", "refused", "revoked", "camera_failure"])
def test_take_with_shared_ptz_prepares_both_destinations_once(operator, outcome):
    editor, player, executor, _ = operator
    room = editor.roomEditor
    _assign_room_preset(room)
    player.projecting = True
    editor.set_room_output(True)
    _scene_reply(player)
    if outcome == "camera_failure":
        editor.enableProgram(True)
        wait_for_signal(editor.saved)
        _scene_reply(player)
    prior = editor.liveId, editor.programId
    assert editor.preview_room((1,), video_slots=frozenset({1}))
    _scene_reply(player, roomReady=True)
    executor.recall.assert_not_called()
    executor.recall.side_effect = [future := Future()]
    assert editor.take_room()
    preparing = player.engine.commands[-1]
    assert (preparing["liveId"], preparing["programId"]) == prior
    target = ROOM_SCENE_PREFIX + room.sceneId
    assert preparing["prepareId"] == target
    _scene_reply(player, roomReady=True, preparedId=target)
    assert not editor.roomLive
    executor.recall.assert_called_once()
    if outcome == "camera_failure":
        player.engine.sceneEvent.emit(dict(type="program_status", state="failed", error="device"))
    if outcome == "revoked":
        editor.clear_room()
        _finish_recall(future)
        assert not editor.roomPreviewId
    elif outcome == "refused":
        _finish_recall(future, PtzRecallStatus.FAILED)
        assert editor.roomReady and not editor.routesLocked
    else:
        _finish_recall(future)
        _scene_reply(player, roomReady=True)
        assert editor.roomLive and room.programId == room.sceneId
        assert editor.liveId == editor.programId == target
        assert "front" in editor.ptzService.live
        editor.return_room()
    restored = player.engine.commands[-1]
    assert (restored["liveId"], restored["programId"]) == prior
    executor.recall.assert_called_once()


def test_return_prepares_application_preset_and_holds_room_on_failure(operator):
    editor, player, executor, _ = operator
    app = editor.document["mediaId"]
    editor.execute("setRoutes", dict(baseId=editor.desiredProgram, programId=app))
    wait_for_signal(editor.saved)
    player.projecting = True
    editor.set_room_output(True)
    _scene_reply(player)
    prior = editor.liveId, editor.programId
    _take_group(editor, player)
    room = editor.programId
    executor.recall.side_effect = [failed := Future(), retry := Future()]
    for future in (failed, retry):
        editor.return_room()
        command = player.engine.commands[-1]
        assert command["liveId"] == command["programId"] == room
        assert command["prepareId"] == app
        _scene_reply(player, roomReady=True, preparedId=app)
        if future is failed:
            _finish_recall(future, PtzRecallStatus.FAILED)
            _scene_reply(player, roomReady=True)
            assert editor.roomLive and editor.routesLocked and not editor.roomEditor.routesLocked
        else:
            _finish_recall(future)
    restored = player.engine.commands[-1]
    assert (restored["liveId"], restored["programId"]) == prior
    assert executor.recall.call_count == 2


def test_room_and_application_cards_share_the_private_feed_budget(operator):
    editor, _, _, _ = operator
    room = editor.roomEditor
    with patch("solin.features.scenes.presenter.MAX_FEEDS", 3):
        full = editor.bindFeed(editor.sceneId, "full", 960, 540, False)
        assert full
        assert editor.thumbnailCapacity == room.thumbnailCapacity == 2
        thumb = room.bindFeed(room.sceneId, "room", 320, 180, True)
        assert thumb and editor.thumbnailCapacity == 1
        assert room.thumbnailCapacity == 2
        room.detachFeed(thumb)
        assert editor.thumbnailCapacity == 2
        editor.detachFeed(full)
        assert room.thumbnailCapacity == editor.thumbnailCapacity == 3


def test_failed_room_edit_keeps_authorized_output_and_can_retry(operator):
    editor, player, _, _ = operator
    player.projecting = True
    editor.set_room_output(True)
    _scene_reply(player)
    _take_group(editor, player)
    room = editor.roomEditor
    before = editor.roomPreviewId, room.programId
    media = room.document["mediaId"]
    assert room.take("program", media)
    wait_for_signal(room.saved)
    _scene_reply(
        player, roomReady=True, error="composition", liveId=editor.liveId, programId=editor.programId
    )
    assert editor.roomLive and (editor.roomPreviewId, room.programId) == before
    assert room.error == "composition"
    room.retry()
    _scene_reply(player, roomReady=True)
    assert editor.roomLive and room.programId == media
    assert not room.error


@pytest.mark.parametrize("app_auto,room_auto", [(True, False), (False, True), (True, True)])
def test_handoff_rechecks_the_same_paused_media_with_each_automation(operator, app_auto, room_auto):
    editor, player, executor, _ = operator
    room = editor.roomEditor
    app_media = editor.document["mediaId"]
    editor.execute("setEntryActions", dict(id=app_media, entryActions=[]))
    wait_for_signal(editor.saved)
    for view, enabled in ((editor, app_auto), (room, room_auto)):
        if not enabled:
            view.execute("setAutomatic", {"enabled": False})
            wait_for_signal(view.saved)
    player.projecting = True
    editor.set_room_output(True)
    _scene_reply(player)
    initial = (editor.desiredProjection, editor.desiredProgram)
    player.visual_state = True
    player.paused = True
    player.position = 8100
    editor._media_changed()
    _scene_reply(player)
    if app_auto:
        assert editor.take("program", initial[1])
        _scene_reply(player)
        assert editor.programId == initial[1]
    _take_group(editor, player)
    expected = room.document["mediaId" if room_auto else "baseId"]
    assert room.programId == room.liveId == expected
    if room_auto:
        pip = room.document["scenes"][-1]["id"]
        assert room.take("program", pip)
        _scene_reply(player, roomReady=True)
        assert room.programId == pip
    editor.return_room()
    _scene_reply(player, roomReady=True)
    editor.clear_room()
    _scene_reply(player)
    actual = (editor.liveId, editor.programId)
    assert actual == ((app_media, app_media) if app_auto else initial)
    assert player.paused and player.position == 8100
    if room_auto:
        expected_return = room.document["baseId"]
        room.execute("setAutomatic", {"enabled": False})
        wait_for_signal(room.saved)
        assert room.document["programId"] == room.document["baseId"] == expected_return
    assert all(cmd["action"] == "scenes" for cmd in player.engine.commands)
    executor.recall.assert_not_called()


def test_room_draft_and_cancel_leave_committed_outputs_intact(operator):
    editor, player, _, _ = operator
    room = editor.roomEditor
    player.projecting = True
    editor.set_room_output(True)
    _scene_reply(player)
    _take_group(editor, player)
    room.bindSurface("canvas", 640, 360)
    _scene_reply(player, roomReady=True)
    original = room.scene["layers"][0]
    room.selectLayer(original["id"])
    room.draft(original | {"width": 0.5})
    draft = player.engine.commands[-1]
    assert draft["action"] == "scene_draft" and draft["layer"]["id"] == ROOM_SCENE_PREFIX + original["id"]
    player.engine.sceneEvent.emit(dict(type="scene_result", serial=draft["serial"]))
    room.cancelDraft()
    cancel = player.engine.commands[-1]
    assert cancel["action"] == "scene_draft" and not cancel["layer"]
    player.engine.sceneEvent.emit(dict(type="scene_result", serial=cancel["serial"]))
    assert room.layer == original
    room.execute("updateLayer", dict(id=original["id"], width=0.5))
    wait_for_signal(room.saved)
    config = player.engine.commands[-1]
    assert config["programId"] == config["liveId"] == config["sceneId"]
    live = next(s for s in config["document"]["scenes"] if s["id"] == config["programId"])
    assert live["layers"][0]["width"] == 0.5
    _scene_reply(player, roomReady=True)
    assert room.programId == room.sceneId
