"""Profile and selection boundaries for manual camera operation."""

from concurrent.futures import Future
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QEvent, QEventLoop, QObject, QTimer
from PySide6.QtGui import QGuiApplication

from solin.core.cameras.ptz.engine import PtzControlKind, PtzControlResult, PtzRecallResult, PtzRecallStatus
from solin.core.tasks import Tasks
from solin.features.scenes import ptz
from tests.support.qt import dispose

_BINDING = dict(protocol="onvif", endpoint="https://camera.invalid/ptz", profileToken="hd", credentialRef="")
_LAYER = dict(kind="scene", sourceId="nested", id="root")
_DOC: dict = dict(
    scenes=[
        dict(
            id="nested",
            layers=[
                dict(kind="camera", sourceId="front"),
                dict(kind="camera", sourceId="rear"),
                dict(kind="camera", sourceId="front"),
            ],
        )
    ],
    cameras=[dict(id=key, ptz=_BINDING) for key in ("front", "rear")],
)


def test_entry_presets_follow_scene_sources_and_preserve_only_detached_assignments():
    cameras: list[dict] = [
        dict(
            id=key,
            name=key,
            ptz=_BINDING,
            presets=[dict(id=key + suffix, name=suffix) for suffix in ("1", "2")],
        )
        for key in ("front", "rear", "spare", "unused")
    ]
    doc = _DOC | {"cameras": cameras}
    scene = dict(layers=[_LAYER, dict(kind="camera", sourceId="front", visible=False)])
    choices = ptz.entry_cameras(doc, scene)
    assert sorted(c["id"] for c in choices) == ["front", "rear"]
    assert all(len(c["presets"]) == 2 and not c["detached"] for c in choices)
    scene["layers"] = scene["layers"][1:]
    scene["entryActions"] = [dict(presetId="spare2")]
    choices = ptz.entry_cameras(doc, scene)
    assert {c["id"] for c in choices} == {"front", "spare"}
    detached = next(c for c in choices if c["detached"])
    assert [p["id"] for p in detached["presets"]] == ["spare2"]


def _settled(kind, status=PtzRecallStatus.SUCCEEDED):
    future = Future()
    future.set_result(PtzControlResult("request", "front", kind, status))
    return future


@pytest.fixture
def controls(monkeypatch):
    app = QGuiApplication.instance() or QGuiApplication([])
    owner = QObject(app)
    tasks = Tasks(owner)
    executor = Mock()
    executor.move.return_value = _settled(PtzControlKind.MOVE)
    executor.stop.return_value = _settled(PtzControlKind.STOP)
    monkeypatch.setattr(ptz, "create_executor", lambda _: executor)
    service = ptz.PtzCoordinator("profile", tasks, owner)
    service.update(_DOC, [])
    presenter = service.create(owner)
    try:
        presenter.bind(_DOC, _LAYER)
        tasks.shutdown(cancel_pending=False)
        app.sendPostedEvents(tasks, QEvent.Type.MetaCall)
        yield presenter, executor
    finally:
        service.close()
        tasks.shutdown(cancel_pending=False)
        dispose(owner)


@pytest.mark.parametrize("interrupt", ["selection", "freeze", "close"])
def test_end_movement_on_the_original_camera(controls, interrupt):
    panel, executor = controls
    assert [camera["id"] for camera in panel.property("cameras")] == ["front", "rear"]
    executor.stop.assert_not_called()
    panel.move(0.1, 0, 0)
    assert panel.moving
    if interrupt == "selection":
        panel.selectCamera("rear")
    elif interrupt == "freeze":
        panel.service.freeze(True)
    else:
        panel.service.close()
    assert not panel.moving
    executor.stop.assert_called_once()
    assert executor.stop.call_args.kwargs["camera_source_id"] == "front"


def test_failed_move_stops_without_clearing_the_reason(controls):
    panel, executor = controls
    executor.move.return_value = _settled(PtzControlKind.MOVE, PtzRecallStatus.TIMED_OUT)
    panel.move(0.2, 0, 0)
    QGuiApplication.sendPostedEvents(panel, QEvent.Type.MetaCall)
    executor.stop.assert_called_once()
    QGuiApplication.sendPostedEvents(panel, QEvent.Type.MetaCall)
    assert not panel.moving
    assert panel.property("error") == "ptz_timeout"


