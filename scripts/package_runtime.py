"""Compile, stage and qualify a standalone Solin distribution on the target host."""

import argparse
import os
import shutil
import subprocess
import sys
import wave
from importlib.metadata import distribution
from itertools import chain
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from threading import Timer
from typing import BinaryIO, cast

import sideview

from solin.core.media import protocol
from tools.native import extract, inputs, playback, room
from tools.native.common import BUILD, ROOT, _publish_runtime, module_binary_path
from tools.translations import compile_catalogs

from . import package_qml_runtime, verify_room_package

SIDEVIEW_LIBRARY = {
    "win32": "sideview_native.dll",
    "linux": "libsideview_native.so",
    "darwin": "libsideview_native.dylib",
}[sys.platform]
EXTENSION = {"win32": ".dll", "linux": ".so", "darwin": ".dylib"}[sys.platform]
SURFACE = Path("qml/Solin/Surface")
OWNED_TREES = ("runtime", "solin/ui", "solin/resources", "PySide6/qml", "licenses/solin")
EXTRACTOR = "solin-media-extract" + (".exe" if sys.platform == "win32" else "")


def build(options: list[str]) -> None:
    """Use the checkout even when a different wheel is installed in the build environment."""
    subprocess.run(
        [
            sys.executable,
            "-m",
            "nuitka",
            "--standalone",
            "--assume-yes-for-downloads",
            "--enable-plugin=pyside6",
            # The PySide plugin auto-enables the entire QML SDK for Qt Quick.
            # Stage only the selected modules and their libraries after compilation.
            "--noinclude-data-files=PySide6/qml/*",
            "--noinclude-dlls=PySide6/qml/*",
            "--user-plugin=packaging/nuitka/solin_qml.py",
            "--include-package=solin",
            "--include-package=sideview",
            # Nuitka 4.4 renames compiled receivers on connect. QML can extend their
            # meta-objects after construction, losing the dynamically named slots.
            # Keep the Qt adapters in embedded bytecode, including queued thumbnail delivery.
            "--noinclude-custom-mode=sideview.quick:bytecode",
            "--noinclude-custom-mode=solin.core.media.assets.provider:bytecode",
            "--include-package=ephem",
            "--include-package=keyring",
            "--include-package=fontTools.ttLib.tables",
            # Truststore's unused global injection helpers reference the release tooling's HTTP stack.
            "--nofollow-import-to=requests",
            "--nofollow-import-to=urllib3",
            # The sidecar imports the private binding from runtime/, outside the compiler's graph.
            "--nofollow-import-to=pylibobs",
            "--include-package=cffi",
            "--include-module=_cffi_backend",
            *options,
            "main.py",
        ],
        cwd=ROOT,
        env=os.environ
        | {"PYTHONPATH": str(ROOT / "src"), "SOLIN_QML_IMPORTS": str(package_qml_runtime.imports_path())},
        check=True,
    )


def stage_application(stage: Path) -> None:
    notices = stage / "licenses/solin"
    notices.mkdir(parents=True, exist_ok=True)
    for name in ("LICENSE", "NOTICE"):
        shutil.copy2(ROOT / name, notices / name)
    license_text = distribution("truststore").read_text("licenses/LICENSE")
    if not license_text:
        raise RuntimeError("Missing truststore license")
    (notices / "truststore.txt").write_text(license_text, encoding="utf-8")
    source = ROOT / "src/solin"
    ui = stage / "solin/ui"
    shutil.copytree(source / "ui", ui, ignore=shutil.ignore_patterns("__pycache__", "i18n", "*.qmltypes"))
    compile_catalogs(source / "ui/i18n", ui / "i18n")
    shutil.copytree(source / "resources", stage / "solin/resources", ignore=shutil.ignore_patterns("*.md"))
    browser = Path(sideview.__file__).parent
    for relative in (SIDEVIEW_LIBRARY, "quick/SideView.qml"):
        target = stage / "sideview" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(browser / relative, target)


