"""Prepare an isolated, qualified Solin runtime for the current platform."""

import argparse
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

from . import core, extract, inputs, obs_sources, playback, room, virtual_camera
from .common import (
    BUILD,
    CACHE,
    NATIVE,
    ROOT,
    _publish_runtime,
    build_lock,
    compile_project,
    module_binary_path,
)


def prepare(stage: Path, *, skip_surface: bool) -> None:
    system, arch = inputs.target()
    if not skip_surface:
        if not os.environ.get("CMAKE_PREFIX_PATH"):
            raise RuntimeError("Set CMAKE_PREFIX_PATH to the Qt 6.12.1 SDK or use --skip-surface")
        compile_project(
            ROOT / "native/video_surface", NATIVE / "surface", system, arch, [], stage, tests=False
        )

    runtime = inputs.stage_wheel(CACHE / "pylibobs", stage, system, arch)
    sdk = inputs.prepare_sdk(system, arch, CACHE / "media-extract")
    if system == "macos":
        from .macos import normalize_frameworks

        normalize_frameworks(runtime)
    extract.stage_media_extract_dependencies(runtime, system)
    ffmpeg = runtime / "Frameworks" if system == "macos" else runtime
    compile_project(
        ROOT / "native/media_extract",
        NATIVE / "extract",
        system,
        arch,
        [
            f"-DSOLIN_FFMPEG_ROOT={sdk}",
            f"-DSOLIN_FFMPEG_RUNTIME_SUBDIR={ffmpeg.relative_to(stage).as_posix()}",
        ],
        stage,
    )
    helper = stage / ("solin-media-extract.exe" if system == "windows" else "solin-media-extract")
    if system == "macos":
        from .macos import relocate

        relocate(runtime, binaries=[helper])
    extract.verify(helper, runtime, system, ROOT / "tests/fixtures/media_extract/video.mp4")

    archive = obs_sources.download_sources(CACHE / "obs-runtime")
    if system == "windows":
        # CMake binds its cache to the absolute, versioned OBS source directory.
        core.build_obs_runtime(
            build_directory=NATIVE / f"core-{inputs.OBS_VERSION}", archive=archive, sdk=sdk, runtime=runtime
        )
    with tempfile.TemporaryDirectory(dir=NATIVE) as temp:
        sources, patches = playback.prepare_sources(archive, Path(temp) / "obs", system)
        _publish_runtime(sources, NATIVE / "sources")
    sources = NATIVE / "sources"
    compile_project(
        playback.MEDIA_PLAYBACK_SOURCE_DIRECTORY,
        NATIVE / "playback",
        system,
        arch,
        [
            f"-DSOLIN_OBS_ROOT={sources}",
            f"-DSOLIN_OBS_RUNTIME={runtime}",
            f"-DSOLIN_FFMPEG_ROOT={sdk}",
        ],
        runtime,
    )
    if system == "macos":
        from .macos import relocate

        modules = (playback.MEDIA_PLAYBACK_MODULE, playback.MAC_AUDIO_MODULE)
        relocate(runtime, binaries=[module_binary_path(runtime, system, name) for name in modules])
    playback.install_data(sources, runtime, system, patches)


def publish(stage: Path, destination: Path) -> None:
    """Carry forward independently built components when preparing only the sidecar."""
    if destination.is_symlink():
        raise RuntimeError(f"Refusing symbolic link: {destination}")
    if destination.is_dir():
        for item in destination.iterdir():
            target = stage / item.name
            if not target.exists():
                if item.is_symlink():
                    raise RuntimeError(f"Unexpected runtime link: {item}")
                if item.is_dir():
                    shutil.copytree(item, target, symlinks=True)
                else:
                    shutil.copy2(item, target)
    _publish_runtime(stage, destination)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("prepare", help="Build, test and stage native components")
    command.add_argument("--skip-surface", action="store_true", help="Keep any existing Qt surface untouched")
    helpers = commands.add_parser("room", help="Build, test and stage Galene and the room bridge")
    helpers.add_argument("--application-dir", type=Path, help="Stage in a packaged application")
    helpers.add_argument("--galene-dir", type=Path, help="Use a trusted Galene build and licenses directory")
    camera = commands.add_parser(
        "virtual-camera", help="Test camera transport and build DirectShow on Windows"
    )
    camera.add_argument("--application-dir", type=Path, help="Stage both filters in a Windows application")
    camera.add_argument("--skip-benchmark", action="store_true", help="Run functional camera tests only")
    options = parser.parse_args()
    try:
        NATIVE.mkdir(parents=True, exist_ok=True)
        if options.command == "room":
            room.prepare(options.application_dir, options.galene_dir)
            return 0
        if options.command == "virtual-camera":
            virtual_camera.prepare(options.application_dir, benchmark=not options.skip_benchmark)
            return 0
        with (
            build_lock(NATIVE / "prepare.lock"),
            tempfile.TemporaryDirectory(dir=BUILD, prefix=".native-") as directory,
        ):
            stage = Path(directory) / "runtime"
            stage.mkdir()
            prepare(stage, skip_surface=options.skip_surface)
            publish(stage, BUILD / "runtime")
    except (
        OSError,
        ValueError,
        RuntimeError,
        subprocess.SubprocessError,
        tarfile.TarError,
        zipfile.BadZipFile,
    ) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"Qualified runtime ready at {BUILD / 'runtime'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
