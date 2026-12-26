"""Cancellable worker operations for bounded HTTP requests."""

import asyncio
from collections.abc import Callable, Coroutine
from contextlib import contextmanager
from threading import Event, Lock
from typing import Any

import aiohttp

from .tasks import Tasks


class Cancellation:
    """One job, with a single interruptible operation at a time."""

    def __init__(self) -> None:
        self._event = Event()
        self._lock = Lock()
        self._interrupt: Callable[[], None] | None = None

    def is_set(self) -> bool:
        return self._event.is_set()

    def cancel(self) -> None:
        with self._lock:
            if self.is_set():
                return
            self._event.set()
            if self._interrupt is not None:
                self._interrupt()

    @contextmanager
    def interruptible(self, interrupt: Callable[[], None]):
        with self._lock:
            if self.is_set():
                raise asyncio.CancelledError
            if self._interrupt is not None:
                raise RuntimeError("Operation already running")
            self._interrupt = interrupt
        try:
            yield
        finally:
            with self._lock:
                self._interrupt = None

    async def wait_for[T](self, operation: Coroutine[Any, Any, T]) -> T:
        task = asyncio.current_task()
        assert task is not None

        def interrupt() -> None:
            task.get_loop().call_soon_threadsafe(task.cancel)

        try:
            with self.interruptible(interrupt):
                return await operation
        finally:
            operation.close()

    def run[T](self, operation: Coroutine[Any, Any, T]) -> T:
        return asyncio.run(self.wait_for(operation))


class HttpRequest:
    """Interrupt in-flight HTTP and suppress delivery even if Qt has already queued the result."""

    def __init__[T](
        self,
        tasks: Tasks,
        operation: Callable[[], Coroutine[Any, Any, T]],
        done: Callable[[T | None], None],
        *,
        timeout: float = 20,
    ) -> None:
        self._cancel = Cancellation()

        async def query() -> T:
            async with asyncio.timeout(timeout):
                return await operation()

        def run(stop: Event) -> T | None:
            try:
                return self._cancel.run(query())
            except (asyncio.CancelledError, aiohttp.ClientError, OSError, ValueError):
                return None

        self._stop = tasks.start(run, done)

    def cancel(self) -> None:
        self._stop.set()
        self._cancel.cancel()
