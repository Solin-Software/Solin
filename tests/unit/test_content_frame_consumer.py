from __future__ import annotations

from collections import deque
import threading
import time
from types import SimpleNamespace

import pytest

from solin.core.projection.image_framing import ImageTransform
from solin.core.scenes import content_frame_channel, content_frame_consumer
from solin.core.scenes.content_frame_channel import ContentFrame, ContentImageFraming


class _Reader:
    def __init__(self, events: list[str]) -> None:
        self.frames: deque[ContentFrame] = deque()
        self.framing: tuple[int, ContentImageFraming] | None = None
        self.events = events
        self.second_read = threading.Event()
        self.read_count = 0

    def read_latest(self) -> ContentFrame | None:
        self.read_count += 1
        if self.read_count == 2:
            self.second_read.set()
        self.events.append("read")
        return self.frames.popleft() if self.frames else None

    def read_image_framing(self) -> tuple[int, ContentImageFraming] | None:
        return self.framing

    def close(self) -> None:
        self.events.append("reader closed")


class _Source:
    def __init__(self, events: list[str]) -> None:
        self.source = SimpleNamespace(showing=False)
        self.events = events
        self.uploads: list[tuple[int, bool]] = []
        self.block = False
        self.entered = threading.Event()
        self.resume = threading.Event()
        self.released = 0
        self.fail_release = False
        self.created_sources: list[_Source] = []

    def push_bgra(self, data, width, height, stride, *, reset=False) -> bool:
        assert (width, height, stride) == (2, 2, 8)
        self.uploads.append((data[0], reset))
        self.events.append("upload entered")
        if self.block:
            self.entered.set()
            self.resume.wait()
        self.events.append("upload completed")
        return data[0] != 99

    def release(self) -> None:
        if self.fail_release:
            raise RuntimeError("native callback removal failed")
        self.released += 1
        self.events.append("source released")


@pytest.fixture
def consumer(monkeypatch):
    events: list[str] = []
    reader = _Reader(events)
    source = _Source(events)
    sources = [source]
    source.created_sources = sources

    def create_source(*_):
        if instance._frame_source is None:
            return source
        candidate = _Source(events)
        sources.append(candidate)
        return candidate
    # Park the automatic pump; each scenario owns its explicit pumping threads.
    monkeypatch.setattr(content_frame_consumer, "_POLL_SECONDS", 60)
    monkeypatch.setattr(content_frame_channel, "SharedFrameChannelReader", lambda *_: reader)
    instance = content_frame_consumer.ContentFrameConsumer(
        None,
        {"handle_token": "unit-content", "width": 2, "height": 2},
        frame_source_factory=create_source,
    )
    threads: list[threading.Thread] = []
    errors: list[Exception] = []

    def run(call):
        def capture():
            try:
                call()
            except Exception as error:  # noqa: BLE001 - report worker assertions to pytest
                errors.append(error)

        thread = threading.Thread(target=capture)
        threads.append(thread)
        thread.start()
        return thread

    try:
        assert instance.start()
        yield instance, reader, source, events, run
    finally:
        source.resume.set()
        instance.stop()
        for thread in threads:
            thread.join(1)
            assert not thread.is_alive(), "Consumer test left a coordination thread alive"
        assert errors == []


def _frame(value: int, epoch: int, *, is_image: bool = False) -> ContentFrame:
    return ContentFrame(bytes([value]) * 16, 2, 2, 8, epoch, is_image=is_image)


@pytest.fixture
def pump_clock(monkeypatch):
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(content_frame_consumer, "time", SimpleNamespace(monotonic=lambda: clock.now))
    return clock


