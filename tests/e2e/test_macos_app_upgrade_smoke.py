"""Check the signed bundle and an in-place update using a disposable macOS home."""

import json
import os
import plistlib
import shutil
import subprocess
import sys
from contextlib import closing
from importlib import import_module
from pathlib import Path
from threading import Event
from uuid import uuid4

import pytest

from solin.core.releases.manifest import MACOS_MINIMUM_VERSION
from tests.e2e._runtime import verify_graphics, verify_https, verify_window_capture

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="Requires a native macOS desktop")
_EXECUTABLE = Path("Contents/MacOS/main")


@pytest.fixture
def executable() -> Path:
    if not (value := os.getenv("SOLIN_PACKAGED_EXE")):
        if os.getenv("SOLIN_E2E_STRICT") == "1":
            pytest.fail("Missing SOLIN_PACKAGED_EXE")
        pytest.skip("Set SOLIN_PACKAGED_EXE to the signed macOS executable")
    path = Path(value).resolve(strict=True)
    assert path.is_file() and os.access(path, os.X_OK)
    assert path.relative_to(path.parents[2]) == _EXECUTABLE
    return path


def _environment(home: Path) -> dict[str, str]:
    return {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(home),
        "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
        "CFFIXED_USER_HOME": str(home),
        "QT_QPA_PLATFORM": "cocoa",
        "SOLIN_IPC_SERVER_NAME": f"Solin-{uuid4().hex}",
    }


def test_signed_https(executable: Path, tmp_path: Path) -> None:
    verify_https(executable, tmp_path, _environment(tmp_path))


def test_signed_graphics(executable: Path, tmp_path: Path) -> None:
    verify_graphics(executable, tmp_path, _environment(tmp_path))


def test_signed_window_capture(executable: Path, tmp_path: Path) -> None:
    verify_window_capture([executable], tmp_path, _environment(tmp_path))


def test_signed_cocoa_runtime(executable: Path, tmp_path: Path) -> None:
    bundle = executable.parents[2]
    subprocess.run(["codesign", "--verify", "--deep", "--strict", bundle], check=True)
    info = plistlib.loads((bundle / "Contents/Info.plist").read_bytes())
    assert info["LSMinimumSystemVersion"] == MACOS_MINIMUM_VERSION
    assert info["CFBundleExecutable"] == executable.name
    result = subprocess.run(
        [executable, "--verify-macos-runtime"],
        env=_environment(tmp_path),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"schema": "solin.macos-runtime.v1", "ok": True}
    assert not list(tmp_path.rglob("solin.sqlite3"))


def _start_and_forward(executable: Path, home: Path) -> None:
    from PySide6.QtCore import QCoreApplication

    from solin.features.compositions.model import Document, Preset
    from solin.features.compositions.transfer import export_preset
    from solin.features.playlists.transfer import export_native_playlist
    from solin.platform.file_open.ipc import forward

    application = QCoreApplication.instance() or QCoreApplication([])
    assert application
    env = _environment(home)
    playlist = home / "First list.solinplaylist"
    composition = home / "Second layout.solincomposition"
    export_native_playlist({"name": "List", "items": []}, playlist)
    export_preset(Preset("layout", "Layout", Document(())), composition, home, Event())
    log = home / "startup.log"
    with (
        log.open("wb") as stream,
        subprocess.Popen([executable], cwd=home, env=env, stdout=stream, stderr=subprocess.STDOUT) as process,
    ):
        try:
            assert forward(env["SOLIN_IPC_SERVER_NAME"], (), timeout=30), (
                "Desktop did not acknowledge startup"
            )
            result = subprocess.run(
                [executable, playlist, composition],
                cwd=home,
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert result.returncode == 0, result.stderr
            running = import_module("AppKit").NSRunningApplication
            app = running.runningApplicationWithProcessIdentifier_(process.pid)
            assert app is not None and app.terminate()
            assert process.wait(timeout=30) == 0
        except BaseException as error:
            error.add_note(log.read_text(encoding="utf-8", errors="replace")[-16000:])
            raise
        finally:
            if process.poll() is None:
                process.kill()


def test_app_startup_and_replacement(executable: Path, tmp_path: Path) -> None:
    from solin.features.profiles.repository import ProfileRepository

    support = tmp_path / "Library/Application Support"
    database = support / "Solin/Solin/desktop/solin.sqlite3"
    legacy = support / "Solin/Solin/profiles.json"
    legacy.parent.mkdir(parents=True)
    sentinel = b'{"profiles":[{"id":"a","name":"East"},{"id":"b","name":"West"}]}'
    legacy.write_bytes(sentinel)

    previous = os.getenv("SOLIN_OLD_MACOS_APP")
    if previous:
        installed = tmp_path / "Applications/Solin.app"
        installed.parent.mkdir()
        subprocess.run(["ditto", previous, installed], check=True)
        assert (installed / _EXECUTABLE).is_file()
        with closing(ProfileRepository(database)) as profiles:
            expected = {profiles.create(name): name for name in ("First", "Second")}
        shutil.rmtree(installed)
        subprocess.run(["ditto", executable.parents[2], installed], check=True)
        executable = installed / _EXECUTABLE
    else:
        expected = {}

    _start_and_forward(executable, tmp_path)
    assert legacy.read_bytes() == sentinel
    assert database.is_file()
    with closing(ProfileRepository(database)) as profiles:
        actual = profiles.load_catalog()
        assert expected.items() <= actual.items()
        assert sorted(actual.values()) == sorted([*expected.values(), "East", "West"])
        assert not profiles.needs_profile_import()
