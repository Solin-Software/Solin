"""Run independent, cancellable work with Qt-thread delivery and bounded concurrency."""

from collections.abc import Callable
from dataclasses import dataclass, field
from logging import getLogger
from threading import Event
from typing import Any

from PySide6.QtCore import QObject, QThreadPool, Signal, Slot


@dataclass(eq=False, slots=True)
class Job:
    call: Callable[[Event], Any]
    done: Callable[[Any], None]
    stop: Event = field(default_factory=Event)


class Tasks(QObject):
    _finished = Signal(object, object)
    idle = Signal()

    def __init__(self, parent: QObject, *, concurrency: int = 4):
        super().__init__(parent)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(concurrency)
        self._pending: set[Job] = set()
        self._finished.connect(self._complete)

    @property
    def running(self) -> bool:
        return bool(self._pending)

    def start(self, call: Callable[[Event], Any], done: Callable[[Any], None], priority: int = 0) -> Event:
        job = Job(call, done)
        self._pending.add(job)

        def run() -> None:
            result = None
            try:
                if not job.stop.is_set():
                    result = job.call(job.stop)
            except Exception:  # Worker boundary. Always deliver a completion to release the owning session.
                if not job.stop.is_set():
                    getLogger(__name__).warning("Background task failed", exc_info=True)
            finally:
                self._finished.emit(job, result)

        self._pool.start(run, priority)
        return job.stop

    @Slot(object, object)
    def _complete(self, job: Job, result: Any) -> None:
        self._pending.discard(job)
        if not job.stop.is_set():
            job.done(result)
        if not self.running:
            self.idle.emit()

    def close(self) -> None:
        for job in self._pending:
            job.stop.set()

    def shutdown(self, *, cancel_pending: bool = True) -> None:
        if cancel_pending:
            self.close()
        self._pool.waitForDone()
