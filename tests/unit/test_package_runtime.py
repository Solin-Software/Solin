"""Exercise the standalone layout without invoking a compiler or installing the application."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from PySide6.QtCore import QLibraryInfo

from scripts import package_qml_runtime as qml
from scripts import package_runtime as package
from solin.core.languages import LANGUAGES


def test_staged_qml_can_resolve_the_desktop_without_the_sdk(tmp_path: Path) -> None:
    qml.stage_modules(tmp_path / "qml")
    package.stage_application(tmp_path)
    ui = tmp_path / "solin/ui"
    assert not list(ui.rglob("*.ts"))
    assert {p.stem for p in (ui / "i18n").glob("*.qm")} == {
        language.catalog for language in LANGUAGES.values()
    }
    assert (tmp_path / "solin/resources/assets/icon.ico").is_file()
    assert (tmp_path / "solin/resources/remote_control/media/index.html").is_file()
    assert (tmp_path / "sideview/quick/SideView.qml").is_file()
    assert (tmp_path / "sideview" / package.SIDEVIEW_LIBRARY).is_file()
    # A fresh process prevents registered QML modules and global style state from leaking in.
    # The copied plugins no longer have their wheel-relative loader paths.
    environment = os.environ.copy()
    if sys.platform != "win32":
        loader = "DYLD_FRAMEWORK_PATH" if sys.platform == "darwin" else "LD_LIBRARY_PATH"
        environment[loader] = QLibraryInfo.path(QLibraryInfo.LibraryPath.LibrariesPath)
    subprocess.run(
        [sys.executable, "-c", _QML_PROBE, str(tmp_path)],
        env=environment,
        check=True,
        timeout=45,
    )


_QML_PROBE = """
import sys
from pathlib import Path
from PySide6.QtCore import QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlComponent, QQmlEngine
from solin.bootstrap import configure_controls, register_browser_types

stage = Path(sys.argv[1])
app = QGuiApplication(["probe", "-platform", "offscreen"])
configure_controls()
register_browser_types()
engine = QQmlEngine()
engine.setImportPathList([str(stage / "qml"), str(stage / "solin/ui")])
for relative in ("Main.qml", "browser/BrowserSurface.qml"):
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(stage / "solin/ui" / relative)))
    if not component.isReady():
        raise RuntimeError(component.errorString())
"""


@pytest.mark.parametrize("library", ["qt6webenginecore.dll", "libQt6WebEngineCore.so.6", "QtWebEngineCore"])
def test_runtime_rejects_a_second_browser_engine(tmp_path: Path, library: str) -> None:
    for name in ("Qt6WebSockets.dll", "libQt6Pdf.so.6", "QtQuick"):
        (tmp_path / name).touch()
    qml.verify_runtime(tmp_path)
    (tmp_path / library).touch()
    with pytest.raises(RuntimeError, match=library):
        qml.verify_runtime(tmp_path)


def test_incomplete_native_build_preserves_previous_package(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    installed = dist / "runtime"
    installed.mkdir(parents=True)
    (installed / "installed").write_bytes(b"good")
    source = tmp_path / "prepared"
    source.mkdir()
    with pytest.raises((RuntimeError, FileNotFoundError)):
        package.stage(dist, source)
    assert (installed / "installed").read_bytes() == b"good"


@pytest.mark.parametrize(
    ("system", "arch", "capture"),
    [
        ("macos", "arm64", "obs-plugins/solin-window-capture.dylib"),
        ("macos", "x86_64", "obs-plugins/solin-window-capture.dylib"),
        ("windows", "x86_64", "core/solin-window-capture/solin-window-capture.dll"),
        ("linux", "x86_64", None),
    ],
)
def test_stage_native_requires_platform_capture_module(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, system: str, arch: str, capture: str | None
) -> None:
    monkeypatch.setattr(package.inputs, "target", lambda: (system, arch))
    source, destination = tmp_path / "prepared", tmp_path / "staged"
    root = source / "pylibobs/_libs" / system / arch
    surface = "solinsurface" if system == "windows" else "libsolinsurface"
    for path in (
        source / package.EXTRACTOR,
        source / f"solin-producer{package.EXTENSION}",
        source / package.SURFACE / "qmldir",
        source / package.SURFACE / f"{surface}{package.EXTENSION}",
        source / "pylibobs/__init__.py",
        source / "pylibobs/_ffi.py",
        source / "pylibobs/LICENSE",
        source / "room" / package.room.GALENE,
        source / "room" / package.room.BRIDGE,
        source / "room" / package.room.GALENE_LICENSE,
        package.module_binary_path(root, system, "solin-media-source"),
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"prepared")
    if system == "macos":
        (root / "obs-plugins/solin-recording-audio.dylib").write_bytes(b"audio")
    if capture:
        binary = root / capture
        binary.parent.mkdir(parents=True, exist_ok=True)
        binary.touch()
        with pytest.raises(RuntimeError, match="solin-window-capture"):
            package._stage_native(source, destination)
        assert not destination.exists()
        binary.write_bytes(b"capture")
    package._stage_native(source, destination)
    if capture:
        assert (destination / root.relative_to(source) / capture).read_bytes() == b"capture"


# Exercise real pipes, including the order of open, progress and shutdown.
_SIDECAR = """
import os
import sys
import wave
from pathlib import Path
from solin.core.media import protocol

