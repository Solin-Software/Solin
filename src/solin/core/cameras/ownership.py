"""Ensure disposable native queries cannot outlive their parent process."""

import os
import sys
import threading
from contextlib import contextmanager
from typing import Any
from uuid import uuid4

_PARENT_PID_ENV = "SOLIN_CAMERA_DISCOVERY_PARENT_PID"
_JOB_NAME_ENV = "SOLIN_CAMERA_DISCOVERY_JOB_NAME"


def _windows_kernel() -> Any:
    if sys.platform != "win32":
        raise RuntimeError("Windows job objects require Windows")
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    signatures = {
        "CreateJobObjectW": ([ctypes.c_void_p, wintypes.LPCWSTR], wintypes.HANDLE),
        "OpenJobObjectW": ([wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR], wintypes.HANDLE),
        "SetInformationJobObject": (
            [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD],
            wintypes.BOOL,
        ),
        "AssignProcessToJobObject": ([wintypes.HANDLE, wintypes.HANDLE], wintypes.BOOL),
        "GetCurrentProcess": ([], wintypes.HANDLE),
        "CloseHandle": ([wintypes.HANDLE], wintypes.BOOL),
    }
    for name, (arguments, result) in signatures.items():
        function = getattr(kernel, name)
        function.argtypes, function.restype = arguments, result
    return kernel


@contextmanager
def child_ownership():
    environment = os.environ.copy()
    environment[_PARENT_PID_ENV] = str(os.getpid())
    environment.pop(_JOB_NAME_ENV, None)
    if sys.platform != "win32":
        yield environment
        return
    import ctypes
    from ctypes import wintypes

    class BasicLimits(ctypes.Structure):
        _fields_ = [
            ("process_time", ctypes.c_longlong),
            ("job_time", ctypes.c_longlong),
            ("flags", wintypes.DWORD),
            ("minimum_working_set", ctypes.c_size_t),
            ("maximum_working_set", ctypes.c_size_t),
            ("active_process_limit", wintypes.DWORD),
            ("affinity", ctypes.c_size_t),
            ("priority", wintypes.DWORD),
            ("scheduling", wintypes.DWORD),
        ]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("basic", BasicLimits),
            ("io", ctypes.c_ulonglong * 6),
            ("process_memory", ctypes.c_size_t),
            ("job_memory", ctypes.c_size_t),
            ("peak_process_memory", ctypes.c_size_t),
            ("peak_job_memory", ctypes.c_size_t),
        ]

    kernel = _windows_kernel()
    name = f"Local\\SolinCameraMetadata-{uuid4().hex}"
    job = kernel.CreateJobObjectW(None, name)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        limits = ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            raise ctypes.WinError(ctypes.get_last_error())
        environment[_JOB_NAME_ENV] = name
        # Never inherit the job handle: a Windows venv launcher can retain an
        # inherited copy while it waits for the real interpreter to exit.
        # The child opens this unique job, assigns itself, then closes its copy.
        yield environment
    finally:
        kernel.CloseHandle(job)


@contextmanager
def parent_guard():
    raw_parent = os.environ.get(_PARENT_PID_ENV)
    if raw_parent is None:
        # Direct protocol/launcher invocation has no owning helper instance.
        yield
        return
    parent_pid = int(raw_parent)
    if sys.platform == "win32":
        import ctypes

        kernel = _windows_kernel()
        job = kernel.OpenJobObjectW(0x0001, False, os.environ.pop(_JOB_NAME_ENV))
        if not job:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess()):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            kernel.CloseHandle(job)
        yield
        return
    if os.getppid() != parent_pid:
        raise RuntimeError("Camera metadata parent exited before helper initialization")
    if sys.platform.startswith("linux"):
        import ctypes
        import signal

        libc = ctypes.CDLL(None, use_errno=True)
        libc.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
        libc.prctl.restype = ctypes.c_int
        if libc.prctl(1, signal.SIGKILL, 0, 0, 0):  # PR_SET_PDEATHSIG
            raise OSError(ctypes.get_errno(), "Camera metadata parent-death guard failed")
        # Close the race where the parent died before prctl installed the signal.
        if os.getppid() != parent_pid:
            raise RuntimeError("Camera metadata parent exited during helper initialization")
        yield
        return
    stopped = threading.Event()

    def watch_parent():
        while not stopped.wait(0.1):
            if os.getppid() != parent_pid:
                os._exit(1)  # Native callbacks/teardown may never return.

    watcher = threading.Thread(target=watch_parent, name="camera-metadata-parent", daemon=True)
    watcher.start()
    try:
        yield
    finally:
        stopped.set()
        watcher.join(timeout=1)
