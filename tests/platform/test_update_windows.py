"""Exercise setup identity without changing the machine's registry or running Setup."""

import sys
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from solin.core.updates import installer, windows
from solin.core.updates.download import cleanup_pending_update

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows installation metadata")


@pytest.mark.parametrize("scope", ["user", "machine"])
def test_auto_setup_requires_one_matching_scope_and_unelevated_process(monkeypatch, tmp_path, scope):
    executable = tmp_path / "Solin.exe"
    executable.touch()
    values = {scope: {"InstallPath": str(tmp_path), "InstallScope": scope}}
    elevated = False

    def open_key(hive, *args):
        if hive not in values:
            raise FileNotFoundError
        return nullcontext(hive)

    registry = SimpleNamespace(
        HKEY_CURRENT_USER="user",
        HKEY_LOCAL_MACHINE="machine",
        KEY_READ=1,
        KEY_WOW64_64KEY=2,
        REG_SZ=1,
        OpenKey=open_key,
        QueryValueEx=lambda hive, key: (values[hive][key], 1),
    )
    monkeypatch.setattr(windows, "winreg", registry)
    monkeypatch.setattr(windows, "sys", SimpleNamespace(platform="win32", executable=str(executable)))
    shell = SimpleNamespace(IsUserAnAdmin=lambda: elevated)
    monkeypatch.setattr(windows, "ctypes", SimpleNamespace(windll=SimpleNamespace(shell32=shell)))
    assert installer.windows_installation_present()
    assert installer.windows_auto_update_available()
    elevated = True
    assert not installer.windows_auto_update_available()
    elevated = False
    other = "user" if scope == "machine" else "machine"
    values[other] = dict(values[scope], InstallScope=other)
    assert not installer.windows_auto_update_available()
    values.pop(other)
    values[scope]["InstallPath"] = str(tmp_path.parent)
    assert not installer.windows_installation_present()
    (tmp_path / "unins000.exe").touch()
    assert installer.windows_installation_present()
    assert not installer.windows_auto_update_available()


def test_cleanup_retries_locked_automatic_setup_without_touching_other_files(tmp_path):
    package = tmp_path / "SolinUpdate.exe"
    package.touch()
    assisted = tmp_path / "another.exe"
    assisted.touch()
    with package.open("rb"):
        cleanup_pending_update(tmp_path)
        assert package.exists()
    cleanup_pending_update(tmp_path)
    assert not package.exists() and assisted.exists()
