"""Supervised helper processes (Galene, the bridge and its tunnel).

``SupervisedProcess`` starts a command, streams output to its observer, waits for it
to become ready, and restarts it with backoff if it exits while it should be running.
State and line observers can run on worker threads. Child output may contain
credentials and must stay out of diagnostics.
"""

from __future__ import annotations

import logging
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from enum import StrEnum
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from urllib.parse import urlsplit

from .binaries import helper_environment

log = logging.getLogger(__name__)


# An orphaned tunnel can keep the route occupied when Solin restarts.
def _die_with_parent() -> None:
    """Linux, in the child before exec: the kernel sends SIGTERM when the launching thread
    ends (the supervisor thread, alive as long as the helper should run, or Solin itself)."""

    import ctypes
    import signal

    pr_set_pdeathsig = 1
    ctypes.CDLL(None, use_errno=True).prctl(pr_set_pdeathsig, signal.SIGTERM, 0, 0, 0)


_windows_job: int | None = None


def bind_to_windows_job(process: subprocess.Popen[bytes]) -> None:
    """Windows: put the helper in a job that closes (killing it) when Solin's process ends."""

    if sys.platform != "win32":
        return
    global _windows_job
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    if _windows_job is None:

        class IoCounters(ctypes.Structure):
            _fields_ = [
                (name, ctypes.c_ulonglong)
                for name in (
                    "ReadOperationCount",
                    "WriteOperationCount",
                    "OtherOperationCount",
                    "ReadTransferCount",
                    "WriteTransferCount",
                    "OtherTransferCount",
                )
            ]

        class BasicLimits(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class ExtendedLimits(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", BasicLimits),
                ("IoInfo", IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return
        limits = ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        job_object_extended_limit_information = 9
        if not kernel32.SetInformationJobObject(
            wintypes.HANDLE(job),
            job_object_extended_limit_information,
            ctypes.byref(limits),
            ctypes.sizeof(limits),
        ):
            kernel32.CloseHandle(wintypes.HANDLE(job))
            return
        _windows_job = job  # kept open for Solin's lifetime; closing it at exit kills the helpers
    # CPython keeps the native process handle private on Windows.
    handle = int(process._handle)  # pyright: ignore[reportAttributeAccessIssue]
    kernel32.AssignProcessToJobObject(wintypes.HANDLE(_windows_job), wintypes.HANDLE(handle))


class ProcessState(StrEnum):
    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    RESTARTING = "restarting"
    FAILED = "failed"


ReadyCheck = Callable[[], bool]


def free_tcp_port(host: str = "127.0.0.1") -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return int(s.getsockname()[1])


def http_ready(url: str, *, timeout: float = 1.0) -> ReadyCheck:
    target = urlsplit(url)

    def check() -> bool:
        connection = HTTPConnection(target.netloc, timeout=timeout)
        try:
            connection.request("GET", target.path or "/")
            with connection.getresponse() as response:
                return response.status < 500
        except (OSError, HTTPException):
            return False
        finally:
            connection.close()

    return check


class SupervisedProcess:
    def __init__(
        self,
        name: str,
        command: Sequence[str | Path],
        *,
        cwd: Path | None = None,
        startup_input: Callable[[], bytes] | None = None,
        ready: ReadyCheck | None = None,
        ready_timeout: float = 10.0,
        max_restarts: int = 5,
        on_state: Callable[[ProcessState, str], None] | None = None,
        on_line: Callable[[str], None] | None = None,
    ) -> None:
        self.name = name
        self._command = [str(part) for part in command]
        self._cwd = cwd
        self._startup_input = startup_input
        self._ready = ready
        self._ready_timeout = ready_timeout
        self._max_restarts = max_restarts
        self._on_state = on_state
        self._on_line = on_line
        self._process: subprocess.Popen[bytes] | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._state = ProcessState.STOPPED
        self._ready_event = threading.Event()

    @property
    def state(self) -> ProcessState:
        return self._state

    @property
    def pid(self) -> int | None:
        process = self._process
        return process.pid if process is not None else None

    def _set_state(self, state: ProcessState, detail: str = "") -> None:
        self._state = state
        if self._on_state is not None:
            try:
                self._on_state(state, detail)
            except Exception:  # noqa: BLE001 - observer boundary
                log.error("%s state observer failed", self.name)

    def start(self, *, wait: bool = True) -> bool:
        """Start supervising; with ``wait``, block until ready (True) or failed (False)."""

        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return self._state is ProcessState.RUNNING
            self._stop.clear()
            self._ready_event.clear()
            self._thread = threading.Thread(target=self._supervise, name=f"solin-{self.name}", daemon=True)
            self._thread.start()
        if not wait:
            return True
        self._ready_event.wait(self._ready_timeout + 2.0)
        return self._state is ProcessState.RUNNING

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._terminate(timeout)
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)
        self._ready_event.set()
        self._set_state(ProcessState.STOPPED)

    def _terminate(self, timeout: float) -> None:
        process = self._process
        if process is None or process.poll() is not None:
            return
        try:
            process.terminate()
            process.wait(timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(2.0)
        except OSError:
            pass

    def _launch(self) -> subprocess.Popen[bytes]:
        flags = 0
        if sys.platform == "win32":
            flags = subprocess.CREATE_NO_WINDOW
        payload = self._startup_input() if self._startup_input else None
        # One small record per launch. Never queue a stream before reading the child's output.
        if payload is not None and not 0 < len(payload) <= 1024:
            raise OSError("Invalid helper startup data")
        process = subprocess.Popen(  # noqa: S603 - fixed helper command
            self._command,
            cwd=self._cwd,
            env=helper_environment(),
            stdin=subprocess.PIPE if payload is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=flags,
            preexec_fn=_die_with_parent if sys.platform.startswith("linux") else None,  # noqa: PLW1509
        )
        if sys.platform == "win32":
            try:
                bind_to_windows_job(process)
            except Exception:  # noqa: BLE001 - best effort: a helper still runs without it
                log.debug("could not tie %s to Solin's lifetime", self.name, exc_info=True)
        if payload is not None:
            assert process.stdin is not None
            try:
                with process.stdin:
                    process.stdin.write(payload)
            except OSError:
                # Don't leave an unauthenticated helper running after a failed handoff.
                process.kill()
                process.wait()
                if process.stdout is not None:
                    process.stdout.close()
                raise OSError("Could not initialize helper") from None
        return process

    def _pump(self, process: subprocess.Popen[bytes]) -> None:
        assert process.stdout is not None
        for raw in process.stdout:
            line = raw.decode("utf-8", "replace").rstrip()
            if not line:
                continue
            if self._on_line is not None:
                try:
                    self._on_line(line)
                except Exception:  # noqa: BLE001 - observer boundary
                    log.error("%s line observer failed", self.name)

    def _wait_ready(self, process: subprocess.Popen[bytes]) -> bool:
        if self._ready is None:
            return process.poll() is None
        deadline = time.monotonic() + self._ready_timeout
        while time.monotonic() < deadline and not self._stop.is_set():
            if process.poll() is not None:
                return False
            if self._ready():
                return True
            self._stop.wait(0.1)
        return False

    def _supervise(self) -> None:
        restarts = 0
        self._set_state(ProcessState.STARTING)
        while not self._stop.is_set():
            try:
                process = self._launch()
            except OSError as error:
                log.error("could not start %s: %s", self.name, type(error).__name__)
                self._set_state(ProcessState.FAILED, str(error))
                self._ready_event.set()
                return
            self._process = process
            if self._stop.is_set():
                self._terminate(2.0)
                if process.stdout:
                    process.stdout.close()
                return
            threading.Thread(
                target=self._pump, args=(process,), name=f"solin-{self.name}-log", daemon=True
            ).start()
            if self._wait_ready(process) and not self._stop.is_set():
                self._set_state(ProcessState.RUNNING)
                self._ready_event.set()
                began = time.monotonic()
                process.wait()
                if time.monotonic() - began > 60.0:
                    restarts = 0  # a long healthy run resets the restart budget
            else:
                self._terminate(2.0)
            if self._stop.is_set():
                return
            restarts += 1
            if restarts > self._max_restarts:
                log.error("%s exited %d times; giving up", self.name, restarts)
                self._set_state(ProcessState.FAILED, f"exited with code {process.returncode}")
                self._ready_event.set()
                return
            delay = min(10.0, 0.5 * 2 ** (restarts - 1))
            log.warning("%s exited (code %s); restarting in %.1f s", self.name, process.returncode, delay)
            self._set_state(ProcessState.RESTARTING, f"exited with code {process.returncode}")
            if self._stop.wait(delay):
                return
