"""Native build failures must leave installed environments and working runtimes intact."""

import hashlib
import json
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest
from packaging.tags import Tag

from tools.native import __main__ as builder
from tools.native import common, core, extract, inputs, obs_sources, playback


def test_cache_rejects_changed_download_and_tampered_archive(tmp_path: Path) -> None:
    source = tmp_path / "upstream"
    source.write_bytes(b"upstream")
    cache = tmp_path / "cache" / "artifact"
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    with pytest.raises(RuntimeError, match="SHA-256"):
        inputs.download(cache, source.as_uri(), "0" * 64)
    assert not cache.exists()
    assert inputs.download(cache, source.as_uri(), digest).read_bytes() == source.read_bytes()
    cache.write_bytes(b"tampered")
    with pytest.raises(RuntimeError, match="SHA-256"):
        inputs.download(cache, source.as_uri(), digest)


def test_wheel_stages_only_the_binding_package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    system, arch = "windows", "x86_64"
    wheel = tmp_path / "binding.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("pylibobs/__init__.py", b"")
        archive.writestr(f"pylibobs/_libs/{system}/{arch}/lib", b"runtime")
        archive.writestr(f"pylibobs/_libs/{system}/{arch}/obs-ffmpeg-mux.exe", b"unused")
        archive.writestr("other/__init__.py", b"")
    monkeypatch.setattr(inputs, "download", lambda *_: wheel)
    monkeypatch.setattr(inputs, "sys_tags", lambda: [Tag("py3", "none", "win_amd64")])
    stage = tmp_path / "runtime"
    before = list(sys.path)
    root = inputs.stage_wheel(tmp_path, stage, system, arch)
    assert (root / "lib").read_bytes() == b"runtime"
    assert not (root / "obs-ffmpeg-mux.exe").exists()
    assert not (stage / "other").exists()
    assert sys.path == before
    with zipfile.ZipFile(wheel, "a") as archive:
        archive.writestr("pylibobs/../../escaped", b"unexpected")
    with pytest.raises(RuntimeError, match="wheel path"):
        inputs.stage_wheel(tmp_path, stage, system, arch)
    assert not (tmp_path / "escaped").exists()


def test_sdk_reuse_checks_contents_and_rejects_shadow_headers(tmp_path: Path) -> None:
    folder = tmp_path / "sdk"
    with zipfile.ZipFile(tmp_path / "sdk.zip", "w") as bundle:
        bundle.writestr("include/av.h", b"header")
    with zipfile.ZipFile(tmp_path / "sdk.zip") as bundle:
        bundle.extractall(folder)
        assert inputs.matches_sdk(folder, bundle)
        extra = folder / "include/override.h"
        extra.write_bytes(b"override")
        assert not inputs.matches_sdk(folder, bundle)
        extra.unlink()
        (folder / "include/av.h").write_bytes(b"forged")
        assert not inputs.matches_sdk(folder, bundle)


def test_patch_requires_predecessor_before_changing_source(tmp_path: Path) -> None:
    data = {"file": "fix.patch", "purpose": "test", "upstream": "pending", "requires": ["base.patch"]}
    (tmp_path / "series.json").write_text(json.dumps([data]), encoding="utf-8")
    with pytest.raises(obs_sources.ObsSourceError, match="prerequisites"):
        obs_sources.patch_receipts(tmp_path)


