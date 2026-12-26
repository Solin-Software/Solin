"""Host an aiohttp application for the local network on a dedicated, stoppable thread."""

import asyncio
import logging
import threading
from collections.abc import Awaitable, Callable, Coroutine
from concurrent.futures import Future
from contextlib import AsyncExitStack
from typing import Any, Final

log = logging.getLogger(__name__)

SECURITY_HEADERS: Final = {
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}

type Launch = Callable[[AsyncExitStack], Awaitable[None]]


class HttpThread:
    """Own one event loop. The launch callback registers its cleanup before each acquisition can fail."""

    def __init__(self, name: str) -> None:
        self._name = name
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._started = threading.Event()
        self._error: BaseException | None = None
        self._lock = threading.RLock()

    @property
    def is_running(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive() and self._error is None

    def start(self, launch: Launch, *, timeout_seconds: float = 8.0) -> None:
        with self._lock:
            if self.is_running:
                raise RuntimeError(f"{self._name} is already running")
            self._started.clear()
            self._error = None
            self._thread = threading.Thread(target=self._run, args=(launch,), name=self._name, daemon=False)
            self._thread.start()
        if not self._started.wait(timeout_seconds):
            self.stop()
            raise TimeoutError(f"Timed out starting {self._name}")
        if self._error is not None:
            error = self._error
            self.stop()
            raise RuntimeError(f"Could not start {self._name}") from error

    def submit[T](self, call: Callable[[], Coroutine[Any, Any, T]]) -> Future[T] | None:
        """Run a coroutine on the server loop, or return None when it is not running."""
        loop = self._loop
        if loop is None or not loop.is_running():
            return None
        return asyncio.run_coroutine_threadsafe(call(), loop)

    def stop(self, *, timeout_seconds: float = 8.0) -> None:
        with self._lock:
            thread = self._thread
            loop = self._loop
        if thread is None:
            return
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(loop.stop)
        if thread is not threading.current_thread():
            thread.join(timeout_seconds)
        if thread.is_alive():
            raise TimeoutError(f"Timed out stopping {self._name}")
        with self._lock:
            self._thread = None
            self._loop = None

    def _run(self, launch: Launch) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        resources = AsyncExitStack()
        try:
            loop.run_until_complete(launch(resources))
            self._started.set()
            loop.run_forever()
        except BaseException as error:  # noqa: BLE001 - thread startup boundary
            self._error = error
            self._started.set()
            log.exception("%s failed", self._name)
        finally:
            try:
                loop.run_until_complete(resources.aclose())
                loop.run_until_complete(loop.shutdown_asyncgens())
                loop.run_until_complete(loop.shutdown_default_executor())
            finally:
                loop.close()