@pytest.mark.parametrize(
    "code",
    ["ptz_authentication_failed", "ptz_authorization_failed", "ptz_credentials_not_found", "ptz_tls_failed"],
)
def test_protective_stop_preserves_safe_camera_failure(controls, code):
    panel, executor = controls
    pending = executor.move.return_value = Future()
    panel.move(0.2, 0, 0)
    pending.set_result(PtzControlResult("id", "front", PtzControlKind.MOVE, PtzRecallStatus.FAILED, code))
    QGuiApplication.sendPostedEvents(panel, QEvent.Type.MetaCall)
    executor.stop.assert_called_once()
    QGuiApplication.sendPostedEvents(panel, QEvent.Type.MetaCall)
    assert not panel.moving and panel.property("error") == code


@pytest.mark.parametrize("code", ["ptz_credentials_unavailable", "ptz_authentication_failed: private"])
def test_recall_exposes_only_recognized_failure_codes(controls, code):
    panel, executor = controls
    doc = _scene()
    panel.service.update(doc, [])
    panel.bind(doc, _LAYER)
    pending = executor.recall.return_value = Future()
    panel.recall("front-wide")
    pending.set_result(PtzRecallResult("id", "front", "front-wide", PtzRecallStatus.FAILED, code))
    QGuiApplication.sendPostedEvents(panel, QEvent.Type.MetaCall)
    assert panel.property("error") == ("ptz_failed" if "private" in code else code)


def test_stop_remains_available_after_a_lost_acknowledgement(controls):
    panel, executor = controls
    panel.move(0, 0, 1)
    executor.stop.return_value = _settled(PtzControlKind.STOP, PtzRecallStatus.TIMED_OUT)
    panel.stop()
    QGuiApplication.sendPostedEvents(panel, QEvent.Type.MetaCall)
    assert panel.error
    executor.stop.return_value = _settled(PtzControlKind.STOP)
    panel.stop()
    QGuiApplication.sendPostedEvents(panel, QEvent.Type.MetaCall)
    assert executor.stop.call_count == 2
    assert not panel.error


@pytest.mark.parametrize(
    "used, expected",
    [(["001", "3"], "2"), (list(map(str, range(1, 128))), "0"), (list(map(str, range(128))), "")],
)
def test_quick_store_uses_free_visca_slot_and_skips_name_collisions(controls, used, expected):
    panel, executor = controls
    binding = dict(protocol="visca_ip", host="camera.invalid", port=52381, transport="udp")
    presets = [dict(id=token, remoteToken=token, name="View 3", position=None) for token in used]
    presets[0]["name"] = "Stage"
    camera = dict(_DOC["cameras"][0], ptz=binding, presets=presets)
    panel.service.update(_DOC | {"cameras": [camera]}, [])
    saved = []
    panel.service.stored.connect(saved.append)
    executor.store_preset.return_value = _settled(PtzControlKind.STORE_PRESET, PtzRecallStatus.FAILED)
    panel.storeCurrent("View %1")
    if not expected:
        executor.store_preset.assert_not_called()
        assert not panel.busy
        return
    preset = executor.store_preset.call_args.kwargs["preset"]
    assert preset.remote_token == expected and preset.name == "View 4"
    panel.storeCurrent("View %1")
    executor.store_preset.assert_called_once()
    QGuiApplication.sendPostedEvents(panel, QEvent.Type.MetaCall)
    assert not saved and not panel.busy
    executor.store_preset.return_value = _settled(PtzControlKind.STORE_PRESET)
    panel.storeCurrent("View %1")
    QGuiApplication.sendPostedEvents(panel, QEvent.Type.MetaCall)
    assert saved[0]["preset"]["remoteToken"] == expected