def test_same_image_updates_framing_without_upload_and_freezes_when_superseded(consumer, monkeypatch):
    instance, reader, source, _events, _run = consumer
    viewports = []

    class Viewport:
        def __init__(self, _ob, textures, *_args, **_kwargs):
            self.source = textures[0].owner.source
            self.targets = []
            self.frozen = False
            viewports.append(self)

        def set_target(self, transform, *, animate):
            self.targets.append((transform, animate))

        def freeze(self):
            self.frozen = True

        def release(self):
            source.release()

    instance._runtime = SimpleNamespace(ob=None)
    monkeypatch.setattr(content_frame_consumer, "LibobsImageFraming", Viewport)
    reader.frames.append(ContentFrame(bytes([1]) * 16, 2, 2, 8, 1, is_image=True))
    # The reader can see the new pixels while the transform metadata is mid-write.
    reader.framing = 2, ContentImageFraming(1, 2, 2, None, False)
    assert not instance.pump_once()
    assert instance.source_for_epoch(1) is None
    reader.framing = 4, ContentImageFraming(1, 2, 2, ImageTransform(1, 0, 0), False)
    assert instance.pump_once()
    assert instance.source_for_epoch(1) is source.source
    zoom = ImageTransform(2, 0.1, -0.2)
    reader.framing = 6, ContentImageFraming(1, 2, 2, zoom, True)
    reader.frames.append(_frame(1, 1, is_image=True))
    assert not instance.pump_once()
    assert viewports[0].targets == [(zoom, True)]
    assert source.uploads == [(1, True)]

    # An idle or native-video presentation may have no replacement BGRA frame.
    reader.framing = 8, ContentImageFraming(2, 2, 2, None, False)
    assert not instance.pump_once()
    assert viewports[0].frozen
    assert instance.source_for_epoch(1) is source.source
    assert source.released == 0


@pytest.mark.parametrize("raises", [False, True], ids=["upload-false", "upload-raises"])
def test_still_recovers_from_repeated_upload_failures_without_another_frame(
    consumer, monkeypatch, pump_clock, raises,
):
    instance, reader, source, _events, _run = consumer
    reader.frames.append(_frame(7, 1))
    assert instance.pump_once()
    image = _frame(11, 2, is_image=True)
    attempts = []

    def upload(candidate, frame, framing):
        attempts.append((frame, framing.transform))
        if len(attempts) > 2:
            return candidate
        if raises:
            raise RuntimeError("GPU upload failed")
        return None

    monkeypatch.setattr(instance, "_upload_image", upload)
    initial = ImageTransform(1, 0, 0)
    latest = ImageTransform(2, 0.1, 0)
    reader.framing = 2, ContentImageFraming(2, 2, 2, initial, False)
    reader.frames.append(image)
    for _ in range(2):
        if raises:
            with pytest.raises(RuntimeError, match="GPU upload failed"):
                instance.pump_once()
        else:
            assert not instance.pump_once()
        assert instance.source_for_epoch(1) is source.source
        assert instance.source_for_epoch(2) is None
        pump_clock.now += 1
    reader.framing = 4, ContentImageFraming(2, 2, 2, latest, False)
    assert instance.pump_once()
    _, first_failed, second_failed, recovered = source.created_sources
    assert first_failed.released == second_failed.released == 1
    assert instance.source_for_epoch(2) is recovered.source
    assert not instance.pump_once()
    assert all(frame is image for frame, _ in attempts)
    assert [transform for _, transform in attempts] == [initial, initial, latest]


def test_duplicate_still_cannot_reset_bounded_upload_backoff(consumer, monkeypatch, pump_clock):
    instance, reader, source, _events, _run = consumer
    attempts = []

    def upload(*_args):
        attempts.append(pump_clock.now)
        return source if len(attempts) == 8 else None

    monkeypatch.setattr(instance, "_upload_image", upload)
    reader.framing = 2, ContentImageFraming(1, 2, 2, ImageTransform(1, 0, 0), False)
    reader.frames.append(_frame(11, 1, is_image=True))
    for expected in range(1, 8):
        assert not instance.pump_once()
        # A duplicate still cannot reset backoff or replace the retry payload.
        reader.frames.append(_frame(11, 1, is_image=True))
        assert not instance.pump_once()
        assert len(attempts) == expected
        if expected < 7:
            pump_clock.now += 0.3

    pump_clock.now += 0.1
    assert not instance.pump_once()
    assert len(attempts) == 7
    pump_clock.now += 0.2
    assert instance.pump_once()
    assert instance.source_for_epoch(1) is source.source


