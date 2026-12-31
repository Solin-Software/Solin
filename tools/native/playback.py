"""Prepare and qualify Solin source modules against staged libobs."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path, PurePosixPath

from . import obs_sources
from .common import ROOT, module_binary_path, module_data_path
from .inputs import OBS_VERSION

MEDIA_PLAYBACK_SOURCE_DIRECTORY = ROOT / "native/media_playback"
MEDIA_PLAYBACK_MODULE = "solin-media-source"
MAC_AUDIO_MODULE = "solin-recording-audio"
WINDOW_CAPTURE_MODULE = "solin-window-capture"
WINDOW_CAPTURE_SOURCE_IDS = {"windows": "window_capture", "macos": "solin_window_capture"}
MEDIA_PLAYBACK_SOURCE_ID = "solin_media_source"
_PLAYBACK = "shared/media-playback/media-playback"
_WINDOW_FILES = {
    "libobs-winrt/winrt-capture.h",
    "plugins/win-capture/window-capture.c",
    "plugins/win-capture/dc-capture.c",
    "plugins/win-capture/dc-capture.h",
    "plugins/win-capture/audio-helpers.c",
    "plugins/win-capture/audio-helpers.h",
    "plugins/win-capture/compat-helpers.h",
    "plugins/win-capture/data/locale/en-US.ini",
}


class MediaPlaybackBuildError(RuntimeError):
    """Pinned sources, toolchain, or installed playback module failed validation."""


def built_modules(platform: str) -> tuple[str, ...]:
    """Solin modules that must travel with the platform's private runtime."""
    modules = [MEDIA_PLAYBACK_MODULE]
    if platform == "macos":
        modules.append(MAC_AUDIO_MODULE)
    if platform in WINDOW_CAPTURE_SOURCE_IDS:
        modules.append(WINDOW_CAPTURE_MODULE)
    return tuple(modules)