def test_speed_survives_view_recreation_but_is_isolated_between_sessions(controls):
    panel, executor = controls
    service = panel.service
    panel.setSpeed(95)
    panel.close()
    owner = QObject()
    reopened = service.create(owner)
    reopened.bindScene("nested")
    for value in (0, 99, 105):
        reopened.setSpeed(value)
    assert reopened.property("speed") == 95
    other = ptz.PtzCoordinator("other", Mock(), owner)
    other.update(_DOC, [])
    fresh = other.create(owner)
    fresh.bindScene("nested")
    assert fresh.property("speed") == 50
    executor.move.assert_not_called()
    other.close()
    reopened.close()


def test_workspace_preset_limit_blocks_new_hardware_writes_but_allows_edits(controls):
    panel, executor = controls
    doc = _scene()
    doc["cameras"][1]["presets"] = [
        dict(id=str(i), name=str(i), remoteToken=str(i), position=None) for i in range(511)
    ]
    panel.service.update(doc, [])
    executor.create_preset.return_value = Future()
    panel.storeCurrent("View %1")
    executor.create_preset.assert_not_called()
    executor.store_preset.return_value = Future()
    panel.store("New", "explicit", "")
    executor.store_preset.assert_not_called()
    panel.store("Updated", "wide", "front-wide")
    executor.store_preset.assert_called_once()


def test_late_hardware_reply_cannot_write_to_a_different_camera(controls):
    panel, executor = controls
    saved = []
    panel.service.stored.connect(saved.append)
    pending = Future()
    executor.create_preset.return_value = pending
    panel.store("Stage", "", "")
    assert panel.busy
    panel.selectCamera("rear")
    executor.cancel.assert_called_once_with(pending)
    pending.set_result(
        PtzControlResult(
            "request", "front", PtzControlKind.CREATE_PRESET, PtzRecallStatus.SUCCEEDED, preset_token="new"
        )
    )
    QGuiApplication.sendPostedEvents(panel, QEvent.Type.MetaCall)
    assert not saved
    assert not panel.busy


def _scene(*policies: str) -> dict:
    cameras: list[dict] = [
        dict(
            camera,
            name=camera["id"],
            presets=[dict(id=camera["id"] + "-wide", name="Wide", remoteToken="wide", position=None)],
        )
        for camera in _DOC["cameras"]
    ]
    actions = [
        dict(presetId=camera["id"] + "-wide", timeoutMs=500 + i * 500, onTimeout=policy)
        for i, (camera, policy) in enumerate(zip(cameras, policies, strict=False))
    ]
    return dict(
        cameras=cameras, scenes=[*_DOC["scenes"], dict(id="show", layers=[_LAYER], entryActions=actions)]
    )


def _reply(future, camera="front", status=PtzRecallStatus.SUCCEEDED):
    future.set_result(PtzRecallResult("id", camera, camera + "-wide", status))
    QGuiApplication.sendPostedEvents(None, QEvent.Type.MetaCall)


def test_independent_views_share_live_protection_and_cannot_renew_over_each_other(controls):
    editor, executor = controls
    service = editor.service
    doc = _scene()
    service.update(doc, [])
    editor.bind(doc, _LAYER)
    owner = QObject()
    quick = service.create(owner)
    quick.bindScene("show")
    quick.selectCamera("rear")
    assert editor.property("camera")["id"] == "front"
    editor.move(0, 1, 0)
    quick.move(0, 0, 1)
    assert editor.moving and quick.moving
    service.update(doc, ["show", "nested"])
    assert not editor.moving and not quick.moving
    assert executor.stop.call_count == 2
    quick.selectCamera("front")
    editor.move(0, 1, 0)
    assert editor.confirmation and not editor.moving
    editor.confirm(False)
    editor.move(0, 1, 0)
    editor.confirm(True)
    assert not editor.moving  # never replay the press that opened the dialog
    quick.move(0, 1, 0)
    assert quick.moving
    editor.move(0, 1, 0)
    assert not editor.moving
    service.update(doc, ["show"])
    assert quick.moving
    dispose(owner)
    assert executor.stop.call_count == 3
    editor.move(0, 1, 0)
    assert editor.moving
    editor.stop()
    service.update(doc, [])
    service.update(doc, ["nested"])
    editor.move(0, 1, 0)
    assert editor.confirmation and not editor.moving


