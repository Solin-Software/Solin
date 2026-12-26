"""Win32 handles, process identity and user-scoped transport security."""

import ctypes as ct
import mmap
import os
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from ctypes.wintypes import BOOL, DWORD, HANDLE, LPCWSTR, LPDWORD, LPVOID, LPWSTR
from pathlib import Path
from uuid import uuid4

if sys.platform != "win32":
    raise ImportError("The DirectShow producer requires Windows")

import msvcrt  # noqa: E402

INVALID_HANDLE = ct.c_void_p(-1).value


class Security(ct.Structure):
    _fields_ = [("length", DWORD), ("descriptor", LPVOID), ("inherit", BOOL)]


class Overlapped(ct.Structure):
    _fields_ = [
        ("internal", ct.c_size_t),
        ("internal_high", ct.c_size_t),
        ("offset", DWORD),
        ("offset_high", DWORD),
        ("event", HANDLE),
    ]


def _library(name: str, functions: dict) -> ct.CDLL:
    library = ct.WinDLL(name, use_last_error=True)
    for symbol, (result, arguments) in functions.items():
        function = getattr(library, symbol)
        function.restype, function.argtypes = result, arguments
    return library


_io = ct.POINTER(Overlapped)
_security = ct.POINTER(Security)
kernel = _library(
    "kernel32",
    {
        "GetCurrentProcess": (HANDLE, []),
        "GetCurrentThread": (HANDLE, []),
        "ProcessIdToSessionId": (BOOL, [DWORD, LPDWORD]),
        "CloseHandle": (BOOL, [HANDLE]),
        "LocalFree": (LPVOID, [LPVOID]),
        "CreateFileW": (HANDLE, [LPCWSTR, DWORD, DWORD, _security, DWORD, DWORD, HANDLE]),
        "CreateNamedPipeW": (HANDLE, [LPCWSTR, DWORD, DWORD, DWORD, DWORD, DWORD, DWORD, _security]),
        "GetNamedPipeClientProcessId": (BOOL, [HANDLE, LPDWORD]),
        "ConnectNamedPipe": (BOOL, [HANDLE, _io]),
        "DisconnectNamedPipe": (BOOL, [HANDLE]),
        "CreateEventW": (HANDLE, [LPVOID, BOOL, BOOL, LPCWSTR]),
        "SetEvent": (BOOL, [HANDLE]),
        "WaitForSingleObject": (DWORD, [HANDLE, DWORD]),
        "WaitForMultipleObjects": (DWORD, [DWORD, ct.POINTER(HANDLE), BOOL, DWORD]),
        "GetOverlappedResult": (BOOL, [HANDLE, _io, LPDWORD, BOOL]),
        "CancelIoEx": (BOOL, [HANDLE, _io]),
        "ReadFile": (BOOL, [HANDLE, LPVOID, DWORD, LPDWORD, _io]),
        "WriteFile": (BOOL, [HANDLE, LPVOID, DWORD, LPDWORD, _io]),
    },
)
advapi = _library(
    "advapi32",
    {
        "OpenProcessToken": (BOOL, [HANDLE, DWORD, ct.POINTER(HANDLE)]),
        "OpenThreadToken": (BOOL, [HANDLE, DWORD, BOOL, ct.POINTER(HANDLE)]),
        "GetTokenInformation": (BOOL, [HANDLE, ct.c_int, LPVOID, DWORD, LPDWORD]),
        "ConvertSidToStringSidW": (BOOL, [LPVOID, ct.POINTER(LPWSTR)]),
        "ConvertStringSecurityDescriptorToSecurityDescriptorW": (
            BOOL,
            [LPCWSTR, DWORD, ct.POINTER(LPVOID), LPVOID],
        ),
        "SetKernelObjectSecurity": (BOOL, [HANDLE, DWORD, LPVOID]),
        "ImpersonateNamedPipeClient": (BOOL, [HANDLE]),
        "RevertToSelf": (BOOL, []),
    },
)


def check(result: object) -> None:
    if not result:
        raise ct.WinError(ct.get_last_error())


def session_id(pid: int) -> int:
    session = DWORD()
    check(kernel.ProcessIdToSessionId(pid, ct.byref(session)))
    return session.value


def user_sid(*, client: bool = False) -> str:
    token = HANDLE()
    query = 0x0008
    if client:
        check(advapi.OpenThreadToken(kernel.GetCurrentThread(), query, True, ct.byref(token)))
    else:
        check(advapi.OpenProcessToken(kernel.GetCurrentProcess(), query, ct.byref(token)))
    try:
        size = DWORD()
        advapi.GetTokenInformation(token, 1, None, 0, ct.byref(size))
        check(ct.get_last_error() == 122 and size.value)  # ERROR_INSUFFICIENT_BUFFER
        info = ct.create_string_buffer(size.value)
        check(advapi.GetTokenInformation(token, 1, info, size, ct.byref(size)))
        # TOKEN_USER starts with a pointer to the SID.
        sid = LPWSTR()
        check(advapi.ConvertSidToStringSidW(LPVOID.from_buffer(info), ct.byref(sid)))
        try:
            if not sid.value:
                raise OSError("Empty user SID")
            return sid.value
        finally:
            kernel.LocalFree(sid)
    finally:
        kernel.CloseHandle(token)


def authorized(pipe: int, sid: str, session: int) -> bool:
    pid = DWORD()
    try:
        check(kernel.GetNamedPipeClientProcessId(pipe, ct.byref(pid)))
        if session_id(pid.value) != session:
            return False
        check(advapi.ImpersonateNamedPipeClient(pipe))
    except OSError:
        return False
    try:
        return user_sid(client=True) == sid
    except OSError:
        return False
    finally:
        check(advapi.RevertToSelf())


@contextmanager
def security(sid: str, permissions: str) -> Iterator[Security]:
    descriptor = LPVOID()
    sddl = f"D:P(A;;GA;;;SY)(A;;{permissions};;;{sid})"
    check(advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ct.byref(descriptor), None))
    try:
        yield Security(ct.sizeof(Security), descriptor, False)
    finally:
        kernel.LocalFree(descriptor)


@contextmanager
def mapping(sid: str, size: int) -> Iterator[tuple[str, mmap.mmap]]:
    name = "Solin.VirtualCamera.{" + str(uuid4()).upper() + "}.frames"
    path = str(Path(tempfile.gettempdir()) / name)
    # The native reader shares DELETE. Let Windows reclaim the file after
    # the last handle closes, even if the sidecar dies while a reader is live.
    access = 0xC0000000 | 0x00040000 | 0x00010000  # read/write, WRITE_DAC, DELETE
    flags = 0x04000000 | 0x100  # DELETE_ON_CLOSE, TEMPORARY
    with security(sid, "GA") as attributes:
        handle = kernel.CreateFileW(path, access, 7, ct.byref(attributes), 1, flags, None)
        check(handle != INVALID_HANDLE)
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY)
    except BaseException:
        kernel.CloseHandle(handle)
        raise
    try:
        with mmap.mmap(fd, size) as buffer:
            # Only the original mapping may write. Apply to the handle to avoid path races.
            with security(sid, "GRSD") as attributes:
                check(advapi.SetKernelObjectSecurity(handle, 4, attributes.descriptor))
            yield path, buffer
    finally:
        os.close(fd)