@pytest.mark.parametrize("replacement", ["still", "stream", "metadata"])
def test_new_presentation_supersedes_a_still_during_upload_backoff(
    consumer, monkeypatch, pump_clock, replacement,
):
    instance, reader, source, _events, _run = consumer
    attempts = []

    def upload(_source, frame, _framing):
        attempts.append(frame.media_epoch)
        return source if frame.media_epoch == 2 else None

    monkeypatch.setattr(instance, "_upload_image", upload)
    transform = ImageTransform(1, 0, 0)
    reader.framing = 2, ContentImageFraming(1, 2, 2, transform, False)
    reader.frames.append(_frame(11, 1, is_image=True))
    assert not instance.pump_once()

    is_still = replacement == "still"
    reader.framing = 4, ContentImageFraming(2, 2, 2, transform if is_still else None, False)
    if replacement != "metadata":
        reader.frames.append(_frame(22, 2, is_image=is_still))
    assert instance.pump_once() == (replacement != "metadata")
    if replacement == "stream":
        assert source.uploads == [(22, True)]
    pump_clock.now += 1
    assert not instance.pump_once()
    assert attempts == ([1, 2] if is_still else [1])
    assert instance.source_for_epoch(1) is None


def test_epoch_deadline_expires_while_native_upload_is_blocked(consumer):
    instance, reader, source, _events, run = consumer
    reader.frames.append(_frame(1, 1))
    source.block = True
    run(instance.pump_once)
    assert source.entered.wait(1)
    result = []
    returned = threading.Event()

    def wait():
        result.append(instance.wait_for_epoch(1, deadline=time.monotonic() + 0.03))
        returned.set()

    run(wait)
    assert returned.wait(1), "Epoch deadline waited behind an unfinished native upload"
    assert result == [False]
    assert not source.resume.is_set()


def test_collection_does_not_wait_for_an_unfinished_native_upload(consumer):
    instance, reader, source, _events, run = consumer
    reader.frames.append(_frame(1, 1))
    source.block = True
    run(instance.pump_once)
    assert source.entered.wait(1)
    collected = threading.Event()

    def collect():
        instance.collect_unused_sources(())
        collected.set()

    run(collect)
    assert collected.wait(1), "Control-thread collection waited behind a native upload"
    assert not source.resume.is_set()
    assert source.released == 0


def test_stop_wakes_epoch_waiter_and_drains_upload_before_disposal(consumer):
    instance, reader, source, events, run = consumer
    reader.frames.append(_frame(1, 1))
    source.block = True
    pump_result = []
    run(lambda: pump_result.append(instance.pump_once()))
    assert source.entered.wait(1)
    waiter_started = threading.Event()
    waiter_returned = threading.Event()
    result = []

    def wait():
        waiter_started.set()
        result.append(instance.wait_for_epoch(1, deadline=time.monotonic() + 10))
        waiter_returned.set()

    run(wait)
    assert waiter_started.wait(1)
    stopped = threading.Event()

    def stop():
        instance.stop()
        stopped.set()

    run(stop)
    assert waiter_returned.wait(1), "Stop notification waited behind the native upload"
    assert result == [False]
    assert not stopped.is_set()
    assert "source released" not in events
    assert "reader closed" not in events
    source.resume.set()
    assert stopped.wait(1)
    assert pump_result == [False]
    assert events[-3] == "upload completed"
    assert set(events[-2:]) == {"source released", "reader closed"}
    assert not instance.pump_once()
    assert not instance.start()
    assert not instance.wait_for_epoch(1, deadline=time.monotonic() + 1)
    assert reader.read_count == 1
    instance.stop()
    assert events.count("source released") == events.count("reader closed") == 1


