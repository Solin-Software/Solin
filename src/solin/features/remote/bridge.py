"""Bounded dispatch from the HTTPS loop to the Qt owner of a command."""

import asyncio
import logging
from collections.abc import Callable
from concurrent.futures import Future
from threading import Lock

from PySide6.QtCore import QObject, Qt, Signal, Slot


class QtCommandBridge[Request, Reply](QObject):
    _received = Signal(object, object)

    def __init__(self, handle: Callable[[Request], Reply], failed: Callable[[], Reply], parent: QObject):
        super().__init__(parent)
        self._handle = handle
        self._failed = failed
        self._lock = Lock()
        self._waiting: set[Future[Reply]] = set()
        self._received.connect(self._deliver, Qt.ConnectionType.QueuedConnection)

    async def execute(self, request: Request) -> Reply:
        future: Future[Reply] = Future()
        with self._lock:
            if len(self._waiting) >= 64:
                return self._failed()
            self._waiting.add(future)
        self._received.emit(request, future)
        try:
            return await asyncio.wrap_future(future)
        finally:
            future.cancel()
            with self._lock:
                self._waiting.discard(future)

    @Slot(object, object)
    def _deliver(self, request: Request, future: Future[Reply]) -> None:
        with self._lock:
            if future not in self._waiting:
                return
            self._waiting.remove(future)
        if not future.set_running_or_notify_cancel():
            return
        try:
            result = self._handle(request)
        except Exception:
            logging.getLogger(__name__).exception("Remote command failed on the owner thread")
            result = self._failed()
        future.set_result(result)

    def abort_pending(self) -> None:
        with self._lock:
            waiting, self._waiting = self._waiting, set()
        for future in waiting:
            if future.set_running_or_notify_cancel():
                future.set_result(self._failed())