def _native_root(runtime: Path) -> tuple[str, Path]:
    system, arch = inputs.target()
    return system, runtime / "pylibobs/_libs" / system / arch


def _stage_native(source: Path, destination: Path) -> None:
    """Select prepared components only. Native preparation preserves unrelated build outputs."""
    system, root = _native_root(source)
    plugin = ("solinsurface" if system == "windows" else "libsolinsurface") + EXTENSION
    producer = "solin-producer" + EXTENSION
    required = [
        source / EXTRACTOR,
        source / producer,
        source / SURFACE / "qmldir",
        source / SURFACE / plugin,
        source / "pylibobs/__init__.py",
        source / "pylibobs/_ffi.py",
        source / "pylibobs/LICENSE",
        module_binary_path(root, system, playback.MEDIA_PLAYBACK_MODULE),
        source / "room" / room.GALENE,
        source / "room" / room.BRIDGE,
        source / "room" / room.GALENE_LICENSE,
    ]
    if system == "macos":
        required.append(module_binary_path(root, system, playback.MAC_AUDIO_MODULE))
    for path in required:
        if not path.is_file() or not path.stat().st_size:
            raise RuntimeError(f"Missing prepared runtime file: {path}")
    destination.mkdir()
    for name in (EXTRACTOR, producer):
        shutil.copy2(source / name, destination)
    for name in ("pylibobs", "room", SURFACE):
        tree = source / name
        for path in chain([tree], tree.rglob("*")):
            if path.is_junction() or (
                path.is_symlink()
                and (path.readlink().is_absolute() or not path.resolve(strict=True).is_relative_to(tree))
            ):
                raise RuntimeError(f"Non-relocatable runtime link: {path}")
        shutil.copytree(
            tree, destination / name, symlinks=True, ignore=shutil.ignore_patterns("__pycache__", "*.pyc")
        )


def stage(dist: Path, runtime: Path) -> None:
    dist, runtime = dist.resolve(strict=True), runtime.resolve(strict=True)
    if dist.is_relative_to(runtime) or runtime.is_relative_to(dist):
        raise RuntimeError("Prepared runtime and distribution must be separate")
    if dist == ROOT / "src":
        raise RuntimeError("Cannot stage over application sources")
    for name in (*OWNED_TREES, "sideview/quick"):
        path = dist / name
        if path.resolve() != path:
            raise RuntimeError(f"Refusing redirected package destination: {path}")
    with TemporaryDirectory(dir=dist) as temp:
        payload = Path(temp)
        _stage_native(runtime, payload / "runtime")
        stage_application(payload)
        plugins = package_qml_runtime.stage_modules(payload / "PySide6/qml")
        package_qml_runtime.stage_libraries(payload, plugins, dist)
        # Replace owned trees only after staging succeeds.
        for name in OWNED_TREES:
            _publish_runtime(payload / name, dist / name)
        for path in payload.rglob("*"):
            if path.is_file():
                target = dist / path.relative_to(payload)
                target.parent.mkdir(parents=True, exist_ok=True)
                path.replace(target)


def _check_playback(reader: BinaryIO, writer: BinaryIO, media: Path) -> None:
    hello = protocol.read_message(reader)
    if (
        not hello
        or hello["type"] != "hello"
        or hello.get("version") != protocol.VERSION
        or hello.get("available") is not True
    ):
        raise RuntimeError(f"Incompatible or unavailable sidecar: {hello}")

    protocol.write_message(writer, dict(type="open", epoch=1, path=str(media), volume=0, rate=1.0))
    while event := protocol.read_message(reader):
        if event["type"] != "state" or event.get("epoch") != 1:
            raise RuntimeError(f"Unexpected playback event: {event}")
        state, position = event.get("state"), event.get("position")
        if state not in ("opening", "buffering", "playing", "ended") or type(position) is not int:
            raise RuntimeError(f"Invalid playback state: {event}")
        if state in ("playing", "ended") and position > 0:
            protocol.write_message(writer, {"type": "shutdown"})
            return
        if state == "ended":
            break
    raise RuntimeError("Sidecar did not advance the playback timeline")