@pytest.mark.parametrize("platform", ["windows", "linux", "macos"])
def test_window_sources_exclude_stock_startup_hooks_and_updater(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    archive = tmp_path / "obs.tar.gz"
    excluded = {
        "plugins/win-capture/plugin-main.c",
        "plugins/win-capture/game-capture.c",
        "plugins/win-capture/game-capture-file-init.c",
        "plugins/win-capture/compat-helpers.c",
        "plugins/win-capture/graphics-hook/graphics-hook.c",
    }
    with tarfile.open(archive, "w:gz") as bundle:
        for name in (
            "COPYING",
            "libobs/obs.h",
            "plugins/obs-ffmpeg/obs-ffmpeg-source.c",
            *(f"{playback._PLAYBACK}/{unit}.c" for unit in ("media", "decode", "media-playback", "cache")),
            *playback._WINDOW_FILES,
            *excluded,
        ):
            bundle.addfile(tarfile.TarInfo(f"obs-studio-{inputs.OBS_VERSION}/{name}"))
    monkeypatch.setattr(obs_sources, "apply_patches", lambda *_: [])
    sources, _ = playback.prepare_sources(archive, tmp_path / "sources", platform)
    assert (sources / "plugins/win-capture/window-capture.c").is_file() == (platform == "windows")
    assert not any((sources / name).exists() for name in excluded)


def test_window_source_cannot_redirect_to_stock_entry_point(tmp_path: Path) -> None:
    archive = tmp_path / "obs.tar.gz"
    directory = f"obs-studio-{inputs.OBS_VERSION}/plugins/win-capture"
    with tarfile.open(archive, "w:gz") as bundle:
        bundle.addfile(tarfile.TarInfo(f"{directory}/plugin-main.c"))
        member = tarfile.TarInfo(f"{directory}/window-capture.c")
        member.type = tarfile.SYMTYPE
        member.linkname = "plugin-main.c"
        bundle.addfile(member)
    with pytest.raises(playback.MediaPlaybackBuildError, match="invalid source member"):
        playback.prepare_sources(archive, tmp_path / "sources", "windows")


# Run the qualification subprocess with a private binding that has no window properties API.
_MAC_BINDING = """
import sys
from pathlib import Path
from unittest.mock import MagicMock

for name in ("_ffi", "_lib", "context", "source"):
    sys.modules[f"pylibobs.{name}"] = sys.modules[__name__]

root = Path(__file__).parent / "_libs/macos/arm64"
capture = root / "obs-plugins/solin-window-capture.dylib"
data = root / "data/obs-plugins/solin-window-capture"
registered = {"solin_media_source", "solin_macos_output_capture"}
enum_source_types = registered.copy
enum_encoder_types = lambda: ["obs_x264", "ffmpeg_aac"]
enum_output_types = lambda: ["mp4_output"]
OBSContext = MagicMock()
Source = MagicMock()
Source.create.return_value.id = "solin_media_source"
ffi = MagicMock()
ffi.new.return_value = [None]
ffi.NULL = None
library = MagicMock()
get_lib = lambda: library

def get_bundled_modules():
    if capture.exists():
        yield capture.stem, str(capture), str(data)

def open_module(module, binary, resources):
    module[0] = Path(binary.decode())
    if module[0] == capture:
        assert Path(resources.decode()) == data
    return 0

def init_module(binary):
    if binary == capture:
        sources = binary.read_text().split()
        if not sources:
            return False
        registered.update(sources)
    return True

library.obs_open_module.side_effect = open_module
library.obs_init_module.side_effect = init_module
"""


def test_macos_qualifies_only_the_bundled_window_source_without_enumeration(tmp_path: Path) -> None:
    root = tmp_path / "pylibobs/_libs/macos/arm64"
    plugins = root / "obs-plugins"
    plugins.mkdir(parents=True)
    (tmp_path / "pylibobs/__init__.py").write_text(_MAC_BINDING)
    capture = plugins / "solin-window-capture.dylib"
    with pytest.raises(playback.MediaPlaybackBuildError, match="solin-window-capture"):
        playback.verify_modules(root, "macos")
    capture.touch()
    with pytest.raises(playback.MediaPlaybackBuildError, match="solin-window-capture.dylib"):
        playback.verify_modules(root, "macos")
    for sources in ("window_capture", "solin_window_capture extra"):
        capture.write_text(sources)
        with pytest.raises(playback.MediaPlaybackBuildError, match="solin_window_capture"):
            playback.verify_modules(root, "macos")
    capture.write_text("solin_window_capture")
    (plugins / "solin-media-source.dylib").write_bytes(b"media")
    sources = tmp_path / "obs"
    locale = sources / "plugins/obs-ffmpeg/data/locale"
    locale.mkdir(parents=True)
    (locale / "en-US.ini").touch()
    (sources / "COPYING").write_bytes(b"license")
    patches = obs_sources.patch_receipts(playback.MEDIA_PLAYBACK_SOURCE_DIRECTORY / "patches")
    playback.install_data(sources, root, "macos", patches)
    assert (root / "data/obs-plugins/solin-window-capture/COPYING").read_bytes() == b"license"


def test_missing_core_exports_prevent_publication(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    original = tmp_path / "original.dll"
    monkeypatch.setattr(
        core, "_exports", lambda _, binary: {"startup", "shutdown"} if binary == original else {"startup"}
    )
    with pytest.raises(core.ObsRuntimeBuildError, match="shutdown"):
        core.verify_exports(tmp_path / "link", tmp_path / "candidate.dll", original)


def test_extraction_abi_checks_private_paths_and_versions(tmp_path: Path) -> None:
    root = tmp_path / "runtime"
    root.mkdir()
    abi = {}
    for name, major in extract._MEDIA_EXTRACT_ABI.items():
        library = root / f"{name}-{major}.dll"
        library.write_bytes(b"lib")
        abi[name] = {"library": str(library), "compiled": major << 16, "runtime": major << 16}
    extract._verify_media_extract_abi({"abi": abi}, root, "windows")
    external = tmp_path / Path(abi["avcodec"]["library"]).name
    external.write_bytes(b"lib")
    original = abi["avcodec"]["library"]
    abi["avcodec"]["library"] = str(external)
    with pytest.raises(RuntimeError, match="unbundled"):
        extract._verify_media_extract_abi({"abi": abi}, root, "windows")
    abi["avcodec"]["library"] = original
    abi["avcodec"]["compiled"] += 1
    with pytest.raises(RuntimeError, match="ABI"):
        extract._verify_media_extract_abi({"abi": abi}, root, "windows")


def test_build_lock_rejects_reentry_and_releases_after_error(tmp_path: Path) -> None:
    path = tmp_path / "build.lock"
    with pytest.raises(RuntimeError, match="lock"), common.build_lock(path), common.build_lock(path):
        pytest.fail("second writer acquired the build tree")
    with common.build_lock(path):
        assert path.is_file()


def test_failed_publish_restores_previous_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    destination = tmp_path / "runtime"
    destination.mkdir()
    (destination / "helper").write_bytes(b"previous")
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "helper").write_bytes(b"new")
    replace = common._replace_with_retry

    def fail_candidate(source: Path, target: Path) -> None:
        if source == stage:
            raise PermissionError("busy")
        replace(source, target)

    monkeypatch.setattr(common, "_replace_with_retry", fail_candidate)
    with pytest.raises(PermissionError):
        builder.publish(stage, destination)
    assert (destination / "helper").read_bytes() == b"previous"


@pytest.mark.parametrize("reject", [True, False])
def test_skip_surface_retains_plugin_and_publishes_only_on_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reject: bool
) -> None:
    destination = tmp_path / "runtime"
    plugin = destination / "qml" / "plugin"
    plugin.parent.mkdir(parents=True)
    plugin.write_bytes(b"surface")
    helper = destination / "helper"
    helper.write_bytes(b"old")

    def prepare(stage: Path, *, skip_surface: bool) -> None:
        assert skip_surface
        (stage / "helper").write_bytes(b"new")
        if reject:
            raise RuntimeError("qualification failed")

    monkeypatch.setattr(builder, "prepare", prepare)
    monkeypatch.setattr(builder, "BUILD", tmp_path)
    monkeypatch.setattr(builder, "NATIVE", tmp_path / "native")
    monkeypatch.setattr(sys, "argv", ["tools.native", "prepare", "--skip-surface"])
    assert builder.main() == int(reject)
    assert plugin.read_bytes() == b"surface"
    assert helper.read_bytes() == (b"old" if reject else b"new")
