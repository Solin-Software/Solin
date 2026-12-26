"""Control cancellation, failure and decoder handoff without a native runtime."""

from concurrent.futures import CancelledError, ThreadPoolExecutor
from pathlib import Path
from queue import Queue
from threading import Event, Lock
from unittest.mock import Mock, patch

import pytest

from solin.core.media.sidecar import idle, idle_media
from solin.core.media.sidecar.idle import IdleProducer


def _runtime() -> Mock:
    runtime = Mock()
    lock = Lock()

    def atomic(scene, change, data):
        with lock:
            change(data, scene)

    runtime.ffi.callback.side_effect = lambda _: lambda callback: callback
    runtime.lib.obs_scene_atomic_update.side_effect = atomic
    return runtime


@pytest.mark.parametrize("kind", ["image", "video"])
def test_rejected_before_native_allocation(kind: str, tmp_path: Path) -> None:
    runtime = _runtime()
    producer = IdleProducer(runtime, str(tmp_path / "missing"), kind)
    cancelled = Event()
    cancelled.set()
    with pytest.raises(CancelledError):
        producer.prepare(cancelled)
    with pytest.raises(FileNotFoundError):
        producer.prepare(Event())
    producer.close()
    assert producer.source is None
    runtime.ob.Source.create_private.assert_not_called()


def test_one_five_second_budget_includes_preload_and_update_acknowledgement() -> None:
    runtime = _runtime()
    source = runtime.ob.Source.create_private.return_value
    producer = IdleProducer(runtime, __file__, "video")
    with patch.object(idle_media, "monotonic", return_value=10.0) as clock:

        def update(settings: dict) -> None:
            # The preload succeeds just within budget. The next acknowledgement is late.
            assert source.muted and source.volume == 0
            runtime.monitor.assert_called_once_with(source, enabled=False)
            clock.return_value = 14.9 if "local_file" in settings else 15.0
            runtime.lib.signal_handler_connect.call_args.args[2](None, None)

        source.update.side_effect = update
        with pytest.raises(TimeoutError):
            producer.prepare(Event())
    assert producer.source is None
    producer.close()
    producer.close()
    runtime.lib.signal_handler_disconnect.assert_called_once()
    source.release.assert_called_once()


@pytest.mark.parametrize("shutdown", [False, True])
def test_pending_update_cancels_without_losing_observer(shutdown: bool) -> None:
    runtime = _runtime()
    source = runtime.ob.Source.create_private.return_value
    pending, cancel = Event(), Event()
    source.update.side_effect = lambda _: pending.set()
    producer = IdleProducer(runtime, __file__, "video")
    with ThreadPoolExecutor(1) as executor:
        work = executor.submit(producer.prepare, cancel)
        assert pending.wait(2)
        if shutdown:
            producer.close()
        else:
            cancel.set()
        with pytest.raises(CancelledError):
            work.result(timeout=2)
    producer.close()
    runtime.lib.signal_handler_disconnect.assert_called_once_with(
        *runtime.lib.signal_handler_connect.call_args.args
    )
    source.release.assert_called_once()
    assert producer.source is None


def test_failed_disconnect_keeps_callback_and_source_owned_for_retry() -> None:
    runtime = _runtime()
    source = runtime.ob.Source.create_private.return_value
    producer = IdleProducer(runtime, __file__, "video")
    cancel = Event()
    source.update.side_effect = lambda _: cancel.set()
    with pytest.raises(CancelledError):
        producer.prepare(cancel)
    runtime.lib.signal_handler_disconnect.side_effect = [RuntimeError(), None]
    with pytest.raises(RuntimeError):
        producer.close()
    source.release.assert_not_called()
    producer.close()
    source.release.assert_called_once()


def test_cold_failure_preserves_still_and_reports_once_without_blocking_demand(tmp_path: Path) -> None:
    runtime = _runtime()
    path = tmp_path / "video.mp4"
    path.touch()
    producer = IdleProducer(runtime, str(path), "video")
    scene = runtime.ob.Scene.create_private.return_value
    decoder = runtime.ob.Source.create_private.return_value
    decoder.update.side_effect = lambda _: runtime.lib.signal_handler_connect.call_args.args[2](None, None)
    still, moving = Mock(), Mock()
    playing, retiring, resume = Event(), Event(), Event()
    errors: Queue[str] = Queue()
    producer.on_error = errors.put

    def retire() -> None:
        retiring.set()
        assert resume.wait(3)

    def add(source: Mock) -> Mock:
        if source is frame:
            return still
        playing.set()
        return moving

    scene.add.side_effect = add
    runtime.lib.obs_wait_for_destroy_queue.side_effect = retire
    frame = Mock()
    with patch.object(idle, "first_frame", return_value=frame):
        try:
            producer.prepare(Event())
            shared = producer.source
            producer.set_live(True)
            assert playing.wait(2)
            producer.set_live(False)
            assert retiring.wait(2)
            decoder.release.assert_called_once()
            path.unlink()
            producer.set_live(True)
            assert errors.empty()
            assert still.visible
            moving.remove.assert_called_once()
            resume.set()
            assert errors.get(timeout=2)
            assert producer.source is shared
            assert still.visible
        finally:
            resume.set()
            producer.close()
    assert errors.empty()
    frame.release.assert_called_once()