mode, argument = sys.argv[1:]
assert argument == protocol.SIDECAR_ARGUMENT
assert "SOLIN_RUNTIME" not in os.environ
reader, writer = sys.stdin.buffer, sys.stdout.buffer
version = 0 if mode == "incompatible" else protocol.VERSION
protocol.write_message(writer, dict(type="hello", version=version, available=mode != "unavailable"))
command = protocol.read_message(reader)
assert command["type"] == "open" and command["volume"] == 0
media = Path(command["path"])
assert media.parent == Path.cwd()
with wave.open(str(media)) as audio:
    assert audio.getnframes() > 0
epoch = command["epoch"] + (mode == "wrong-epoch")
def state(name, position):
    protocol.write_message(writer, dict(type="state", epoch=epoch, state=name, position=position))

state("playing", 0)
if mode == "no-progress":
    sys.exit(0)
if mode == "error":
    state("error", 10)
if mode == "stalled":
    protocol.read_message(reader)
    sys.exit(0)
state("playing", 120)
assert protocol.read_message(reader) == {"type": "shutdown"}
sys.exit(3 if mode == "bad-exit" else 0)
"""


@pytest.mark.parametrize(
    "mode",
    ["playing", "no-progress", "error", "wrong-epoch", "unavailable", "incompatible", "bad-exit", "stalled"],
)
def test_qualify_sidecar(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    executable = tmp_path / "Solin"
    popen = subprocess.Popen

    def launch(command, **kwargs):
        assert command[0] == str(executable)
        return popen([sys.executable, "-c", _SIDECAR, mode, *command[1:]], **kwargs)

    monkeypatch.setenv("SOLIN_RUNTIME", str(tmp_path))
    monkeypatch.setattr(subprocess, "Popen", launch)
    if mode == "playing":
        package.verify_sidecar(executable)
    else:
        with pytest.raises(RuntimeError):
            package.verify_sidecar(executable, timeout=2 if mode == "stalled" else 10)


@pytest.mark.parametrize("returncode", [0, 1])
def test_browser_qualification_is_isolated_and_propagates_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, returncode: int
) -> None:
    executable = tmp_path / "Solin"
    monkeypatch.setenv("QML_IMPORT_PATH", str(tmp_path))
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    run = subprocess.run

    def launch(command, **kwargs):
        assert command[:2] == [executable, "--verify-browser-runtime"]
        profile = Path(command[2])
        assert profile.parent == kwargs["cwd"]
        assert not profile.exists()
        assert "QML_IMPORT_PATH" not in kwargs["env"]
        assert "PYTHONPATH" not in kwargs["env"]
        assert Path(kwargs["env"]["HOME"]).is_relative_to(kwargs["cwd"])
        return run([sys.executable, "-c", f"raise SystemExit({returncode})"], **kwargs)

    monkeypatch.setattr(subprocess, "run", launch)
    if returncode:
        with pytest.raises(subprocess.CalledProcessError):
            package.verify_browser(executable)
    else:
        package.verify_browser(executable)


def test_build_forwards_platform_options_and_uses_the_checkout(monkeypatch: pytest.MonkeyPatch) -> None:
    options = ["--output-dir=folder with spaces", "--include-qt-plugins=platforms,tls"]
    calls = []

    def capture(command, **kwargs):
        calls.append((command, kwargs))

    monkeypatch.setattr(subprocess, "run", capture)
    monkeypatch.setattr(sys, "argv", ["package_runtime", "build", *options])
    package.main()
    [(command, kwargs)] = calls
    assert all(option in command for option in options)
    assert (kwargs["cwd"] / command[-1]).is_file()
    assert Path(kwargs["env"]["PYTHONPATH"]) == kwargs["cwd"] / "src"


def test_reject_overlapping_distribution_before_staging(tmp_path: Path) -> None:
    prepared = tmp_path / "runtime"
    prepared.mkdir()
    with pytest.raises(RuntimeError, match="separate"):
        package.stage(tmp_path, prepared)