def test_live_recall_requires_each_confirmation_and_invalidates_on_rebind(controls):
    panel, executor = controls
    doc = _scene()
    panel.service.update(doc, ["nested"])
    panel.bind(doc, _LAYER)
    panel.recall("front-wide")
    executor.recall.assert_not_called()
    panel.selectCamera("rear")
    panel.confirm(True)
    executor.recall.assert_not_called()
    panel.selectCamera("front")
    for i in range(2):
        executor.recall.return_value = pending = Future()
        panel.recall("front-wide")
        assert panel.confirmation and executor.recall.call_count == i
        panel.confirm(True)
        _reply(pending)
    assert executor.recall.call_count == 2


@pytest.mark.parametrize("policy,allowed", [("take_anyway", True), ("keep_current", False)])
def test_only_prepared_takes_recall_once_per_reachable_camera_and_wait_for_all(controls, policy, allowed):
    panel, executor = controls
    doc = _scene(policy, "keep_current")
    panel.service.update(doc, ["nested"])
    panel.bind(doc, _LAYER)
    first, second = Future(), Future()
    executor.recall.side_effect = [first, second]
    results = []
    executor.recall.assert_not_called()
    panel.service.take("show", results.append)
    timeouts = {c.kwargs["camera_source_id"]: c.kwargs["timeout_ms"] for c in executor.recall.call_args_list}
    assert executor.recall.call_count == 2
    assert 0 < timeouts["front"] <= 500
    assert 0 < timeouts["rear"] <= 1000
    _reply(first, status=PtzRecallStatus.TIMED_OUT)
    assert not results
    _reply(second, "rear")
    assert results == [allowed]


@pytest.mark.parametrize("policy,allowed", [("take_anyway", True), ("keep_current", False)])
def test_detached_presets_never_move_a_camera(controls, policy, allowed):
    panel, executor = controls
    doc = _scene(policy)
    doc["scenes"][1]["layers"] = []
    panel.service.update(doc, [])
    results = []
    panel.service.take("show", results.append)
    assert results == [allowed]
    executor.recall.assert_not_called()


@pytest.mark.parametrize("end", ["replace", "cancel", "freeze", "close"])
def test_cancelled_take_ignores_late_completion(controls, end):
    panel, executor = controls
    service = panel.service
    service.update(_scene("keep_current"), [])
    results = []
    executor.recall.return_value = pending = Future()
    service.take("show", results.append)
    if end == "replace":
        service.take("nested", results.append)
    elif end == "cancel":
        service.cancel_take()
    elif end == "freeze":
        service.freeze(True)
    else:
        service.close()
    executor.cancel.assert_called_once_with(pending)
    _reply(pending)
    assert results == ([True] if end == "replace" else [])


def test_preparation_gate_ignores_selection_projection_and_stale_preparation(controls):
    from solin.features.scenes.program import ProgramGate

    panel, executor = controls
    doc = _scene("keep_current")
    panel.service.update(doc, [])
    gate = ProgramGate(panel.service, panel)
    gate.request("show", "nested", doc["scenes"], operate=False)
    gate.prepared("show")
    gate.request("show", "nested", doc["scenes"], operate=True, retry=True)
    gate.prepared("nested")
    executor.recall.assert_not_called()
    executor.recall.return_value = request = Future()
    gate.prepared("show")
    gate.prepared("show")
    assert gate.selected == "nested"
    executor.recall.assert_called_once()
    _reply(request)
    assert gate.selected == "show" and not gate.pending


def _wait_for_take(service, results):
    loop = QEventLoop()
    timeout = QTimer(loop, singleShot=True)
    timeout.timeout.connect(loop.quit)

    def done(allowed):
        results.append(allowed)
        loop.quit()

    try:
        service.take("show", done)
        if not results:
            timeout.start(2500)
            loop.exec()
        assert results, "PTZ wait exceeded the configured deadline"
    finally:
        dispose(loop)


def test_nonresponsive_camera_expires_and_cannot_resolve_a_following_take(controls):
    panel, executor = controls
    panel.service.update(_scene("keep_current"), [])
    executor.recall.return_value = stalled = Future()
    results = []
    _wait_for_take(panel.service, results)
    executor.cancel.assert_called_once_with(stalled)
    assert results == [False]
    panel.service.take("nested", results.append)
    _reply(stalled)
    assert results == [False, True]


