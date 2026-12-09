"""Build the playback and macOS recording modules against the pinned OBS runtime."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, cast

if __package__:
    from . import obs_sources
    from .build_media_extract import (
        SDK_SPECS,
        _download_sdk,
        installed_runtime,
        prepare_sdk,
        target,
    )
    from .package_libobs_runtime import (
        MACOS_RECORDING_AUDIO_MODULE,
        MACOS_RECORDING_AUDIO_SOURCE_ID,
        MEDIA_PLAYBACK_MODULE,
        MEDIA_PLAYBACK_SOURCE_DIRECTORY,
        MEDIA_PLAYBACK_SOURCE_ID,
        _exclusive_file_lock,
        _module_work_directory,
        _native_library_digest,
        _publish_module,
        _relocate_macos,
        module_binary_path,
        recording_audio_inputs_sha256,
        snapshot_recording_audio_inputs,
    )
else:
    import obs_sources
    from build_media_extract import SDK_SPECS, _download_sdk, installed_runtime, prepare_sdk, target
    from package_libobs_runtime import (
        MACOS_RECORDING_AUDIO_MODULE,
        MACOS_RECORDING_AUDIO_SOURCE_ID,
        MEDIA_PLAYBACK_MODULE,
        MEDIA_PLAYBACK_SOURCE_DIRECTORY,
        MEDIA_PLAYBACK_SOURCE_ID,
        _exclusive_file_lock,
        _module_work_directory,
        _native_library_digest,
        _publish_module,
        _relocate_macos,
        module_binary_path,
        recording_audio_inputs_sha256,
        snapshot_recording_audio_inputs,
    )

if TYPE_CHECKING:
    from pylibobs.source import Source

ROOT = Path(__file__).resolve().parents[1]
SUFFIXES = {"windows": ".dll", "linux": ".so", "macos": ".dylib"}
_PLAYBACK = "shared/media-playback/media-playback"


class MediaPlaybackBuildError(RuntimeError):
    """Pinned sources, toolchain, or installed playback module failed validation."""


def prepare_sources(archive: Path, destination: Path) -> tuple[Path, list[dict]]:
    destination.mkdir()
    with tarfile.open(archive, "r:gz") as bundle:
        prefix = f"obs-studio-{obs_sources.OBS_VERSION}/"
        for member in bundle:
            if not member.name.startswith(prefix):
                continue
            name = member.name.removeprefix(prefix)
            selected = (
                (name.startswith("libobs/") and name.endswith(".h"))
                or (name.startswith(f"{_PLAYBACK}/") and name.endswith((".c", ".h")))
                or (name.startswith("deps/w32-pthreads/") and name.endswith(".h"))
                or name
                in {
                    "plugins/obs-ffmpeg/obs-ffmpeg-source.c",
                    "plugins/obs-ffmpeg/obs-ffmpeg-compat.h",
                    "plugins/obs-ffmpeg/obs-ffmpeg-formats.h",
                    "plugins/obs-ffmpeg/data/locale/en-US.ini",
                    "COPYING",
                }
            )
            if not selected:
                continue
            if not member.isfile() or ".." in PurePosixPath(name).parts:
                raise MediaPlaybackBuildError("OBS archive contains an invalid source member")
            source = bundle.extractfile(member)
            if source is None:
                raise MediaPlaybackBuildError(f"OBS archive is missing source bytes: {name}")
            path = destination / name
            path.parent.mkdir(parents=True, exist_ok=True)
            text = source.read().decode("utf-8")
            path.write_text(text, encoding="utf-8", newline="\n")
    for required in (
        "plugins/obs-ffmpeg/obs-ffmpeg-source.c",
        f"{_PLAYBACK}/media.c",
        f"{_PLAYBACK}/decode.c",
        f"{_PLAYBACK}/media-playback.c",
        f"{_PLAYBACK}/cache.c",
        "libobs/obs.h",
        "COPYING",
    ):
        if not (destination / required).is_file():
            raise MediaPlaybackBuildError(f"OBS archive is missing required source: {required}")
    patches = obs_sources.apply_patches(destination, MEDIA_PLAYBACK_SOURCE_DIRECTORY / "patches")
    return destination, patches


def prepare_playback_sdk(platform: str, architecture: str, cache: Path) -> Path:
    """Reuse SDK headers only after checking them against the verified archive."""
    sdk = cache.resolve() / f"sdk-{platform}-{architecture}"
    if platform != "linux" and sdk.is_dir() and not sdk.is_symlink():
        archive = _download_sdk(SDK_SPECS[platform, architecture], cache)
        prefixes = ("include/libav", "include/libswscale/", "include/simde/")
        checked = 0
        matches = True
        if archive.suffix == ".zip":
            with zipfile.ZipFile(archive) as bundle:
                for member in bundle.infolist():
                    if member.is_dir() or not member.filename.startswith(prefixes):
                        continue
                    path = sdk / member.filename
                    if (
                        not path.is_file()
                        or hashlib.sha256(path.read_bytes()).digest()
                        != hashlib.sha256(bundle.read(member)).digest()
                    ):
                        matches = False
                        break
                    checked += 1
        else:
            with tarfile.open(archive, "r:xz") as bundle:
                for member in bundle:
                    if not member.isfile() or not member.name.startswith(prefixes):
                        continue
                    source = bundle.extractfile(member)
                    path = sdk / member.name
                    if (
                        source is None
                        or not path.is_file()
                        or hashlib.sha256(path.read_bytes()).digest()
                        != hashlib.sha256(source.read()).digest()
                    ):
                        matches = False
                        break
                    checked += 1
        if matches and checked:
            return sdk
    return prepare_sdk(platform, architecture, cache)


def _check_playback(source: Source, source_id: str) -> None:
    if source.id != source_id:
        raise MediaPlaybackBuildError(f"OBS source could not be created: {source_id}")


def _check_recording_audio(source: Source, _source_id: str) -> None:
    from solin.core.media.obs_runtime import ObsRuntime

    if ObsRuntime.recording_audio_capture_status(source) != "device_unavailable":
        raise MediaPlaybackBuildError("macOS recording source did not report the invalid device")
    ObsRuntime.stop_recording_audio_capture(source)


@dataclass(frozen=True)
class _ModuleQualification:
    source_id: str
    settings: dict[str, str | bool]
    check: Callable[[Source, str], None]


_QUALIFICATIONS = {
    MEDIA_PLAYBACK_MODULE: _ModuleQualification(
        MEDIA_PLAYBACK_SOURCE_ID,
        {"is_local_file": True, "local_file": ""}, _check_playback,
    ),
    MACOS_RECORDING_AUDIO_MODULE: _ModuleQualification(
        MACOS_RECORDING_AUDIO_SOURCE_ID,
        {"device_id": ""}, _check_recording_audio,  # Rejected before accessing any device.
    ),
}


def _qualification(module_name: str) -> _ModuleQualification:
    try:
        return _QUALIFICATIONS[module_name]
    except KeyError as error:
        raise MediaPlaybackBuildError(f"No qualification check for OBS module: {module_name}") from error


def _qualify_module(binary: Path, data: Path, module_name: str) -> None:
    qualification = _qualification(module_name)
    from pylibobs import enum_source_types
    from pylibobs._ffi import ffi, get_lib
    from pylibobs.context import OBSContext
    from pylibobs.source import Source

    source_id = qualification.source_id
    with tempfile.TemporaryDirectory(prefix="solin-playback-qualification-") as config:
        with OBSContext(module_config_path=config) as context:
            context.set_audio(samples_per_sec=48000)
            library = cast(Any, get_lib())
            module = ffi.new("obs_module_t **")
            result = library.obs_open_module(
                module, binary.as_posix().encode(), data.as_posix().encode(),
            )
            if result != 0 or not library.obs_init_module(module[0]):
                raise MediaPlaybackBuildError(f"OBS module could not be initialized: {binary}")
            if source_id not in enum_source_types():
                raise MediaPlaybackBuildError(f"OBS source was not registered: {source_id}")
            source = Source.create(source_id, "solin-module-qualification", qualification.settings)
            try:
                qualification.check(source, source_id)
            finally:
                source.release()
    print(f"OBS source qualified: {source_id}")


def verify_module(binary: Path, data: Path, module_name: str) -> None:
    source_id = _qualification(module_name).source_id
    environment = os.environ.copy()
    for name in ("LIBOBS_PATH", "OBS_DATA_PATH", "LD_PRELOAD", "DYLD_INSERT_LIBRARIES"):
        environment.pop(name, None)
    result = subprocess.run(
        [
            sys.executable, "-B", "-c",
            "import sys; from pathlib import Path; "
            "from scripts.build_media_playback import _qualify_module; "
            "_qualify_module(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3])",
            str(binary.resolve()), str(data.resolve()), module_name,
        ],
        env=environment,
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=45,
    )
    if result.returncode != 0 or f"OBS source qualified: {source_id}" not in result.stdout:
        raise MediaPlaybackBuildError(
            f"Module {source_id} qualification failed ({result.returncode}):\n"
            f"{result.stdout[-4000:]}\n{result.stderr[-4000:]}"
        )


def install_module(
    binary: Path, sources: Path, runtime: Path, platform: str, *,
    module_name: str = MEDIA_PLAYBACK_MODULE, local_inputs_sha256: str | None = None,
    applied_patches: list[dict] | None = None,
) -> Path:
    qualification = _qualification(module_name)
    recording_audio = module_name == MACOS_RECORDING_AUDIO_MODULE
    if recording_audio and (platform != "macos" or not local_inputs_sha256):
        raise MediaPlaybackBuildError("macOS recording audio installation requires its build input digest")
    if not recording_audio and not applied_patches:
        raise MediaPlaybackBuildError("Playback module installation requires its applied patch receipts")
    destination = module_binary_path(runtime, platform, module_name)
    with _module_work_directory(runtime) as directory:
        staging = Path(directory)
        candidate = staging / destination.name
        shutil.copy2(binary, candidate)
        candidate_data = staging / "data"
        candidate_data.mkdir()
        if not recording_audio:
            (candidate_data / "locale").mkdir()
            shutil.copy2(
                sources / "plugins/obs-ffmpeg/data/locale/en-US.ini",
                candidate_data / "locale/en-US.ini",
            )
            shutil.copy2(sources / "COPYING", candidate_data / "COPYING")
        if platform == "macos":
            _relocate_macos(runtime, binaries=[candidate])
        verify_module(candidate, candidate_data, module_name)
        candidate_hash = _native_library_digest(candidate).hex()
        receipt = {
            "schema": 1,
            "source_id": qualification.source_id,
            "obs_version": obs_sources.OBS_VERSION,
            "source_sha256": obs_sources.SOURCE_SHA256,
            "plugin": {
                "path": destination.relative_to(runtime).as_posix(),
                "sha256": candidate_hash,
            },
        }
        if recording_audio:
            receipt["local_inputs_sha256"] = local_inputs_sha256
        else:
            receipt["patches"] = applied_patches
        manifest = staging / "manifest"
        manifest.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
        _publish_module(
            runtime, platform, module_name,
            candidate=candidate, candidate_hash=candidate_hash, data=candidate_data, manifest=manifest,
        )
    return destination


def build_media_playback(
    *, build_directory: Path, cache_directory: Path, configuration: str = "Release", jobs: int = 0
) -> Path:
    if jobs < 0:
        raise MediaPlaybackBuildError("--jobs must be greater than or equal to zero")
    platform, architecture = target()
    runtime = installed_runtime(platform, architecture)
    cmake = shutil.which("cmake")
    if cmake is None:
        raise MediaPlaybackBuildError("CMake 3.25 or newer and a native C toolchain are required")
    build_directory = build_directory.resolve()
    cache_directory = cache_directory.resolve()
    build_directory.mkdir(parents=True, exist_ok=True)
    cache_directory.mkdir(parents=True, exist_ok=True)
    # CMake can write different configurations to the same output path. Keep
    # the build products and generated OBS headers private through installation.
    with tempfile.TemporaryDirectory(prefix="run-", dir=build_directory) as directory:
        workspace = Path(directory)
        # Linux stages headers from the host on every build.
        sdk_cache = workspace if platform == "linux" else cache_directory
        with _exclusive_file_lock(cache_directory / ".inputs.lock"):
            archive = obs_sources.download_sources(cache_directory)
            sdk = prepare_playback_sdk(platform, architecture, sdk_cache / "dependencies")
        sources, applied_patches = prepare_sources(archive, workspace / "obs")
        return _build_and_install_modules(
            cmake, workspace, sources, sdk, runtime, applied_patches,
            platform=platform, architecture=architecture, configuration=configuration, jobs=jobs,
        )


def _snapshot_macos_build_tree(workspace: Path) -> tuple[Path, str]:
    native = workspace / "native"
    playback = native / MEDIA_PLAYBACK_SOURCE_DIRECTORY.name
    # Keep CMake's sibling module and relative CTest fixture paths intact.
    shutil.copytree(
        MEDIA_PLAYBACK_SOURCE_DIRECTORY, playback,
        ignore=shutil.ignore_patterns(".build", ".cache", "patches", "CMakeLists.txt"),
    )
    fixtures = Path("tests/fixtures/media_extract")
    shutil.copytree(ROOT / fixtures, workspace / fixtures)
    return playback, snapshot_recording_audio_inputs(native)


def _build_and_install_modules(
    cmake: str, workspace: Path, sources: Path, sdk: Path, runtime: Path, applied_patches: list[dict], *,
    platform: str, architecture: str, configuration: str, jobs: int,
) -> Path:
    build_directory = workspace / "cmake"
    source_directory, local_inputs_sha256 = MEDIA_PLAYBACK_SOURCE_DIRECTORY, None
    if platform == "macos":
        source_directory, local_inputs_sha256 = _snapshot_macos_build_tree(workspace)
    command = [
        cmake,
        "-S",
        str(source_directory),
        "-B",
        str(build_directory),
        f"-DSOLIN_OBS_ROOT={sources}",
        f"-DSOLIN_OBS_RUNTIME={runtime}",
        f"-DSOLIN_FFMPEG_ROOT={sdk}",
    ]
    if platform == "windows":
        command.extend(["-A", "x64"])
    else:
        command.append(f"-DCMAKE_BUILD_TYPE={configuration}")
    if platform == "macos":
        command.extend(
            [f"-DCMAKE_OSX_ARCHITECTURES={architecture}", "-DCMAKE_OSX_DEPLOYMENT_TARGET=13.0"]
        )
    _run(command)
    command = [cmake, "--build", str(build_directory), "--config", configuration, "--parallel"]
    if jobs:
        command.append(str(jobs))
    _run(command)
    ctest = str(Path(cmake).with_name("ctest.exe" if platform == "windows" else "ctest"))
    _run(
        [
            ctest,
            "--test-dir",
            str(build_directory),
            "--build-config",
            configuration,
            "--output-on-failure",
        ]
    )
    try:
        current_patches = obs_sources.patch_receipts(MEDIA_PLAYBACK_SOURCE_DIRECTORY / "patches")
    except obs_sources.ObsSourceError as error:
        raise MediaPlaybackBuildError(f"Could not verify playback patches after compilation: {error}") from error
    if current_patches != applied_patches:
        raise MediaPlaybackBuildError("Playback patches changed during compilation. Rebuild the playback module.")
    modules = [MEDIA_PLAYBACK_MODULE]
    if platform == "macos":
        if recording_audio_inputs_sha256() != local_inputs_sha256:
            raise MediaPlaybackBuildError("macOS recording audio build inputs changed during compilation")
        modules.append(MACOS_RECORDING_AUDIO_MODULE)
    binaries: dict[str, Path] = {}
    for module in modules:
        filename = f"{module}{SUFFIXES[platform]}"
        binary = next(
            (
                p for p in (build_directory / configuration / filename, build_directory / filename)
                if p.is_file()
            ),
            None,
        )
        if binary is None:
            raise MediaPlaybackBuildError(f"CMake did not produce {module}")
        binaries[module] = binary
    if platform == "macos":
        audio_module = install_module(
            binaries[MACOS_RECORDING_AUDIO_MODULE], sources, runtime, platform,
            module_name=MACOS_RECORDING_AUDIO_MODULE, local_inputs_sha256=local_inputs_sha256,
        )
        print(f"Solin macOS recording audio module installed and qualified: {audio_module}")
    return install_module(
        binaries[MEDIA_PLAYBACK_MODULE], sources, runtime, platform, applied_patches=applied_patches,
    )


def _run(command: list[str]) -> None:
    print("+", subprocess.list2cmdline(command), flush=True)
    subprocess.run(command, cwd=ROOT, check=True)


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--build-dir", type=Path, default=ROOT / "build/native/media-playback",
        help="parent directory for the temporary CMake build tree",
    )
    parser.add_argument(
        "--cache-dir", type=Path, default=ROOT / "build/dependencies/media-playback"
    )
    parser.add_argument(
        "--configuration", choices=("Release", "RelWithDebInfo", "Debug"), default="Release"
    )
    parser.add_argument("--jobs", type=int, default=0)
    options = parser.parse_args(arguments)
    try:
        result = build_media_playback(
            build_directory=options.build_dir,
            cache_directory=options.cache_dir,
            configuration=options.configuration,
            jobs=options.jobs,
        )
    except (
        OSError,
        ValueError,
        RuntimeError,
        subprocess.SubprocessError,
        tarfile.TarError,
    ) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"Solin media playback module installed and qualified: {result}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
