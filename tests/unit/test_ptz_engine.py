"""Bounded execution, cancellation and stop ordering without a device."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from itertools import count
from threading import Event
from unittest.mock import Mock

import pytest

from solin.core.cameras.ptz.engine import PtzControlKind as Kind
from solin.core.cameras.ptz.engine import (
    PtzExecutionError,
    PtzExecutor,
)
from solin.core.cameras.ptz.engine import PtzRecallStatus as Status
from solin.core.cameras.ptz.model import CameraPreset, OnvifPtzBinding, PtzProtocol

BINDING = OnvifPtzBinding("https://camera.invalid/ptz", "main")


def _executor(adapter, **options):
    ids = count()
    adapter.protocol = PtzProtocol.ONVIF
    return PtzExecutor({adapter.protocol: adapter}, request_id_factory=lambda: str(next(ids)), **options)


def _recall(executor, camera="one", preset="wide"):
    return executor.recall(
        camera_source_id=camera,
        binding=BINDING,
        preset=CameraPreset(preset, camera, preset, "1"),
        timeout_ms=3000,
    )


def test_only_latest_pending_recall_runs_and_callback_can_cancel_it():
    entered, release = Event(), Event()

    def block(request, cancellation):
        entered.set()
        assert release.wait(3)

    adapter = Mock()
    adapter.recall.side_effect = block
    with closing(_executor(adapter)) as executor:
        first = _recall(executor)
        assert entered.wait(1)
        second = _recall(executor, preset="second")
        second.add_done_callback(lambda _: executor.cancel(first))
        third = _recall(executor, preset="third")
        assert second.result(1).error_code == "ptz_recall_superseded"
        release.set()
        assert first.result(1).status is Status.CANCELLED
        assert third.result(1).succeeded
        assert [call.args[0].preset.id for call in adapter.recall.call_args_list] == ["wide", "third"]


def test_camera_limit_is_independent_from_cancellation_and_released_after_completion():
    entered = {"one": Event(), "two": Event()}
    release = Event()

    def block(request, cancellation):
        camera = request.camera_source_id
        if camera in entered:
            entered[camera].set()
            if camera == "one":
                assert cancellation.wait(3)
            else:
                assert release.wait(3)

    adapter = Mock()
    adapter.recall.side_effect = block
    with closing(_executor(adapter, maximum_parallel_cameras=2, maximum_camera_lanes=2)) as executor:
        one, two = _recall(executor), _recall(executor, "two")
        assert all(event.wait(1) for event in entered.values())
        assert _recall(executor, "three").result(1).status is Status.BUSY
        executor.cancel(one)
        assert one.result(1).error_code == "ptz_recall_cancelled"
        assert not two.done()
        assert _recall(executor, "three").result(1).succeeded
        release.set()
        assert two.result(1).succeeded


def test_deadman_stops_an_unattended_move():
    stopped = Event()

    def control(request, cancellation):
        if request.kind is Kind.STOP:
            stopped.set()

    adapter = Mock()
    adapter.control.side_effect = control
    with closing(_executor(adapter)) as executor:
        assert (
            executor.move(camera_source_id="one", binding=BINDING, pan=-1, deadman_ms=100).result(1).succeeded
        )
        assert stopped.wait(2)
    assert [call.args[0].kind for call in adapter.control.call_args_list] == [Kind.MOVE, Kind.STOP]


def test_stale_deadman_is_ignored_and_close_stops_latest_move(monkeypatch):
    timers = []

    def timer(delay, expire):
        timers.append(expire)
        return Mock()

    monkeypatch.setattr("solin.core.cameras.ptz.engine.threading.Timer", timer)
    adapter = Mock()
    executor = _executor(adapter)
    for speed in (0.2, 0.5):
        assert executor.move(camera_source_id="one", binding=BINDING, zoom=speed).result(1).succeeded
    timers[0]()
    assert adapter.control.call_count == 2
    with ThreadPoolExecutor(1) as pool:
        pool.submit(executor.close).result(2)
    timers[1]()
    executor.close()
    assert [call.args[0].kind for call in adapter.control.call_args_list] == [Kind.MOVE, Kind.MOVE, Kind.STOP]
    assert _recall(executor).result(1).error_code == "ptz_executor_closed"


def test_release_survives_a_queued_preset_and_late_move_reply():
    entered, release = Event(), Event()
    order = []

    def control(request, cancellation):
        order.append(request.kind)
        if request.kind is Kind.MOVE:
            entered.set()
            assert release.wait(3)
        return "token"

    adapter = Mock()
    adapter.control.side_effect = control
    with closing(_executor(adapter)) as executor:
        move = executor.move(camera_source_id="one", binding=BINDING, tilt=1, deadman_ms=5000)
        assert entered.wait(1)
        stop = executor.stop(camera_source_id="one", binding=BINDING)
        store = executor.create_preset(camera_source_id="one", binding=BINDING, name="Wide")
        release.set()
        assert move.result(1).status is Status.CANCELLED
        assert stop.result(1).succeeded
        assert store.result(1).preset_token == "token"
    assert order == [Kind.MOVE, Kind.STOP, Kind.CREATE_PRESET]


def test_close_discards_pending_work_and_suppresses_late_tokens():
    started, release = Event(), Event()

    def create(request, cancellation):
        started.set()
        assert release.wait(3)
        return "stale"

    adapter = Mock()
    adapter.control.side_effect = create
    executor = _executor(adapter)
    current = executor.create_preset(camera_source_id="one", binding=BINDING, name="Wide")
    assert started.wait(1)
    pending = _recall(executor)
    executor.close()
    release.set()
    result = current.result(1)
    assert not result.preset_token and result.error_code == "ptz_executor_closed"
    assert pending.result(1).error_code == "ptz_executor_closed"
    adapter.recall.assert_not_called()


def test_elapsed_deadline_includes_queue_and_late_result():
    entered, release = Event(), Event()
    now = 0.0

    def block(request, cancellation):
        entered.set()
        assert release.wait(3)
        return "late"

    adapter = Mock()
    adapter.control.side_effect = block
    with closing(_executor(adapter, maximum_parallel_cameras=1, clock=lambda: now)) as executor:
        first = executor.create_preset(camera_source_id="one", binding=BINDING, name="Near")
        assert entered.wait(1)
        second = _recall(executor, "two")
        now = 4.0
        release.set()
        assert first.result(1).error_code == "ptz_control_timeout"
        assert not first.result().preset_token
        assert second.result(1).status is Status.TIMED_OUT
        adapter.recall.assert_not_called()


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        (TimeoutError(), "ptz_recall_timeout"),
        (PtzExecutionError("ptz_authentication_failed"), "ptz_authentication_failed"),
        (KeyError("secret"), "ptz_recall_failed"),
    ],
)
def test_adapter_failure_does_not_leak_or_poison_lane(failure, code):
    adapter = Mock()
    adapter.recall.side_effect = [failure, None]
    with closing(_executor(adapter)) as executor:
        result = _recall(executor).result(1)
        assert result.error_code == code and "secret" not in repr(result)
        assert _recall(executor).result(1).succeeded


def test_preset_storage_token_contract():
    adapter = Mock()
    adapter.control.return_value = None
    with closing(_executor(adapter)) as executor:
        result = executor.create_preset(camera_source_id="one", binding=BINDING, name="Wide").result(1)
        assert result.error_code == "ptz_preset_token_missing"
        preset = CameraPreset("id", "one", "Wide", "12")
        stored = executor.store_preset(camera_source_id="one", binding=BINDING, preset=preset).result(1)
        assert stored.succeeded and stored.preset_token == "12"
        with pytest.raises(ValueError):
            executor.store_preset(camera_source_id="two", binding=BINDING, preset=preset)


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"pan": True},
        {"tilt": float("nan")},
        {"zoom": 1.1},
        {"pan": 1, "deadman_ms": 99},
        {"zoom": 1, "timeout_ms": 0},
    ],
)
def test_invalid_moves_never_start_io(kwargs):
    adapter = Mock()
    with closing(_executor(adapter)) as executor, pytest.raises((ValueError, TypeError)):
        executor.move(camera_source_id="one", binding=BINDING, **kwargs)
    adapter.control.assert_not_called()


def test_stop_cannot_be_starved_by_another_cameras_recall():
    entered, release = Event(), Event()

    def block(request, cancellation):
        entered.set()
        release.wait(3)

    adapter = Mock()
    adapter.recall.side_effect = block
    with closing(_executor(adapter, maximum_parallel_cameras=1)) as executor:
        assert (
            executor.move(camera_source_id="one", binding=BINDING, zoom=1, deadman_ms=5000)
            .result(1)
            .succeeded
        )
        try:
            recall = _recall(executor, "two")
            assert entered.wait(1)
            renewal = executor.move(camera_source_id="one", binding=BINDING, zoom=1, deadman_ms=5000)
            stop = executor.stop(camera_source_id="one", binding=BINDING)
            assert stop.result(1).succeeded
            assert renewal.result(1).status is Status.CANCELLED
        finally:
            release.set()
        assert recall.result(1).succeeded


def test_cancelling_stop_result_does_not_leave_the_camera_moving():
    entered, release = Event(), Event()

    def control(request, cancellation):
        if request.kind is Kind.MOVE:
            entered.set()
            release.wait(3)

    adapter = Mock()
    adapter.control.side_effect = control
    with closing(_executor(adapter)) as executor:
        executor.move(camera_source_id="one", binding=BINDING, zoom=1, deadman_ms=5000)
        assert entered.wait(1)
        stop = executor.stop(camera_source_id="one", binding=BINDING)
        executor.cancel(stop)
        release.set()
        assert stop.result(1).status is Status.CANCELLED
    assert [call.args[0].kind for call in adapter.control.call_args_list] == [Kind.MOVE, Kind.STOP]