def test_wait_for_executor_is_bounded_and_late_start_cannot_move():
    app = QGuiApplication.instance() or QGuiApplication([])
    owner = QObject(app)
    tasks = Mock()
    service = ptz.PtzCoordinator("profile", tasks, owner)
    try:
        service.update(_scene("take_anyway"), [])
        results = []
        _wait_for_take(service, results)
        ready = tasks.start.call_args.args[1]
        executor = Mock()
        ready(executor)
        executor.recall.assert_not_called()
        assert results == [True]
    finally:
        service.close()
        dispose(owner)


@pytest.mark.parametrize("failure", ["mismatch", "exception", "rejected"])
def test_failed_recall_retains_program_and_releases_view(controls, failure):
    panel, executor = controls
    panel.service.update(_scene("keep_current"), [])
    executor.recall.return_value = pending = Future()
    if failure == "rejected":
        executor.recall.side_effect = ValueError
    results = []
    panel.service.take("show", results.append)
    if failure == "mismatch":
        _reply(pending, "rear")
    elif failure == "exception":
        pending.set_exception(RuntimeError())
        QGuiApplication.sendPostedEvents(None, QEvent.Type.MetaCall)
    assert results == [False] and not panel.busy


def test_prepared_take_interrupts_a_hold_and_reserves_only_its_own_camera(controls):
    panel, executor = controls
    service = panel.service
    service.update(_scene("keep_current"), [])
    panel.move(0, 1, 0)
    executor.recall.return_value = pending = Future()
    results = []
    service.take("show", results.append)
    executor.stop.assert_called_once()
    assert not panel.moving and panel.busy
    panel.move(0, 1, 0)
    executor.move.assert_called_once()
    panel.selectCamera("rear")
    panel.move(0, 1, 0)
    assert panel.moving
    _reply(pending)
    assert results == [True] and panel.moving


def test_quick_view_store_uses_its_own_target_and_the_shared_save_signal(controls):
    panel, executor = controls
    service = panel.service
    service.update(_scene(), [])
    quick = service.create(panel)
    quick.bindScene("show")
    quick.selectCamera("rear")
    saved = []
    service.stored.connect(saved.append)
    executor.create_preset.return_value = pending = Future()
    quick.store("Stage", "", "")
    assert quick.busy and not panel.busy
    assert not saved
    assert executor.create_preset.call_args.kwargs["camera_source_id"] == "rear"
    pending.set_result(
        PtzControlResult(
            "id", "rear", PtzControlKind.CREATE_PRESET, PtzRecallStatus.SUCCEEDED, preset_token="stage"
        )
    )
    QGuiApplication.sendPostedEvents(quick, QEvent.Type.MetaCall)
    assert len(saved) == 1
    assert saved[0]["cameraId"] == "rear" and saved[0]["preset"]["remoteToken"] == "stage"
    assert panel.property("camera")["id"] == "front"


def test_command_scope_rechecks_motion_and_live_permissions_without_a_window(controls):
    panel, executor = controls
    camera = dict(
        _DOC["cameras"][0], presets=[dict(id="front-wide", name="Wide", remoteToken="wide", position=None)]
    )
    doc = _DOC | {"cameras": [camera, _DOC["cameras"][1]]}
    panel.service.update(doc, ["nested"])
    assert not panel.execute("ptz.preset.2")
    assert panel.execute("ptz.nextCamera")
    assert panel.camera_id == "rear"
    assert not panel.execute("ptz.preset.1")
    assert panel.execute("ptz.previousCamera")
    assert panel.execute("ptz.preset.1")
    assert panel.confirmation["id"] == "front-wide"
    assert not panel.execute("ptz.nextCamera")
    executor.recall.assert_not_called()
    panel.confirm(False)
    panel.service.update(doc, [])
    panel.move(0.2, 0, 0)
    assert not panel.execute("ptz.nextCamera")
    assert panel.execute("ptz.stop")
    executor.stop.assert_called_once()
    panel.service.freeze(True)
    assert not panel.execute("ptz.preset.1")
    assert not panel.execute("ptz.nextCamera")
    assert not panel.execute("unknown")