def _probe_environment(isolated: Path) -> dict[str, str]:
    environment = os.environ.copy()
    for name in (
        "PYTHONPATH",
        "PYTHONHOME",
        "SOLIN_RUNTIME",
        "LIBOBS_PATH",
        "OBS_DATA_PATH",
        "QT_PLUGIN_PATH",
        "QML_IMPORT_PATH",
        "QML2_IMPORT_PATH",
    ):
        environment.pop(name, None)
    for name in ("APPDATA", "LOCALAPPDATA", "HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
        location = isolated / name
        location.mkdir()
        environment[name] = str(location)
    if sys.platform == "darwin":
        environment["CFFIXED_USER_HOME"] = environment["HOME"]
    return environment


def verify_browser(executable: Path) -> None:
    """Exercise QML signal delivery and native host initialization without network access."""
    with TemporaryDirectory(prefix="solin-quick-") as directory:
        isolated = Path(directory).resolve()
        subprocess.run(
            [executable.resolve(), "--verify-browser-runtime", isolated / "profile"],
            env=_probe_environment(isolated),
            cwd=isolated,
            check=True,
            timeout=35,
        )


def verify_sidecar(executable: Path, *, timeout: float = 45.0) -> None:
    """Play a silent fixture with the installed application's own runtime and require clean shutdown."""
    with TemporaryDirectory(prefix="solin-playback-") as directory, TemporaryFile() as diagnostics:
        isolated = Path(directory).resolve()
        environment = _probe_environment(isolated)
        media = isolated / "smoke.wav"
        with wave.open(str(media), "wb") as audio:
            audio.setparams((1, 2, 16000, 0, "NONE", ""))
            audio.writeframes(bytes(32000))

        with subprocess.Popen(
            [str(executable.resolve()), protocol.SIDECAR_ARGUMENT],
            cwd=isolated,
            env=environment,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=diagnostics,
        ) as process:
            # Bound blocking pipe reads as well as native startup and shutdown.
            watchdog = Timer(timeout, process.kill)
            watchdog.start()
            try:
                _check_playback(cast(BinaryIO, process.stdout), cast(BinaryIO, process.stdin), media)
                if process.wait() != 0:
                    raise RuntimeError(f"Sidecar exited with {process.returncode}")
            except (EOFError, OSError, RuntimeError, ValueError) as error:
                process.kill()
                process.wait()
                diagnostics.seek(max(0, diagnostics.tell() - 4000))
                details = diagnostics.read().decode(errors="replace")
                raise RuntimeError(f"Sidecar qualification failed: {error}\n{details}") from error
            finally:
                watchdog.cancel()
                watchdog.join()


def verify(executable: Path) -> None:
    executable = executable.resolve(strict=True)
    dist = executable.parent
    package_qml_runtime.verify_runtime(dist)
    runtime = dist / "runtime"
    system, root = _native_root(runtime)
    extract.verify(runtime / EXTRACTOR, root, system, ROOT / "tests/fixtures/media_extract/video.mp4")
    verify_room_package.verify(dist)
    verify_sidecar(executable)
    # Windows runs this probe inside a Job Object in the packaged integration suite.
    if system != "windows":
        verify_browser(executable)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("build", help="Pass platform options to Nuitka")
    staging = commands.add_parser("stage", help="Add the prepared runtime to the compiled application")
    staging.add_argument("--dist-dir", required=True, type=Path)
    staging.add_argument("--runtime-dir", default=BUILD / "runtime", type=Path)
    commands.add_parser("verify", help="Exercise the packaged workers").add_argument(
        "--executable", required=True, type=Path
    )
    args, options = parser.parse_known_args()
    try:
        if args.command == "build":
            build(options)
        elif options:
            parser.error(f"Unexpected arguments: {options}")
        elif args.command == "stage":
            stage(args.dist_dir, args.runtime_dir)
        else:
            verify(args.executable)
    except (OSError, RuntimeError, EOFError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"error: {error}\n")


if __name__ == "__main__":
    main()
