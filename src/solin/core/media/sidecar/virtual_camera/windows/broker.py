"""Cancellable byte-mode pipes for the four persistent DirectShow clients."""

import ctypes as ct
import logging
import sys
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from ctypes.wintypes import DWORD, HANDLE
from threading import Event, Lock, Thread
from time import monotonic

from .transport import PRESENCE, REQUEST_SIZE, RESPONSE_SIZE, Endpoint

if sys.platform != "win32":
    raise ImportError("The DirectShow broker requires Windows")

from .win32 import INVALID_HANDLE, Overlapped, authorized, check, kernel, security  # noqa: E402

_INSTANCES = 4
_HANDSHAKE_MS = 2000
_INFINITE = 0xFFFFFFFF
_CLIENT_ERRORS = {109, 232, 233, 995}  # broken, closing, disconnected, cancelled


def _event(stack: ExitStack) -> int:
    event = kernel.CreateEventW(None, True, False, None)
    check(event)
    stack.callback(kernel.CloseHandle, event)
    return event


def _reserve(stack: ExitStack, name: str, sid: str) -> list[int]:
    pipes = []
    with security(sid, "GRGW") as attributes:
        for index in range(_INSTANCES):
            access = 0x40000003  # OVERLAPPED | PIPE_ACCESS_DUPLEX
            if not index:
                access |= 0x00080000  # FILE_FLAG_FIRST_PIPE_INSTANCE
            pipe = kernel.CreateNamedPipeW(
                name, access, 8, _INSTANCES, RESPONSE_SIZE, REQUEST_SIZE, 0, ct.byref(attributes)
            )  # PIPE_REJECT_REMOTE_CLIENTS
            check(pipe != INVALID_HANDLE)
            stack.callback(kernel.CloseHandle, pipe)
            pipes.append(pipe)
    return pipes


class _Pipe:
    def __init__(self, pipe: int, stop: int, event: int) -> None:
        self.handle = pipe
        self._stop = stop
        self._event = event
        self._wait = (HANDLE * 2)(stop, event)

    def stopped(self, delay: int = 0) -> bool:
        result = kernel.WaitForSingleObject(self._stop, delay)
        check(result != 0xFFFFFFFF)
        return result == 0

    def _complete(self, operation: Overlapped, timeout: int) -> int:
        check(ct.get_last_error() == 997)  # ERROR_IO_PENDING
        transferred = DWORD()
        result = kernel.WaitForMultipleObjects(2, self._wait, False, timeout)
        if result != 1:
            error = ct.get_last_error()
            # The kernel may still reference both the buffer and OVERLAPPED
            # until completion, even after a successful cancellation request.
            kernel.CancelIoEx(self.handle, ct.byref(operation))
            kernel.GetOverlappedResult(self.handle, ct.byref(operation), ct.byref(transferred), True)
            if result == 0xFFFFFFFF:
                raise ct.WinError(error)
            raise TimeoutError
        check(kernel.GetOverlappedResult(self.handle, ct.byref(operation), ct.byref(transferred), False))
        return transferred.value

    def connect(self) -> None:
        operation = Overlapped(event=self._event)
        if not kernel.ConnectNamedPipe(self.handle, ct.byref(operation)) and ct.get_last_error() != 535:
            self._complete(operation, _INFINITE)  # ERROR_PIPE_CONNECTED already completed

    def transfer(self, data: bytes | int, timeout: int = _HANDSHAKE_MS) -> bytes:
        size = data if isinstance(data, int) else len(data)
        buffer = ct.create_string_buffer(data, size)
        function = kernel.ReadFile if isinstance(data, int) else kernel.WriteFile
        offset = 0
        while offset < size:
            operation = Overlapped(event=self._event)
            done = DWORD()
            if function(
                self.handle, ct.byref(buffer, offset), size - offset, ct.byref(done), ct.byref(operation)
            ):
                count = done.value
            else:
                count = self._complete(operation, timeout)
            if not count:
                raise EOFError
            offset += count
        return buffer.raw

    def serve(self, endpoint: Endpoint, sid: str, session: int) -> None:
        while not self.stopped():
            try:
                self.connect()
                request = self.transfer(REQUEST_SIZE)
                response, accepted = endpoint.reply(request, authorized(self.handle, sid, session))
                self.transfer(response)
                if accepted:
                    while not self.stopped() and self.transfer(1, _INFINITE) == PRESENCE:
                        continue
            except (EOFError, TimeoutError):
                continue
            except OSError as exc:
                if exc.winerror not in _CLIENT_ERRORS:
                    raise
                if self.stopped(100):
                    return
            finally:
                kernel.DisconnectNamedPipe(self.handle)


@contextmanager
def serve(name: str, sid: str, session: int, endpoint: Endpoint) -> Iterator[list[Thread]]:
    """Reserve all instances before accepting. Keep handles until every user has left."""
    resources = ExitStack()
    gate = Event()
    lock = Lock()
    threads: list[Thread] = []
    owners = 1
    started = False

    def release() -> None:
        nonlocal owners
        with lock:
            owners -= 1
            if not owners:
                resources.close()

    def worker(pipe: _Pipe) -> None:
        gate.wait()
        if not started:
            return
        try:
            pipe.serve(endpoint, sid, session)
        except Exception:  # noqa: BLE001 - the control heartbeat detects worker exit and replaces the broker
            logging.exception("Virtual camera broker worker failed")
        finally:
            release()

    stop = _event(resources)
    try:
        for handle in _reserve(resources, name, sid):
            pipe = _Pipe(handle, stop, _event(resources))
            thread = Thread(target=worker, args=(pipe,), name="virtual-camera-broker", daemon=True)
            thread.start()
            threads.append(thread)
        owners += len(threads)
        started = True
        gate.set()
        yield threads
    finally:
        gate.set()
        if started:
            kernel.SetEvent(stop)
        deadline = monotonic() + 5
        for thread in threads:
            thread.join(max(0.0, deadline - monotonic()))
        release()
