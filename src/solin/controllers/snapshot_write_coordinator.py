"""Latest-wins background persistence for immutable application snapshots."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import logging
import time

from PySide6.QtCore import QObject, QTimer, Signal, Slot

from solin.core.foundation.resource_keys import ResourceClaim
from solin.core.foundation.resource_lanes import ResourceLaneRegistry
from solin.core.foundation.thread_workers import (
    ThreadedWorkerPool,
    WorkerHandle,
)


log = logging.getLogger(__name__)
SnapshotWriter = Callable[[], None]
_RETRY_DELAYS_MS = (1_000, 2_000, 5_000, 10_000, 30_000)


@dataclass(frozen=True, slots=True)
class _WriteRequest:
    key: str
    generation: int
    writer: SnapshotWriter
    conflict_key: str | ResourceClaim


@dataclass(slots=True)
class _WriteRun:
    request: _WriteRequest
    error: BaseException | None = None


@dataclass(frozen=True, slots=True)
class _FailedWrite:
    request: _WriteRequest
    message: str


@dataclass(frozen=True, slots=True)
class SnapshotWriteReceipt:
    """The request is queued; ``durable`` confirms its writer already finished."""

    generation: int
    durable: bool


class SnapshotWriteCoordinator(QObject):
    """Coalesce writes by storage key and execute them serially off Qt."""

    writeCompleted = Signal(str, int)
    writeFailed = Signal(str, int, str)
    # Observe the queue after receipt handlers have had a chance to enqueue follow-up writes.
    writeAttemptFinished = Signal()
    _workerCompleted = Signal(object)

    def __init__(
        self,
        *,
        debounce_ms: int = 75,
        resource_lanes: ResourceLaneRegistry | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._debounce_ms = max(0, debounce_ms)
        self._resource_lanes = resource_lanes or ResourceLaneRegistry()
        self._worker_pool = ThreadedWorkerPool()
        self._pending: dict[str, _WriteRequest] = {}
        self._generations: dict[str, int] = {}
        self._failed: dict[str, _FailedWrite] = {}
        self._retry_attempts: dict[str, int] = {}
        self._inflight: tuple[_WriteRun, WorkerHandle] | None = None
        self._closing = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._drain)
        self._workerCompleted.connect(self._on_worker_completed)

    def request(
        self,
        key: str,
        writer: SnapshotWriter,
        *,
        conflict_key: str | ResourceClaim | None = None,
    ) -> int:
        if self._closing:
            return 0
        if not key or not callable(writer):
            raise ValueError("Snapshot writes require a key and writer")
        generation = self._generations.get(key, 0) + 1
        self._generations[key] = generation
        self._failed.pop(key, None)
        self._retry_attempts.pop(key, None)
        self._pending[key] = _WriteRequest(
            key,
            generation,
            writer,
            conflict_key or key,
        )
        if self._inflight is None:
            self._timer.start(self._debounce_ms)
        return generation

    def request_critical(
        self,
        key: str,
        writer: SnapshotWriter,
        *,
        wait_ms: int = 25,
    ) -> SnapshotWriteReceipt:
        """Prioritize a recovery write without performing disk I/O on Qt.

        Return a durable receipt only when the worker completes inside the
        bounded wait. Otherwise its queued generation owns the normal retry
        lifecycle, including ordering behind an in-flight write for this key.
        """
        if self._closing:
            return SnapshotWriteReceipt(0, False)
        if not key or not callable(writer):
            raise ValueError("Snapshot writes require a key and writer")
        generation = self.request(key, writer)
        if self._inflight is None:
            self._drain(priority_key=key)
        inflight = self._inflight
        if inflight is None:
            return SnapshotWriteReceipt(generation, False)
        run, worker = inflight
        if (run.request.key, run.request.generation) != (key, generation):
            return SnapshotWriteReceipt(generation, False)
        worker.join(timeout=max(0, wait_ms) / 1_000)
        if worker.is_alive():
            return SnapshotWriteReceipt(generation, False)
        if run.error is not None:
            raise run.error
        return SnapshotWriteReceipt(generation, True)

    def has_pending_write(self, key: str) -> bool:
        return (
            key in self._pending
            or key in self._failed
            or (self._inflight is not None and self._inflight[0].request.key == key)
        )

    def has_active_writes(self, key_prefix: str) -> bool:
        """Check queued and running writes without waiting for the writer."""
        return any(key.startswith(key_prefix) for key in self._pending) or (
            self._inflight is not None
            and self._inflight[0].request.key.startswith(key_prefix)
        )

    def settle_failed_write(self, key: str, *, retry: bool) -> bool:
        """Return false if a failed write was requeued, or raise its storage error."""
        failed = self._failed.get(key)
        if failed is None:
            return True
        if retry and self.retry(key):
            return False
        raise OSError(failed.message)

    def flush_pending(self, key: str, *, wait_ms: int = 250, retry_failed: bool = False) -> None:
        """Settle one key within a bounded wait, optionally retrying its failed write once.

        An active writer shares the wait budget, but other queued keys are left alone.
        """
        deadline = time.monotonic() + max(0, wait_ms) / 1_000
        while not self._closing and time.monotonic() < deadline:
            inflight = self._inflight
            if key not in self._pending and (inflight is None or inflight[0].request.key != key):
                if not retry_failed or not self.retry(key):
                    return
                retry_failed = False
            if inflight is None:
                self._drain(priority_key=key)
                inflight = self._inflight
                if inflight is None:
                    return
            run, worker = inflight
            worker.join(timeout=max(0.0, deadline - time.monotonic()))
            if worker.is_alive():
                return
            self._on_worker_completed(run)

    def retry(self, key: str) -> bool:
        if self._closing or key in self._pending:
            return False
        failed = self._failed.pop(key, None)
        if failed is None or self._generations.get(key) != failed.request.generation:
            return False
        self._pending[key] = failed.request
        if self._inflight is None:
            self._timer.start(0)
        return True

    def discard_failed(self, key: str, generation: int) -> None:
        """Retire a failed generation when its owner has resolved or rejected it."""
        failed = self._failed.get(key)
        if failed is not None and failed.request.generation == generation:
            self._failed.pop(key)
            self._retry_attempts.pop(key, None)

    def shutdown(self, *, wait_ms: int = 1_500) -> tuple[str, ...]:
        if self._closing:
            return ()
        self._closing = True
        self._timer.stop()
        deadline = time.monotonic() + max(0, wait_ms) / 1_000
        inflight = self._inflight
        if inflight is not None:
            inflight[1].join(timeout=max(0.0, deadline - time.monotonic()))
            if inflight[1].is_alive():
                log.warning(
                    "Snapshot writer did not stop before shutdown: %s", inflight[0].request.key,
                )
        pending = (*self._pending, *self._failed)
        self._pending.clear()
        self._failed.clear()
        self._worker_pool.shutdown(timeout=max(0.0, deadline - time.monotonic()))
        unfinished = []
        if inflight is not None and inflight[1].is_alive():
            unfinished.append(inflight[0].request.key)
        unfinished.extend(pending)
        return tuple(dict.fromkeys(unfinished))

    @Slot()
    def _drain(self, priority_key: str | None = None) -> None:
        if self._closing or self._inflight is not None or not self._pending:
            return
        key = priority_key if priority_key in self._pending else next(iter(self._pending))
        request = self._pending.pop(key)
        write_run = _WriteRun(request)

        def run() -> None:
            try:
                self._run_request(request)
            except BaseException as exc:  # noqa: BLE001 - worker-to-Qt boundary
                write_run.error = exc
            try:
                self._workerCompleted.emit(write_run)
            except RuntimeError:
                pass

        worker = self._worker_pool.submit("snapshot-writer", run)
        if worker is None:
            self._pending[request.key] = request
            return
        self._inflight = (write_run, worker)

    @Slot(object)
    def _on_worker_completed(self, write_run: object) -> None:
        inflight = self._inflight
        if inflight is None or write_run is not inflight[0]:
            return
        run = inflight[0]
        request = run.request
        error = run.error
        self._inflight = None
        if self._closing:
            return
        if self._generations.get(request.key) == request.generation:
            if error is None:
                self._failed.pop(request.key, None)
                self._retry_attempts.pop(request.key, None)
                self.writeCompleted.emit(request.key, request.generation)
            else:
                failed = _FailedWrite(request, str(error))
                self._failed[request.key] = failed
                attempt = self._retry_attempts.get(request.key, 0)
                self._retry_attempts[request.key] = attempt + 1
                self.writeFailed.emit(request.key, request.generation, failed.message)
                delay = _RETRY_DELAYS_MS[min(attempt, len(_RETRY_DELAYS_MS) - 1)]
                if self._failed.get(request.key) is failed:
                    QTimer.singleShot(
                        delay,
                        self,
                        lambda: self._retry_failed_attempt(failed, attempt + 1),
                    )
        if self._closing:
            return
        if self._pending:
            self._timer.start(0)
        self.writeAttemptFinished.emit()

    def _run_request(self, request: _WriteRequest) -> None:
        self._resource_lanes.run(request.conflict_key, request.writer)

    def _retry_failed_attempt(self, failed: _FailedWrite, attempt: int) -> None:
        key = failed.request.key
        if (
            self._failed.get(key) is failed
            and self._retry_attempts.get(key) == attempt
        ):
            self.retry(key)


__all__ = ["SnapshotWriteCoordinator"]