def prepare_sources(archive: Path, destination: Path, platform: str) -> tuple[Path, list[dict]]:
    window_files = _WINDOW_FILES if platform == "windows" else set()
    destination.mkdir()
    with tarfile.open(archive, "r:gz") as bundle:
        prefix = f"obs-studio-{OBS_VERSION}/"
        for member in bundle:
            if not member.name.startswith(prefix):
                continue
            name = member.name.removeprefix(prefix)
            selected = (
                (name.startswith("libobs/") and name.endswith(".h"))
                or (name.startswith(f"{_PLAYBACK}/") and name.endswith((".c", ".h")))
                or (name.startswith("deps/w32-pthreads/") and name.endswith(".h"))
                or name in window_files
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
        *window_files,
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


_QUALIFY = """
import sys, tempfile
from pathlib import Path
from pylibobs import enum_encoder_types, enum_output_types, enum_source_types
from pylibobs._ffi import ffi, get_lib
from pylibobs._lib import get_bundled_modules
from pylibobs.context import OBSContext
from pylibobs.source import Source

def load_module(binary, data):
    module = ffi.new("obs_module_t **")
    result = library.obs_open_module(module, Path(binary).as_posix().encode(), Path(data).as_posix().encode())
    if result != 0 or module[0] == ffi.NULL or not library.obs_init_module(module[0]):
        raise RuntimeError(f"OBS module could not be initialized: {binary}")

def qualify_window_module(name, source_id, config):
    matches = [(binary, data) for module, binary, data in get_bundled_modules() if module == name]
    if len(matches) != 1:
        raise RuntimeError(f"Expected a single bundled {name} module")
    before = set(enum_source_types())
    load_module(*matches[0])
    if set(enum_source_types()) - before != {source_id}:
        raise RuntimeError(f"{name} must register only {source_id}")
    # The macOS properties callback can enumerate real windows.
    if source_id == "window_capture":
        from pylibobs.properties import ComboFormat, Properties

        props = Properties.from_source_id(source_id)
        try:
            if props["window"].format != ComboFormat.STRING:
                raise RuntimeError("Expected a string-valued window list")
        finally:
            props.release()
    if any(Path(config).iterdir()):
        raise RuntimeError(f"{name} wrote to the module configuration directory")

source_id, audio_id, window_module, window_id, *paths = sys.argv[1:]
with tempfile.TemporaryDirectory(prefix="solin-playback-qualification-") as config:
    with OBSContext(module_config_path=config) as context:
        context.set_audio(samples_per_sec=48000)
        library = get_lib()
        if window_id:
            qualify_window_module(window_module, window_id, config)
        for binary, data in zip(paths[::2], paths[1::2], strict=True):
            load_module(binary, data)
        library.obs_post_load_modules()
        missing = {"obs_x264", "ffmpeg_aac"} - set(enum_encoder_types())
        if missing or "mp4_output" not in enum_output_types():
            raise RuntimeError(f"Missing recording support: encoders={missing}, outputs={enum_output_types()}")
        if audio_id and audio_id not in enum_source_types():
            raise RuntimeError(f"Audio source was not registered: {audio_id}")
        if source_id not in enum_source_types():
            raise RuntimeError(f"OBS source was not registered: {source_id}")
        source = Source.create(source_id, "solin-module-qualification", {"is_local_file": True, "local_file": ""})
        try:
            if source.id != source_id:
                raise RuntimeError(f"OBS source could not be created: {source_id}")
        finally:
            source.release()
print(f"OBS source qualified: {source_id}")
"""


def verify_modules(runtime: Path, platform: str) -> None:
    """Check platform sources, the in-process MP4 muxer and software fallback."""
    stage = runtime.parents[3]
    source_id = MEDIA_PLAYBACK_SOURCE_ID
    modules = [MEDIA_PLAYBACK_MODULE, "obs-ffmpeg", "obs-outputs", "obs-x264"]
    window_id = WINDOW_CAPTURE_SOURCE_IDS.get(platform, "")
    audio_id = ""
    if platform == "macos":
        modules.append(MAC_AUDIO_MODULE)
        audio_id = "solin_macos_output_capture"
    paths = [
        locate(runtime, platform, name).as_posix()
        for name in modules
        for locate in (module_binary_path, module_data_path)
    ]
    environment = os.environ.copy()
    for name in ("LIBOBS_PATH", "OBS_DATA_PATH", "LD_PRELOAD", "DYLD_INSERT_LIBRARIES"):
        environment.pop(name, None)
    environment["PYTHONPATH"] = str(stage)
    result = subprocess.run(
        [sys.executable, "-B", "-c", _QUALIFY, source_id, audio_id, WINDOW_CAPTURE_MODULE, window_id, *paths],
        env=environment,
        cwd=stage,
        capture_output=True,
        text=True,
        timeout=45,
    )
    if result.returncode != 0 or f"OBS source qualified: {source_id}" not in result.stdout:
        raise MediaPlaybackBuildError(
            f"Module {source_id} qualification failed ({result.returncode}):\n"
            f"{result.stdout[-4000:]}\n{result.stderr[-4000:]}"
        )


def install_data(sources: Path, runtime: Path, platform: str, patches: list[dict]) -> None:
    binary = module_binary_path(runtime, platform, MEDIA_PLAYBACK_MODULE)
    data = module_data_path(runtime, platform, MEDIA_PLAYBACK_MODULE)
    (data / "locale").mkdir(parents=True, exist_ok=True)
    shutil.copy2(sources / "plugins/obs-ffmpeg/data/locale/en-US.ini", data / "locale/en-US.ini")
    shutil.copy2(sources / "COPYING", data / "COPYING")
    if patches != obs_sources.patch_receipts(MEDIA_PLAYBACK_SOURCE_DIRECTORY / "patches"):
        raise MediaPlaybackBuildError("Playback patches changed during compilation")
    if platform == "macos":
        for name in (MAC_AUDIO_MODULE, WINDOW_CAPTURE_MODULE):
            module_data = module_data_path(runtime, platform, name)
            module_data.mkdir(parents=True, exist_ok=True)
            shutil.copy2(sources / "COPYING", module_data / "COPYING")
    verify_modules(runtime, platform)
    receipt = {
        "schema": 1,
        "source_id": MEDIA_PLAYBACK_SOURCE_ID,
        "obs_version": OBS_VERSION,
        "source_sha256": obs_sources.SOURCE_SHA256,
        "plugin": {
            "path": binary.relative_to(runtime).as_posix(),
            "sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
        },
        "patches": patches,
    }
    (runtime / "media-playback-manifest.json").write_text(
        json.dumps(receipt, indent=2) + "\n", encoding="utf-8"
    )
