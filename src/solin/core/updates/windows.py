"""Inno Setup installation identity and named-event protocol."""

import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from solin.core.http_tasks import Cancellation
from solin.core.releases.manifest import ReleaseAsset

from .download import verify_stream

if sys.platform == "win32":
    import _winapi
    import ctypes
    import msvcrt
    import winreg

_REGISTRY_PATH = r"Software\Solin\Solin"
_FILE_SHARE_READ = 1
_READY_TIMEOUT_MS = 180_000


@dataclass(frozen=True, slots=True)
class Installation:
    path: Path
    scope: str


def installation(*, automatic: bool = False) -> Installation | None:
    if sys.platform != "win32":
        return None
    try:
        if automatic and ctypes.windll.shell32.IsUserAnAdmin():
            return None
        executable = Path(sys.executable).resolve(strict=True)
        if executable.name.lower() != "solin.exe":
            return None
        matches: list[Installation] = []
        for hive, scope in ((winreg.HKEY_CURRENT_USER, "user"), (winreg.HKEY_LOCAL_MACHINE, "machine")):
            try:
                with winreg.OpenKey(hive, _REGISTRY_PATH, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
                    value, kind = winreg.QueryValueEx(key, "InstallPath")
                    registered, _ = winreg.QueryValueEx(key, "InstallScope")
            except FileNotFoundError:
                continue
            if kind != winreg.REG_SZ or not isinstance(value, str) or registered != scope:
                continue
            path = Path(value)
            if path.is_absolute() and path == executable.parent:
                matches.append(Installation(path, scope))
        return matches[0] if len(matches) == 1 else None
    except (OSError, ValueError):
        return None


def has_uninstaller() -> bool:
    if sys.platform != "win32":
        return False
    try:
        executable = Path(sys.executable).resolve(strict=True)
        return executable.name.lower() == "solin.exe" and any(
            item.is_file() for item in executable.parent.glob("unins[0-9][0-9][0-9].exe")
        )
    except OSError:
        return False


def _open_package(path: Path):
    if sys.platform != "win32":
        raise RuntimeError("Windows setup requires Windows")
    if path.is_symlink() or not path.is_file():
        raise ValueError("Invalid setup path")
    # Deny writers and replacement from on-disk verification through process creation.
    handle = _winapi.CreateFile(
        str(path), _winapi.GENERIC_READ, _FILE_SHARE_READ, 0, _winapi.OPEN_EXISTING, 0, 0
    )
    try:
        descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except OSError:
        _winapi.CloseHandle(handle)
        raise
    return os.fdopen(descriptor, "rb")


class WindowsSetup:
    """Keep the cancellation event available until the shell commits to closing."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise RuntimeError("Windows setup requires Windows")
        self._token = uuid4().hex
        self._cancel = _winapi.CreateEventW(0, True, False, "Local\\SolinUpdateCancel-" + self._token)
        self._process: subprocess.Popen[bytes] | None = None

    def start(self, path: Path, asset: ReleaseAsset, cancelled: Cancellation) -> None:
        if sys.platform != "win32":
            raise RuntimeError("Windows setup requires Windows")
        installed = installation(automatic=True)
        if installed is None:
            raise RuntimeError("This installation requires assisted setup")
        ready = _winapi.CreateEventW(0, True, False, "Local\\SolinUpdateReady-" + self._token)
        try:
            with _open_package(path) as package:
                verify_stream(package, asset, cancelled)
                if cancelled.is_set():
                    return
                self._process = subprocess.Popen(
                    [
                        str(path),
                        "/SILENT",
                        "/NORESTART",
                        "/NOCLOSEAPPLICATIONS",
                        "/ALLUSERS" if installed.scope == "machine" else "/CURRENTUSER",
                        f"/DIR={installed.path}",
                        f"/SOLINUPDATE={self._token}",
                        f"/SOLINPID={os.getpid()}",
                    ],
                    close_fds=True,
                )
            process = _winapi.OpenProcess(_winapi.SYNCHRONIZE, False, self._process.pid)
            try:
                result = _winapi.WaitForMultipleObjects(
                    [self._cancel, process, ready], False, _READY_TIMEOUT_MS
                )
                if result == _winapi.WAIT_TIMEOUT:
                    raise TimeoutError("Setup did not become ready")
                if result != 2 and not cancelled.is_set():
                    raise RuntimeError("Setup was cancelled or failed before becoming ready")
            finally:
                _winapi.CloseHandle(process)
        finally:
            _winapi.CloseHandle(ready)

    def cancel(self) -> None:
        if sys.platform == "win32" and self._cancel:
            _winapi.SetEvent(self._cancel)

    def close(self, *, accepted: bool = False) -> None:
        if sys.platform == "win32" and self._cancel:
            if not accepted:
                self.cancel()
            _winapi.CloseHandle(self._cancel)
            self._cancel = 0
