"""Launch the delivered AppImage on an isolated X11 display without FUSE."""

import os
import shutil
import signal
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import closing, contextmanager, suppress
from pathlib import Path
from threading import Event
from uuid import uuid4

import pytest

from tests.e2e._runtime import verify_graphics, verify_https

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Requires X11 under Xvfb")


def _artifact(variable: str) -> Path:
    if not (value := os.getenv(variable)):
        if os.getenv("SOLIN_E2E_STRICT") == "1":
            pytest.fail(f"Missing {variable}")
        pytest.skip(f"Set {variable} to run the AppImage smoke test")
    path = Path(value).resolve(strict=True)
    assert path.is_file()
    return path


@pytest.fixture
def desktop(tmp_path: Path) -> Iterator[dict[str, str]]:
    env = os.environ.copy()
    for key in ("PYTHONPATH", "SOLIN_RUNTIME", "QML_IMPORT_PATH", "QML2_IMPORT_PATH", "QT_PLUGIN_PATH"):
        env.pop(key, None)
    for key in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR"):
        directory = tmp_path / key
        directory.mkdir(mode=0o700)
        env[key] = str(directory)
    # Keep Unix socket paths short even below long pytest temporary directories.
    with tempfile.TemporaryDirectory(prefix="solin-") as temp:
        yield env | {
            "APPIMAGE_EXTRACT_AND_RUN": "1",
            "QT_QPA_PLATFORM": "xcb",
            "SOLIN_IPC_SERVER_NAME": f"sln-{uuid4().hex}",
            "TMPDIR": temp,
        }


@contextmanager
def _running(image: Path, env: dict[str, str]) -> Iterator[None]:
    if sys.platform != "linux":
        raise RuntimeError("AppImage smoke requires Linux")
    # The type-2 runtime may fork AppRun. Stop the entire isolated group on failure too.
    with subprocess.Popen([image], cwd=image.parent, env=env, start_new_session=True) as process:
        try:
            subprocess.run(
                ["xdotool", "search", "--sync", "--onlyvisible", "--name", "^Solin$"],
                env=env,
                timeout=60,
                check=True,
            )
            assert process.poll() is None
            yield
            assert process.poll() is None
        finally:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                raise


def test_appimage_https(tmp_path: Path, desktop: dict[str, str]) -> None:
    verify_https(_artifact("SOLIN_PACKAGED_EXE"), tmp_path, desktop)


def test_appimage_graphics(tmp_path: Path, desktop: dict[str, str]) -> None:
    verify_graphics(_artifact("SOLIN_PACKAGED_EXE"), tmp_path, desktop)


def test_appimage_file_open(tmp_path: Path, desktop: dict[str, str]) -> None:
    image = _artifact("SOLIN_PACKAGED_EXE")
    from solin.features.compositions.model import Document, Preset
    from solin.features.compositions.transfer import export_preset
    from solin.features.playlists.transfer import export_native_playlist

    playlist = tmp_path / "First list.solinplaylist"
    composition = tmp_path / "Second layout.solincomposition"
    export_native_playlist({"name": "List", "items": []}, playlist)
    export_preset(Preset("layout", "Layout", Document(())), composition, tmp_path, Event())
    # Extract just the shipped desktop metadata. Query GIO in a private data
    # directory so a pre-existing system association cannot hide missing magic.
    subprocess.run([image, "--appimage-extract", "usr/share/*"], cwd=tmp_path, check=True, timeout=30)
    share = tmp_path / "squashfs-root/usr/share"
    probe = desktop | {"XDG_DATA_DIRS": str(share), "LC_ALL": "C"}
    for document in (playlist, composition):
        kind = document.suffix.removeprefix(".solin")
        opaque = tmp_path / kind
        shutil.copyfile(document, opaque)
        for path in (document, opaque):
            info = subprocess.check_output(
                ["gio", "info", "-a", "standard::content-type", path], env=probe, text=True, timeout=10
            )
            assert f"application/vnd.solin.{kind}+zip" in info
    with _running(image, desktop):
        # A second invocation must hand the selection to the active instance, ACK and exit.
        subprocess.run([image, playlist, composition], cwd=tmp_path, env=desktop, check=True, timeout=60)


def test_appimage_replacement(tmp_path: Path, desktop: dict[str, str]) -> None:
    previous = _artifact("SOLIN_OLD_APPIMAGE")
    current = _artifact("SOLIN_PACKAGED_EXE")
    from solin.features.profiles.repository import ProfileRepository

    installed = tmp_path / "Installed Solin.AppImage"

    def install(source: Path) -> None:
        replacement = tmp_path / "replacement"
        shutil.copyfile(source, replacement)
        replacement.chmod(0o755)
        replacement.replace(installed)

    install(previous)
    with _running(installed, desktop):
        pass
    # A first import must leave both the catalog and the referenced media intact.
    legacy = Path(desktop["XDG_DATA_HOME"]) / "Solin/Solin"
    media = legacy / "profiles/upgrade/images/photo.png"
    media.parent.mkdir(parents=True, exist_ok=True)
    sentinels = {
        legacy / "profiles.json": b'{"profiles":[{"id":"upgrade","name":"Upgrade"}]}',
        media: os.urandom(32),
    }
    for path, data in sentinels.items():
        path.write_bytes(data)
    database = legacy / "desktop/solin.sqlite3"
    with closing(ProfileRepository(database)) as profiles:
        expected = {profiles.create(name): name for name in ("First", "Second")}
        first_run = profiles.needs_profile_import()
    install(current)
    with _running(installed, desktop):
        subprocess.run([installed], env=desktop, cwd=tmp_path, check=True, timeout=60)
    for path, data in sentinels.items():
        assert path.read_bytes() == data
    with closing(ProfileRepository(database)) as profiles:
        actual = profiles.load_catalog()
        assert not profiles.needs_profile_import()
        assert expected.items() <= actual.items()
        assert sorted(actual.values()) == (
            ["First", "Second", "Upgrade"] if first_run else ["First", "Second"]
        )
