"""Compile the actual Inno recipe without running setup or registering filters."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

if sys.platform != "win32":
    raise pytest.skip.Exception("Inno Setup requires Windows", allow_module_level=True)

from tests.e2e import test_installer_upgrade_smoke as smoke
from tests.e2e._windows_package import require_disposable_runner, required_file
from tests.support.windows_process import run_windows_process_tree


@pytest.mark.parametrize("rollback", [False, True])
def test_compile_installer(tmp_path: Path, rollback: bool) -> None:
    compiler = Path(os.environ["PROGRAMFILES(X86)"]) / "Inno Setup 6/ISCC.exe"
    if not compiler.is_file():
        pytest.skip("Inno Setup 6 is unavailable")
    recipe = Path(__file__).resolve().parents[2] / "packaging/windows/installer/setup.iss"
    payload = tmp_path / "tiny distribution"
    for arch in ("x64", "x86"):
        target = payload / "native/virtual-camera" / arch / "solin-virtual-camera.dll"
        target.parent.mkdir(parents=True)
        target.write_bytes(arch.encode())
    (payload / "Solin.exe").write_bytes(b"fixture")
    flags = ["/DMyVirtualCameraForceX86RegistrationFailure=1", "/Frollback-injection"] if rollback else []
    result = run_windows_process_tree(
        [
            compiler,
            f"/O{tmp_path}",
            f"/DMyDistDir={payload}",
            "/DMyAppVersion=26.1.0-beta.1",
            "/DMyWindowsVersion=26.1.0.1",
            *flags,
            recipe,
        ],
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    name = "rollback-injection" if rollback else "Solin-26.1.0-beta.1-windows-x86_64"
    assert (tmp_path / f"{name}.exe").is_file()


def test_installer_timeout_retains_diagnostics(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(command, **kwargs):
        log = kwargs["cwd"] / "setup.log"
        log.write_text("camera cleanup entered", encoding="utf-8-sig")
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(smoke, "run_windows_process_tree", blocked)
    with pytest.raises(subprocess.TimeoutExpired) as error:
        smoke._run(Path("private-probe.exe"))
    assert "camera cleanup entered" in error.value.__notes__


def test_rollback_rejects_unrelated_installer_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def rejected(command, **kwargs):
        log = kwargs["cwd"] / "setup.log"
        log.write_text("Failed before registration", encoding="utf-8-sig")
        return subprocess.CompletedProcess(command, 1)

    monkeypatch.setattr(smoke, "run_windows_process_tree", rejected)
    with pytest.raises(AssertionError) as error:
        smoke._run(Path("private-probe.exe"), rollback=True)
    assert "Failed before registration" in error.value.__notes__


def test_release_checks_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("SOLIN_BUILD_RUNNER", "self-hosted")
    monkeypatch.setenv("SOLIN_E2E_STRICT", "1")
    monkeypatch.delenv("SOLIN_NEW_INSTALLER", raising=False)
    with pytest.raises(AssertionError):
        require_disposable_runner()
    with pytest.raises(pytest.fail.Exception):
        required_file("SOLIN_NEW_INSTALLER")
