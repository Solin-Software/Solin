"""Host an aiohttp application for the local network on a dedicated, stoppable thread."""

import asyncio
import logging
import threading
from collections.abc import Awaitable, Callable, Coroutine
from concurrent.futures import Future
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any, Final

log = logging.getLogger(__name__)
_STOP_TIMEOUT: Final = 8.0

SECURITY_HEADERS: Final = {
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}

type Launch = Callable[[AsyncExitStack], Awaitable[None]]


@dataclass(slots=True)
class _Run:
    """One start attempt. Only its own waiters may join it and observe its outcome."""

    thread: threading.Thread = field(init=False)
    startup_done: threading.Event = field(default_factory=threading.Event)
    launch_error: BaseException | None = None
    cleanup_error: BaseException | None = None
    task: asyncio.Task[None] | None = None
    stopping: bool = False

    @property
    def serving_loop(self) -> asyncio.AbstractEventLoop | None:
        if self.stopping or self.task is None:
            return None
        if not self.startup_done.is_set() or self.launch_error is not None:
            return None
        return self.task.get_loop()

    def request_stop(self) -> None:
        if self.stopping:
            return
        self.stopping = True
        if self.task is not None:
            self.task.get_loop().call_soon_threadsafe(self.task.cancel)


class HttpThread:
    """Own one event loop. The launch callback registers its cleanup before each acquisition can fail."""

    def __init__(self, name: str) -> None:
        self._name = name
        self._current: _Run | None = None
        self._lock = threading.RLock()

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._current is not None and self._current.serving_loop is not None

    def start(self, launch: Launch, *, timeout_seconds: float = 8.0) -> None:
        """Wait for launch. Rollback has its own shutdown deadline."""
        with self._lock:
            if self._current is not None and self._current.thread.is_alive():
                raise RuntimeError(f"{self._name} is already running")
            run = _Run()
            run.thread = threading.Thread(target=self._run, args=(run, launch), name=self._name, daemon=False)
            run.thread.start()
            self._current = run
        if not run.startup_done.wait(timeout_seconds):
            with self._lock:
                run.request_stop()
            self._join(run, _STOP_TIMEOUT)
            raise TimeoutError(f"Timed out starting {self._name}") from run.cleanup_error
        if run.launch_error is not None:
            self._join(run, _STOP_TIMEOUT)
            raise RuntimeError(f"Could not start {self._name}") from run.launch_error

    def submit[T](self, call: Callable[[], Coroutine[Any, Any, T]]) -> Future[T] | None:
        """Run a coroutine on the server loop, or return None when it is not running."""
        with self._lock:
            loop = self._current.serving_loop if self._current else None
            if loop is None:
                return None
            return asyncio.run_coroutine_threadsafe(call(), loop)

    def stop(self, *, timeout_seconds: float = _STOP_TIMEOUT) -> None:
        with self._lock:
            run = self._current
            if run is None:
                return
            run.request_stop()
        if run.thread is not threading.current_thread():
            self._join(run, timeout_seconds)
            if run.cleanup_error is not None:
                raise RuntimeError(f"Could not stop {self._name}") from run.cleanup_error

    def _join(self, run: _Run, timeout_seconds: float) -> None:
        run.thread.join(timeout_seconds)
        if run.thread.is_alive():
            raise TimeoutError(f"Timed out stopping {self._name}") from run.launch_error
        with self._lock:
            if self._current is run:
                self._current = None

    def _run(self, run: _Run, launch: Launch) -> None:
        try:
            asyncio.run(self._main(run, launch))
        except BaseException as error:  # noqa: BLE001 - report loop setup and teardown failures to the owner
            if run.startup_done.is_set():
                run.cleanup_error = error
            else:
                run.launch_error = error
                run.startup_done.set()
            log.exception("%s failed", self._name)

    async def _main(self, run: _Run, launch: Launch) -> None:
        # Only the child task is cancellable. A late stop cannot interrupt the exit stack.
        async with AsyncExitStack() as resources:
            try:
                with self._lock:
                    if run.stopping:
                        raise asyncio.CancelledError
                    run.task = asyncio.create_task(self._serve(run, launch, resources))
                await run.task
            except BaseException as error:  # noqa: BLE001 - preserve the launch failure across cleanup
                if not run.startup_done.is_set():
                    run.launch_error = error
                    run.startup_done.set()
                if not isinstance(error, asyncio.CancelledError):
                    log.exception("%s failed", self._name)
            finally:
                with self._lock:
                    run.stopping = True
                    run.task = None

    async def _serve(self, run: _Run, launch: Launch, resources: AsyncExitStack) -> None:
        await launch(resources)
        with self._lock:
            if run.stopping:
                raise asyncio.CancelledError
            run.startup_done.set()
        await asyncio.Future()
