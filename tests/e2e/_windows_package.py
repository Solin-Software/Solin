"""Windows release probes for the standalone and installed executables."""

import ctypes
import json
import os
import subprocess
import sys
from ctypes import wintypes
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from uuid import uuid4

import pytest

if sys.platform != "win32":
    raise ImportError("Windows packaging requires Windows")

from tests.support.windows_process import run_windows_process_tree
from tools.native import virtual_camera


def required_file(variable: str) -> Path:
    value = os.getenv(variable)
    if not value:
        if os.getenv("SOLIN_E2E_STRICT") == "1":
            pytest.fail(f"Missing required release input: {variable}")
        pytest.skip(f"Set {variable} to run Windows release smoke tests")
    path = Path(value).resolve(strict=True)
    assert path.is_file(), path
    return path


def require_disposable_runner() -> None:
    # Qt resolves AppLocalDataLocation using Known Folders, independent of LOCALAPPDATA.
    assert os.getenv("GITHUB_ACTIONS") == "true" and os.getenv("SOLIN_BUILD_RUNNER") == "github-hosted", (
        "Live installer and desktop tests require a disposable Windows runner"
    )


def package_environment() -> dict[str, str]:
    env = os.environ.copy()
    for key in (
        "PYTHONHOME",
        "PYTHONPATH",
        "QML_IMPORT_PATH",
        "QML2_IMPORT_PATH",
        "QT_PLUGIN_PATH",
        "SOLIN_RUNTIME",
        "VIRTUAL_ENV",
    ):
        env.pop(key, None)
    system = Path(env["SYSTEMROOT"])
    env["PATH"] = os.pathsep.join(map(str, (system / "System32", system)))
    return env


def verify_integrations(executable: Path, cwd: Path) -> None:
    root = executable.parent
    virtual_camera.verify(root / "native/virtual-camera")
    for name in (
        "solin/ui/Main.qml",
        "runtime/qml/Solin/Surface/solinsurface.dll",
        "runtime/solin-producer.dll",
        "sideview/sideview_native.dll",
    ):
        assert (root / name).is_file(), name
    result = run_windows_process_tree(
        [executable, "--verify-zoom-runtime"], env=package_environment(), cwd=cwd, timeout=30
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout) == {"schema": "solin.zoom-runtime.v1", "ok": True}
    # WebView2 may keep files locked after Solin exits. Wait for the whole job before cleanup.
    with TemporaryDirectory(prefix="solin-browser-") as directory:
        result = run_windows_process_tree(
            [executable, "--verify-browser-runtime", Path(directory) / "profile"],
            env=package_environment(),
            cwd=cwd,
            timeout=35,
        )
        assert result.returncode == 0, result.stdout + result.stderr


def verify_startup(executable: Path, cwd: Path) -> None:
    """Wait for the UI event loop, exercise a second launch and request a graceful close."""
    require_disposable_runner()
    from PySide6.QtCore import QCoreApplication

    from solin.features.compositions.model import Document, Preset
    from solin.features.compositions.transfer import export_preset
    from solin.features.playlists.transfer import export_native_playlist
    from solin.platform.file_open.ipc import forward

    application = QCoreApplication.instance() or QCoreApplication([])
    assert application
    playlist = cwd / "First list.solinplaylist"
    composition = cwd / "Second layout.solincomposition"
    export_native_playlist({"name": "List", "items": []}, playlist)
    export_preset(Preset("layout", "Layout", Document(())), composition, cwd, Event())
    name = f"SolinSmoke-{uuid4().hex}"
    env = dict(package_environment(), SOLIN_IPC_SERVER_NAME=name)
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user.FindWindowW.restype = wintypes.HWND
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.IsWindowVisible.argtypes = [wintypes.HWND]
    user.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    log = cwd / "startup.log"
    with (
        log.open("wb") as stream,
        subprocess.Popen([executable], env=env, cwd=cwd, stdout=stream, stderr=subprocess.STDOUT) as process,
    ):
        try:
            assert forward(name, (), timeout=30), "No acknowledgement from the primary instance"
            second = run_windows_process_tree(
                [executable, playlist, composition], env=env, cwd=cwd, timeout=30
            )
            assert second.returncode == 0, second.stdout + second.stderr
            window = user.FindWindowW(None, "Solin")
            pid = wintypes.DWORD()
            assert window and user.GetWindowThreadProcessId(window, ctypes.byref(pid))
            assert pid.value == process.pid and user.IsWindowVisible(window)
            assert user.PostMessageW(window, 0x0010, 0, 0)  # WM_CLOSE
            assert process.wait(timeout=30) == 0
        except BaseException as error:
            error.add_note(log.read_text(encoding="utf-8", errors="replace")[-16000:])
            raise
        finally:
            if process.poll() is None:
                process.kill()
