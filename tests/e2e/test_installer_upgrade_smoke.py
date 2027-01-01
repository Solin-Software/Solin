"""Exercise the actual Inno installers only on a disposable Windows release runner."""

import ctypes
import hashlib
import os
import subprocess
import sys
import tempfile
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path

import pytest

if sys.platform != "win32":
    raise pytest.skip.Exception("Windows installer smoke", allow_module_level=True)

import winreg

from tests.e2e._windows_package import (
    require_disposable_runner,
    required_file,
    verify_integrations,
    verify_startup,
)
from tests.support.packaging import DOCUMENTS
from tests.support.windows_process import run_windows_process_tree

_CLASSES = r"Software\Classes"
_CLSID = "{08AFA2E5-0293-4E56-9FE1-2A79DAE8E28F}"
_CATEGORY = "{860BB310-5D01-11D0-BD3B-00A0C911CE86}"
_CAMERA = rf"{_CLASSES}\CLSID\{_CLSID}"
_DEVICE = rf"{_CLASSES}\CLSID\{_CATEGORY}\Instance\{_CLSID}"
_VIEWS = {"x64": winreg.KEY_WOW64_64KEY, "x86": winreg.KEY_WOW64_32KEY}
_INSTALL = r"Software\Solin\Solin"


def _value(hive: int, key: str, name: str = "", view: int = winreg.KEY_WOW64_64KEY):
    try:
        with winreg.OpenKey(hive, key, 0, winreg.KEY_READ | view) as handle:
            return winreg.QueryValueEx(handle, name)[0]
    except FileNotFoundError:
        return None


def _assert_clean(hive: int) -> None:
    for view in _VIEWS.values():
        for key in (_CAMERA, _DEVICE, _INSTALL):
            with pytest.raises(FileNotFoundError), winreg.OpenKey(hive, key, 0, winreg.KEY_READ | view):
                pytest.fail(f"Unexpected registration: {key}")
    for doc in DOCUMENTS.values():
        assert _value(hive, rf"{_CLASSES}\.{doc.extension}\OpenWithProgids", doc.progid) is None
        assert _value(hive, rf"{_CLASSES}\{doc.progid}\shell\open\command") is None
    assert _value(hive, r"Software\RegisteredApplications", "Solin") is None


def _assert_documents(hive: int, root: Path) -> None:
    capabilities = _value(hive, r"Software\RegisteredApplications", "Solin")
    assert capabilities
    for kind, doc in DOCUMENTS.items():
        extension = f".{doc.extension}"
        progid = doc.progid
        assert _value(winreg.HKEY_CURRENT_USER, rf"{_CLASSES}\{extension}") == "Other.Document"
        assert _value(hive, rf"{_CLASSES}\{extension}\OpenWithProgids", progid) == ""
        assert _value(hive, rf"{_CLASSES}\Applications\Solin.exe\SupportedTypes", extension) == ""
        assert _value(hive, rf"{capabilities}\FileAssociations", extension) == progid
        assert _value(hive, rf"{_CLASSES}\{progid}", "FriendlyTypeName") == doc.name
        assert _value(hive, rf"{_CLASSES}\{progid}", "Content Type") == f"application/vnd.solin.{kind}+zip"
        assert _value(hive, rf"{_CLASSES}\{progid}\shell\open\command") == f'"{root / "Solin.exe"}" "%1"'
        icon = _value(hive, rf"{_CLASSES}\{progid}\DefaultIcon")
        assert icon and Path(icon.removesuffix(",0")).is_file()


def _assert_camera_pair(hive: int, root: Path) -> dict[str, Path]:
    data = {
        arch: (root / "native/virtual-camera" / arch / "solin-virtual-camera.dll").read_bytes()
        for arch in _VIEWS
    }
    hashes = ":".join(hashlib.sha256(data[arch]).hexdigest() for arch in ("x64", "x86"))
    pair = hashlib.sha256(hashes.encode("ascii")).hexdigest()[:20]
    base = Path(os.environ["PROGRAMFILES" if hive == winreg.HKEY_LOCAL_MACHINE else "LOCALAPPDATA"])
    paths = {}
    for arch, view in _VIEWS.items():
        key = rf"{_CAMERA}\InprocServer32"
        dll = _value(hive, key, view=view)
        assert (
            dll
            and Path(dll) == base / "Solin/VirtualCamera/versions" / pair / arch / "solin-virtual-camera.dll"
        )
        assert Path(dll).read_bytes() == data[arch]
        assert _value(hive, key, "ThreadingModel", view) == "Both"
        assert _value(hive, _DEVICE, "FriendlyName", view) == "Solin Virtual Camera"
        assert _value(hive, _DEVICE, "FilterData", view)
        paths[arch] = Path(dll)
    return paths