def test_detach_sources_stops_transport_and_transfers_uploaded_wrappers_without_double_release(
    consumer,
):
    instance, reader, first, events, _run = consumer
    reader.frames.append(_frame(1, 1))
    assert instance.pump_once()
    reader.frames.append(_frame(2, 2))
    assert instance.pump_once()
    second = first.created_sources[1]
    assert instance.source_for_epoch(2) is second.source
    pump_thread = instance._thread
    assert pump_thread is not None and pump_thread.is_alive()

    detached = instance.detach_sources()
    try:
        assert tuple(detached) == (first, second)
        assert first.uploads == [(1, True)] and second.uploads == [(2, True)]
        assert first.released == second.released == 0
        assert not pump_thread.is_alive()
        assert events.count("reader closed") == 1
        assert instance.source is None
        assert instance.source_for_epoch(2) is None
        assert not instance.wait_for_epoch(2, deadline=time.monotonic() + 1)

        read_count = reader.read_count
        reader.frames.append(_frame(3, 3))
        assert not instance.pump_once()
        assert not instance.start()
        assert reader.read_count == read_count
        assert list(reader.frames) == [_frame(3, 3)]

        instance.collect_unused_sources(())
        instance.stop()
        instance.stop()
        assert not instance.detach_sources()
        assert first.released == second.released == 0
        assert events.count("reader closed") == 1
    finally:
        for wrapper in detached:
            wrapper.release()

    instance.stop()
    assert first.released == second.released == 1
    assert events.count("source released") == 2
    assert events.count("reader closed") == 1


def test_concurrent_pumps_serialize_reader_and_upload_in_epoch_order(consumer):
    instance, reader, source, _events, run = consumer
    reader.frames.extend((_frame(1, 1), _frame(2, 2)))
    source.block = True
    results = []
    first = run(lambda: results.append(instance.pump_once()))
    assert source.entered.wait(1)
    second_started = threading.Event()

    def pump():
        second_started.set()
        results.append(instance.pump_once())

    second = run(pump)
    assert second_started.wait(1)
    assert not reader.second_read.wait(0.05), "Another reader advanced during the native upload"
    source.resume.set()
    first.join(1)
    second.join(1)
    assert not first.is_alive() and not second.is_alive()
    assert results == [True, True]
    assert [upload for item in source.created_sources for upload in item.uploads] == [
        (1, True), (2, True),
    ]
    assert source.uploads == [(1, True)]  # second epoch must not mutate the first texture
    assert instance.wait_for_epoch(2, deadline=time.monotonic() - 1)
    assert not instance.wait_for_epoch(1, deadline=time.monotonic() + 1)


def test_failed_upload_and_stale_frames_never_publish_an_epoch(consumer):
    instance, reader, source, _events, _run = consumer
    assert not instance.wait_for_epoch(1, deadline=time.monotonic() - 1)
    for value, epoch, expected in (
        (1, 1, True), (2, 1, True), (3, 0, False), (99, 2, False), (4, 2, True),
    ):
        reader.frames.append(_frame(value, epoch))
        assert instance.pump_once() is expected
        if value == 99:
            assert not instance.wait_for_epoch(2, deadline=time.monotonic() - 1)
            assert instance.wait_for_epoch(1, deadline=time.monotonic() - 1)
    assert [upload for item in source.created_sources for upload in item.uploads] == [
        (1, True), (2, False), (99, True), (4, True),
    ]
    assert source.uploads == [(1, True), (2, False)]
    assert source.created_sources[1].released == 1
    assert instance.wait_for_epoch(2, deadline=time.monotonic() - 1)
    assert not instance.wait_for_epoch(1, deadline=time.monotonic() + 1)


