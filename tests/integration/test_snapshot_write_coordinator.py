from __future__ import annotations

import threading
import time

import pytest
from PySide6.QtCore import QCoreApplication

from solin.controllers.snapshot_write_coordinator import SnapshotWriteCoordinator
from solin.controllers.media_operation_coordinator import MediaOperationCoordinator
from solin.core.foundation.resource_keys import (
    child_folder_resource_claim,
    folder_resource_key,
)
from solin.core.foundation.resource_lanes import ResourceLaneRegistry
from solin.core.media.operations import MediaOperationPresentation, MediaOperationSpec


_APP = QCoreApplication.instance() or QCoreApplication([])


def _wait_until(predicate, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        QCoreApplication.processEvents()
        if time.monotonic() >= deadline:
            raise AssertionError("Timed out waiting for snapshot write")
        time.sleep(0.002)
    QCoreApplication.processEvents()


def test_latest_pending_snapshot_wins_and_write_runs_off_gui_thread() -> None:
    coordinator = SnapshotWriteCoordinator(debounce_ms=1)
    writes: list[tuple[int, int]] = []
    gui_thread = threading.get_ident()

    coordinator.request("playlists", lambda: writes.append((1, threading.get_ident())))
    coordinator.request("playlists", lambda: writes.append((2, threading.get_ident())))

    _wait_until(lambda: len(writes) == 1)

    assert writes[0][0] == 2
    assert writes[0][1] != gui_thread
    coordinator.shutdown()


def test_new_snapshot_during_inflight_write_is_persisted_after_it() -> None:
    coordinator = SnapshotWriteCoordinator(debounce_ms=0)
    release = threading.Event()
    writes: list[int] = []
    coordinator.request("meeting", lambda: (release.wait(1), writes.append(1)))
    QCoreApplication.processEvents()
    coordinator.request("meeting", lambda: writes.append(2))
    release.set()

    _wait_until(lambda: writes == [1, 2])

    coordinator.shutdown()


def test_immediate_recovery_snapshot_supersedes_pending_write() -> None:
    coordinator = SnapshotWriteCoordinator(debounce_ms=50)
    writes: list[str] = []
    completed: list[int] = []
    coordinator.writeCompleted.connect(
        lambda key, generation: completed.append(generation) if key == "meeting" else None
    )

    coordinator.request("meeting", lambda: writes.append("stale"))
    receipt = coordinator.request_critical("meeting", lambda: writes.append("current"))
    assert receipt.generation == 2
    _wait_until(lambda: bool(completed))

    assert writes == ["current"]
    assert completed == [2]
    coordinator.shutdown()


def test_immediate_recovery_snapshot_waits_for_inflight_write() -> None:
    coordinator = SnapshotWriteCoordinator(debounce_ms=0)
    started = threading.Event()
    release = threading.Event()
    writes: list[str] = []

    def stale_write() -> None:
        started.set()
        release.wait(1)
        writes.append("stale")

    coordinator.request("meeting", stale_write)
    _wait_until(started.is_set)
    threading.Timer(0.03, release.set).start()
    receipt = coordinator.request_critical("meeting", lambda: writes.append("current"))
    assert receipt.generation == 2
    assert not receipt.durable
    _wait_until(lambda: writes == ["stale", "current"])

    assert writes == ["stale", "current"]
    coordinator.shutdown()


def test_critical_write_does_not_block_gui_on_slow_storage() -> None:
    coordinator = SnapshotWriteCoordinator(debounce_ms=100)
    release = threading.Event()
    started = threading.Event()
    finished = []
    coordinator.writeCompleted.connect(
        lambda key, generation: finished.append((key, generation))
    )

    def slow_write() -> None:
        started.set()
        release.wait(2)

    try:
        before = time.monotonic()
        receipt = coordinator.request_critical("meeting", slow_write, wait_ms=20)
        elapsed = time.monotonic() - before

        assert receipt.generation == 1
        assert not receipt.durable
        assert elapsed < 0.15
        _wait_until(started.is_set)
        assert not finished
    finally:
        release.set()
        _wait_until(lambda: bool(finished))
        coordinator.shutdown()

    assert finished == [("meeting", 1)]


def test_superseded_write_failure_does_not_publish_a_stale_error() -> None:
    coordinator = SnapshotWriteCoordinator(debounce_ms=0)
    started = threading.Event()
    release = threading.Event()
    failures: list[tuple[str, int, str]] = []
    completed: list[tuple[str, int]] = []
    coordinator.writeFailed.connect(
        lambda key, generation, message: failures.append(
            (key, generation, message)
        )
    )
    coordinator.writeCompleted.connect(
        lambda key, generation: completed.append((key, generation))
    )

    def stale_write() -> None:
        started.set()
        release.wait(1)
        raise OSError("stale failure")

    coordinator.request("meeting", stale_write)
    _wait_until(started.is_set)
    coordinator.request("meeting", lambda: None)
    release.set()

    _wait_until(lambda: completed == [("meeting", 2)])

    assert failures == []
    coordinator.shutdown()


@pytest.mark.parametrize("automatically", [False, True])
def test_latest_failed_snapshot_can_be_retried_without_rebuilding_it(automatically: bool) -> None:
    coordinator = SnapshotWriteCoordinator(debounce_ms=0)
    attempts = 0
    completed: list[tuple[str, int]] = []
    manual_retries: list[bool] = []

    def writer() -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OSError("disk busy")

    def retry_after_first_failure(key: str, _generation: int, _message: str) -> None:
        if not manual_retries:
            manual_retries.append(coordinator.retry(key))

    coordinator.writeCompleted.connect(
        lambda key, generation: completed.append((key, generation))
    )
    if not automatically:
        coordinator.writeFailed.connect(retry_after_first_failure)

    try:
        coordinator.request("playlists", writer)
        _wait_until(lambda: completed == [("playlists", 1)])

        if not automatically:
            assert manual_retries == [True]
        assert attempts == 2
    finally:
        coordinator.shutdown()


def test_discarded_failure_cannot_retry_or_block_shutdown() -> None:
    coordinator = SnapshotWriteCoordinator(debounce_ms=0)
    failures: list[tuple[str, int]] = []

    def writer() -> None:
        raise OSError("rejected snapshot")

    def failed(key: str, generation: int, _error: str) -> None:
        coordinator.discard_failed(key, generation - 1)
        coordinator.discard_failed(key, generation)
        failures.append((key, generation))

    coordinator.writeFailed.connect(failed)
    coordinator.request("playlists", writer)
    try:
        _wait_until(lambda: bool(failures))
        assert failures == [("playlists", 1)]
        assert not coordinator.retry("playlists")
        assert coordinator.shutdown() == ()
    finally:
        coordinator.shutdown()


def test_flush_prioritizes_key_and_delivers_each_receipt_once() -> None:
    coordinator = SnapshotWriteCoordinator(debounce_ms=60_000)
    started = threading.Event()
    release = threading.Event()
    receipts: list[tuple[str, int]] = []
    writes: list[str] = []

    def other_writer() -> None:
        started.set()
        release.wait(2)
        writes.append("other")

    def written(key: str, generation: int) -> None:
        receipts.append((key, generation))
        if (key, generation) == ("playlists", 1):
            coordinator.request(key, lambda: writes.append("rollback"))

    coordinator.writeCompleted.connect(written)
    try:
        coordinator.request_critical("other", other_writer, wait_ms=0)
        assert started.wait(1)
        coordinator.request("unrelated", lambda: writes.append("unrelated"))
        coordinator.request("playlists", lambda: writes.append("playlists"))
        release.set()
        coordinator.flush_pending("playlists", wait_ms=1_000)

        assert writes == ["other", "playlists", "rollback"]
        assert receipts == [("other", 1), ("playlists", 1), ("playlists", 2)]
        _wait_until(lambda: bool(receipts and receipts[-1][0] == "unrelated"))
        assert receipts == [("other", 1), ("playlists", 1), ("playlists", 2), ("unrelated", 1)]
    finally:
        release.set()
        coordinator.shutdown()


def test_flush_timeout_leaves_the_inflight_receipt_to_normal_delivery() -> None:
    coordinator = SnapshotWriteCoordinator(debounce_ms=60_000)
    started = threading.Event()
    release = threading.Event()
    receipts: list[tuple[str, int]] = []
    coordinator.writeCompleted.connect(lambda key, generation: receipts.append((key, generation)))

    def writer() -> None:
        started.set()
        release.wait(2)

    try:
        coordinator.request("playlists", writer)
        coordinator.flush_pending("playlists", wait_ms=20)
        assert started.wait(1)
        assert not receipts
        release.set()
        _wait_until(lambda: bool(receipts))
        assert receipts == [("playlists", 1)]
    finally:
        release.set()
        coordinator.shutdown()


def test_child_work_and_root_mutation_share_the_same_resource_lane(tmp_path) -> None:
    lanes = ResourceLaneRegistry()
    snapshots = SnapshotWriteCoordinator(
        debounce_ms=0,
        resource_lanes=lanes,
    )
    operations = MediaOperationCoordinator(resource_lanes=lanes)
    snapshot_started = threading.Event()
    release_snapshot = threading.Event()
    operation_started = threading.Event()
    watched_root = tmp_path / "watched"
    playlist_folder = watched_root / "playlist"

    def write_snapshot() -> None:
        snapshot_started.set()
        release_snapshot.wait(1)

    snapshots.request(
        "playlist",
        write_snapshot,
        conflict_key=child_folder_resource_claim(playlist_folder),
    )
    _wait_until(snapshot_started.is_set)
    operations.submit(
        MediaOperationSpec(
            operation_id="copy",
            scope_id="playlist:test",
            operation_type="copy",
            conflict_key=folder_resource_key(watched_root),
            presentation=MediaOperationPresentation.BACKGROUND,
            runner=lambda _progress, _cancellation: operation_started.set(),
            commit=lambda _result: None,
        )
    )

    time.sleep(0.03)
    assert not operation_started.is_set()
    release_snapshot.set()
    _wait_until(operation_started.is_set)

    snapshots.shutdown()
    operations.shutdown()


def test_snapshot_shutdown_wait_is_bounded_for_a_stuck_writer() -> None:
    coordinator = SnapshotWriteCoordinator(debounce_ms=0)
    started = threading.Event()
    release = threading.Event()

    def stuck_writer() -> None:
        started.set()
        release.wait(1)

    coordinator.request("meeting", stuck_writer)
    _wait_until(started.is_set)
    before = time.monotonic()
    unfinished = coordinator.shutdown(wait_ms=20)
    elapsed = time.monotonic() - before
    release.set()

    assert unfinished == ("meeting",)
    assert elapsed < 0.2