def _run(executable: Path, *options: str, rollback: bool = False) -> None:
    # Wait for Inno's second phase, including when the original launcher has exited.
    with tempfile.TemporaryDirectory() as directory:
        log = Path(directory) / "setup.log"
        command = [executable, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", f"/LOG={log}", *options]
        try:
            result = run_windows_process_tree(command, cwd=Path(directory), timeout=240)
            assert (result.returncode != 0) == rollback, (result.returncode, result.stdout, result.stderr)
            if rollback:
                assert "Injected x86 DirectShow registration failure" in log.read_text(encoding="utf-8-sig")
        except (AssertionError, subprocess.TimeoutExpired) as error:
            if log.exists():
                error.add_note(log.read_text(encoding="utf-8-sig", errors="replace")[-16000:])
            raise


def _uninstall(root: Path) -> None:
    [executable] = root.glob("unins*.exe")
    _run(executable)
    assert not (root / "Solin.exe").exists()


@contextmanager
def _legacy_settings():
    """Seed the predecessor's real storage locations on a clean release VM."""
    user = winreg.HKEY_CURRENT_USER
    settings = {
        (r"Software\Solin\GlobalApp", "last_active_profile"): "smoke",
        (r"Software\Solin_smoke\App", "language"): "pt_BR",
        **{(rf"{_CLASSES}\.{doc.extension}", ""): "Other.Document" for doc in DOCUMENTS.values()},
    }
    catalog = Path(os.environ["APPDATA"]) / "Solin/Solin"
    files = {
        catalog / "profiles.json": b'{"profiles":[{"id":"smoke","name":"Smoke"}]}',
        catalog / "profiles/smoke/images/photo.png": os.urandom(32),
    }

    def remove_value(key: str, name: str) -> None:
        with suppress(FileNotFoundError), winreg.OpenKey(user, key, 0, winreg.KEY_SET_VALUE) as handle:
            winreg.DeleteValue(handle, name)

    with ExitStack() as cleanup:
        for (key, name), value in settings.items():
            assert _value(user, key, name) is None
            with winreg.CreateKey(user, key) as handle:
                winreg.SetValueEx(handle, name, 0, winreg.REG_SZ, value)
            cleanup.callback(remove_value, key, name)
        for path, data in files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as stream:
                cleanup.callback(path.unlink, missing_ok=True)
                stream.write(data)
        yield
        for (key, name), value in settings.items():
            assert _value(user, key, name) == value
        for path, data in files.items():
            assert path.read_bytes() == data


@pytest.mark.parametrize("machine", [False, True], ids=["upgrade-user", "clean-machine"])
def test_installer_lifecycle(tmp_path: Path, machine: bool) -> None:
    if os.getenv("SOLIN_E2E_ALLOW_INSTALLER_MUTATION") != "1":
        if os.getenv("SOLIN_E2E_STRICT") == "1":
            pytest.fail("Missing disposable installer opt-in")
        pytest.skip("Installer smoke requires a disposable Windows runner")
    require_disposable_runner()
    if machine:
        assert ctypes.windll.shell32.IsUserAnAdmin(), "Machine install requires an elevated runner"
    hive = winreg.HKEY_LOCAL_MACHINE if machine else winreg.HKEY_CURRENT_USER
    other = winreg.HKEY_CURRENT_USER if machine else winreg.HKEY_LOCAL_MACHINE
    _assert_clean(hive)
    _assert_clean(other)
    installer = required_file("SOLIN_NEW_INSTALLER")
    rollback = required_file("SOLIN_ROLLBACK_INSTALLER")
    root = tmp_path / "Solin Installation"
    options = ("/ALLUSERS" if machine else "/CURRENTUSER", f"/DIR={root}")
    with _legacy_settings():
        try:
            if not machine:
                _run(required_file("SOLIN_OLD_INSTALLER"), *options)
                assert (root / "Solin.exe").is_file()
            sentinel = root / "native/user-kept.txt"
            sentinel.parent.mkdir(parents=True, exist_ok=True)
            sentinel.write_bytes(b"unrelated")
            retired = [
                root / name
                for name in (
                    "solin/qml/solin-qml.rcc",
                    "pylibobs/retired.pyd",
                    "native/media-engine/old.dll",
                    "backports/zstd/old.pyd",
                )
            ]
            for path in retired:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            _run(installer, *options)
            assert all(not path.exists() for path in retired)
            assert _value(hive, _INSTALL, "InstallScope") == ("machine" if machine else "user")
            installed_path = _value(hive, _INSTALL, "InstallPath")
            assert installed_path and Path(installed_path) == root
            _assert_documents(hive, root)
            _assert_clean(other)
            verify_integrations(root / "Solin.exe", tmp_path)
            paths = _assert_camera_pair(hive, root)
            _run(rollback, *options, rollback=True)
            assert _assert_camera_pair(hive, root) == paths
            verify_startup(root / "Solin.exe", tmp_path)

            # Hold a consumer's mapping across repair, uninstall and immediate reinstall.
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.LoadLibraryW.argtypes = [ctypes.c_wchar_p]
            kernel.LoadLibraryW.restype = ctypes.c_void_p
            kernel.FreeLibrary.argtypes = [ctypes.c_void_p]
            handle = kernel.LoadLibraryW(str(paths["x64"]))
            assert handle
            try:
                _run(installer, *options)
                assert _assert_camera_pair(hive, root) == paths
                _uninstall(root)
                _assert_clean(hive)
                assert paths["x64"].is_file()
                _run(installer, *options)
                assert _assert_camera_pair(hive, root) == paths
                _assert_documents(hive, root)
            finally:
                assert kernel.FreeLibrary(handle)
        finally:
            primary_error = sys.exception()
            if any(root.glob("unins*.exe")):
                try:
                    _uninstall(root)
                except (OSError, AssertionError, ValueError, subprocess.SubprocessError) as error:
                    if primary_error is None:
                        raise
                    primary_error.add_note(f"Uninstall cleanup failed: {error}")
        _assert_clean(hive)
        _assert_clean(other)
        assert all(not path.exists() for path in paths.values())
        assert sentinel.read_bytes() == b"unrelated"