def test_retired_epochs_wait_for_scene_and_showing_references(consumer):
    instance, reader, first, _events, _run = consumer
    reader.frames.append(_frame(1, 1))
    assert instance.pump_once()
    reader.frames.append(_frame(2, 2))
    assert instance.pump_once()
    second = first.created_sources[1]
    assert instance.source is second.source
    assert instance.source_for_epoch(1) is None
    assert instance.source_for_epoch(2) is second.source
    instance.collect_unused_sources((first.source,))
    assert first.released == second.released == 0
    first.source.showing = True
    instance.collect_unused_sources(())
    assert first.released == 0  # transition retained a scene from an earlier hydration
    first.source.showing = False
    instance.collect_unused_sources(())
    assert first.released == 1 and second.released == 0
    instance.collect_unused_sources(())
    instance.stop()
    assert first.released == second.released == 1
    assert instance.source_for_epoch(2) is None


def test_epoch_allocation_failure_preserves_current_picture_and_can_retry(consumer):
    instance, reader, first, _events, _run = consumer
    reader.frames.append(_frame(1, 1))
    assert instance.pump_once()
    factory = instance._frame_source_factory
    instance._frame_source_factory = lambda *_: None
    reader.frames.append(_frame(2, 2))
    assert not instance.pump_once()
    assert instance.source is first.source
    assert instance.source_for_epoch(1) is first.source
    assert first.uploads == [(1, True)] and first.released == 0
    instance._frame_source_factory = factory
    reader.frames.append(_frame(2, 2))
    assert instance.pump_once()
    assert instance.source_for_epoch(2) is first.created_sources[1].source


def test_same_epoch_stream_reuses_source_and_superseded_epochs_are_collected(consumer):
    instance, reader, first, _events, _run = consumer
    for epoch in range(1, 30):
        reader.frames.extend((_frame(1, epoch), _frame(2, epoch)))
        assert instance.pump_once() and instance.pump_once()
        instance.collect_unused_sources(())
        assert len(instance._sources) == 1
    assert len(first.created_sources) == 29
    assert all(source.uploads == [(1, True), (2, False)] for source in first.created_sources)
    assert sum(source.released for source in first.created_sources) == 28


def test_failed_unpublished_epoch_cleanup_keeps_callback_owner_for_retry(consumer):
    instance, reader, first, _events, _run = consumer
    reader.frames.append(_frame(1, 1))
    assert instance.pump_once()
    create = instance._frame_source_factory

    def failing_source(*args):
        candidate = create(*args)
        candidate.fail_release = True
        return candidate

    instance._frame_source_factory = failing_source
    reader.frames.append(_frame(99, 2))
    assert not instance.pump_once()
    candidate = first.created_sources[1]
    assert candidate.released == 0 and candidate in instance._sources

    instance.collect_unused_sources(())
    assert candidate in instance._sources and candidate.released == 0
    candidate.fail_release = False
    instance.collect_unused_sources(())
    assert candidate not in instance._sources and candidate.released == 1
    assert instance.source_for_epoch(1) is first.source


def test_failed_retired_epoch_cleanup_keeps_wrapper_until_success(consumer):
    instance, reader, first, _events, _run = consumer
    reader.frames.extend((_frame(1, 1), _frame(2, 2)))
    assert instance.pump_once() and instance.pump_once()
    first.fail_release = True
    instance.collect_unused_sources(())
    assert first in instance._sources and first.released == 0
    first.fail_release = False
    instance.collect_unused_sources(())
    assert first not in instance._sources and first.released == 1
    instance.collect_unused_sources(())
    assert first.released == 1


def test_stop_transfers_failed_native_cleanup_for_owner_retry(consumer):
    instance, _reader, first, _events, _run = consumer
    first.fail_release = True
    pending = instance.stop()
    assert pending == (first,) and first.released == 0
    assert not instance.detach_sources()
    first.fail_release = False
    for wrapper in pending:
        wrapper.release()
    assert first.released == 1
