from __future__ import annotations

from dataclasses import replace
import io
import hashlib
import json
import os
import plistlib
import shutil
import stat
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from PIL import Image

from scripts import build_media_playback as builder
from scripts import package_libobs_runtime as packaging
from solin.core.scenes.ipc_protocol import SceneIpcEnvelope, encode_envelope, read_envelope


@pytest.fixture(autouse=True)
def _synthetic_extraction_helper(monkeypatch):
    """Inventory fixtures are not executables; real helper qualification is tested below."""
    verify = packaging.verify_media_extract
    audit = packaging._audit_windows_media_extract

    def qualify(helper, **kwargs):
        if helper.read_bytes() != b"fixture":
            return verify(helper, **kwargs)
        return {"protocol": 1, "helper": {"path": helper.name}, "qualified": ["synthetic_inventory"]}

    def inspect(root, helper, architecture):
        if helper.read_bytes() != b"fixture":
            audit(root, helper, architecture)

    monkeypatch.setattr(packaging, "verify_media_extract", qualify)
    monkeypatch.setattr(packaging, "_audit_windows_media_extract", inspect)


def test_smoke_png_checksums_and_decoded_pixels_are_valid():
    data = packaging._smoke_png()
    Image.open(io.BytesIO(data)).verify()
    image = Image.open(io.BytesIO(data))
    image.load()
    assert image.size == (2, 2)
    assert image.mode == "RGB"
    assert [image.getpixel((x, y)) for y in range(2) for x in range(2)] == [(255, 255, 255)] * 4


@pytest.mark.parametrize(
    "changes",
    [
        {"duration_ms": 0},
        {"position_ms": 0},
        {"state": 2},
        {"state": 7},
        {"slot": 1},
        {"source_id": "unrelated"},
        {"source_id": None},
        {"path": "other.wav"},
        {"error_code": "media_open_failed"},
        {"duration_ms": True},
        {"state": True},
        {"slot": False},
    ],
)
def test_decode_confirmation_rejects_placeholders_errors_or_unrelated_media(changes):
    source_id = uuid4().hex
    state = {
        "source_id": source_id,
        "state": 1,
        "position_ms": 250,
        "duration_ms": 2000,
        "path": "smoke.wav",
        "slot": 0,
        "error_code": "",
        "audio_silent": True,
    }
    response = SceneIpcEnvelope(
        message_type="media_playback_state",
        request_id="open_media",
        session_id="smoke",
        process_generation="smoke",
        sequence=0,
        document_revision=0,
        deadline_monotonic_ms=0,
        payload=state,
    )
    request = replace(
        response, message_type="open_media", sequence=1,
        payload={"path": "smoke.wav", "source_id": source_id},
    )
    assert packaging._decoded_media_event(response, request)
    assert not packaging._decoded_media_event(replace(response, payload=state | changes), request)


def _touch(path: Path, value: bytes = b"fixture") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(value)


@pytest.mark.parametrize("missing", ["macos_camera.dylib", "macos_surfaces.dylib"])
@pytest.mark.parametrize("content", [None, b""])
@pytest.mark.parametrize("location", ["source", "application"])
def test_macos_binding_inventory_rejects_missing_or_empty_helpers(tmp_path, missing, content, location):
    package, application = tmp_path / "installed", tmp_path / "application"
    for name in ("macos_camera.dylib", "macos_surfaces.dylib"):
        paths = {"source": package / "native" / name,
                 "application": application / "pylibobs/native" / name}
        for key, path in paths.items():
            if name != missing or key != location:
                _touch(path)
            elif content is not None:
                _touch(path, content)
    with pytest.raises(packaging.LibobsPackagingError, match=missing):
        packaging.validate_binding_helpers(package, application)


def test_macos_binding_inventory_requires_helpers_in_the_installed_wheel(tmp_path):
    with pytest.raises(packaging.LibobsPackagingError, match="installed pylibobs wheel"):
        packaging.validate_binding_helpers(tmp_path / "installed", tmp_path / "application")


def test_macos_binding_inventory_accepts_the_complete_package_relative_layout(tmp_path):
    package, application = tmp_path / "installed", tmp_path / "application"
    for name in ("macos_camera.dylib", "macos_surfaces.dylib"):
        _touch(package / "native" / name)
        _touch(application / "pylibobs/native" / name)
    packaging.validate_binding_helpers(package, application)


def _framework(root: Path, name: str = "libobs") -> Path:
    framework = root / "Frameworks" / f"{name}.framework"
    version = framework / "Versions" / "A"
    _touch(version / name, b"\xcf\xfa\xed\xfe")
    _touch(version / "Resources" / "default.effect", b"shader")
    if name == "libobs":
        for effect in (
            "default_rect", "opaque", "solid", "repeat", "format_conversion",
            "bicubic_scale", "lanczos_scale", "area", "bilinear_lowres_scale",
            "premultiplied_alpha",
        ):
            _touch(version / "Resources" / f"{effect}.effect", b"shader")
    _touch(version / "Resources" / "Info.plist", plistlib.dumps({
        "CFBundleExecutable": name,
        "CFBundleIdentifier": f"com.obsproject.{name}",
        "CFBundlePackageType": "FMWK",
    }))
    # setuptools/wheel expands the official framework's symbolic links.
    shutil.copytree(version, framework / "Versions" / "Current")
    shutil.copy2(version / name, framework / name)
    shutil.copytree(version / "Resources", framework / "Resources")
    return framework


def _symlink(link: Path, target: str, *, directory: bool = False) -> None:
    try:
        link.symlink_to(target, target_is_directory=directory)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("Windows requires Developer Mode or privilege to create symbolic links")
        raise


def _runtime(package: Path, target: str) -> Path:
    root = package / "_libs" / target / "x86_64"
    names = {
        "windows": ("obs.dll", "libobs-d3d11.dll", "obs-ffmpeg-mux.exe"),
        "linux": ("libobs.so.30", "libobs-opengl.so", "obs-ffmpeg-mux"),
        "macos": (
            "Frameworks/libobs.framework/Versions/A/libobs",
            "Frameworks/libobs-opengl.dylib",
            "obs-ffmpeg-mux",
        ),
    }
    for name in names[target]:
        _touch(root / name)
    _touch(root / packaging.media_extract_name(target))
    if target == "macos":
        _framework(root)
        audio = packaging.module_binary_path(root, target, packaging.MACOS_RECORDING_AUDIO_MODULE)
        _touch(audio)
        (root / packaging.MACOS_RECORDING_AUDIO_MANIFEST).write_text(json.dumps({
            "schema": 1, "source_id": packaging.MACOS_RECORDING_AUDIO_SOURCE_ID,
            "obs_version": packaging.obs_sources.OBS_VERSION,
            "source_sha256": packaging.obs_sources.SOURCE_SHA256,
            "local_inputs_sha256": packaging.recording_audio_inputs_sha256(),
            "plugin": {"path": audio.relative_to(root).as_posix(),
                       "sha256": hashlib.sha256(audio.read_bytes()).hexdigest()},
        }))
    for name in ("obs-ffmpeg", "image-source", "obs-transitions", "solin-media-source"):
        _touch(root / ({"windows": f"core/{name}/{name}.dll", "linux": f"obs-modules/core/{name}.so", "macos": f"obs-plugins/{name}.dylib"}[target]))
    if target == "windows":
        _touch(root / "core/win-wasapi/win-wasapi.dll")
        _touch(root / "data/solin-obs-runtime/COPYING")
        (root / "obs-runtime-manifest.json").write_text(json.dumps({
            "schema": 1, "obs_version": packaging.obs_sources.OBS_VERSION,
            "source_sha256": packaging.obs_sources.SOURCE_SHA256,
            "patches": packaging.obs_sources.patch_receipts(packaging._OBS_RUNTIME_PATCHES),
            "library": {"path": "obs.dll", "sha256": hashlib.sha256((root / "obs.dll").read_bytes()).hexdigest()},
        }))
    _touch(root / "data/libobs/default.effect")
    _touch(root / {"windows": "core/obs-ffmpeg/data/locale/en-US.ini", "linux": "data/obs-modules/core/obs-ffmpeg/locale/en-US.ini", "macos": "data/obs-plugins/obs-ffmpeg/locale/en-US.ini"}[target])
    plugin = root / {"windows": "core/solin-media-source/solin-media-source.dll", "linux": "obs-modules/core/solin-media-source.so", "macos": "obs-plugins/solin-media-source.dylib"}[target]
    (root / "media-playback-manifest.json").write_text(json.dumps({
        "schema": 1, "source_id": "solin_media_source",
        "obs_version": packaging.obs_sources.OBS_VERSION,
        "source_sha256": packaging.obs_sources.SOURCE_SHA256,
        "patches": packaging.obs_sources.patch_receipts(packaging._MEDIA_PLAYBACK_PATCHES),
        "plugin": {"path": plugin.relative_to(root).as_posix(),
                   "sha256": hashlib.sha256(plugin.read_bytes()).hexdigest()},
    }))
    return root


def test_macos_runtime_rejects_recording_module_changed_after_qualification(tmp_path):
    root = _runtime(tmp_path, "macos")
    packaging.validate_runtime(root, "macos")
    audio = packaging.module_binary_path(root, "macos", packaging.MACOS_RECORDING_AUDIO_MODULE)
    audio.write_bytes(b"different build")

    with pytest.raises(packaging.LibobsPackagingError, match="macOS recording audio"):
        packaging.validate_runtime(root, "macos")


def test_macos_runtime_rejects_recording_receipt_without_local_inputs(tmp_path):
    root = _runtime(tmp_path, "macos")
    manifest = root / packaging.MACOS_RECORDING_AUDIO_MANIFEST
    receipt = json.loads(manifest.read_text())
    del receipt["local_inputs_sha256"]
    manifest.write_text(json.dumps(receipt))

    with pytest.raises(packaging.LibobsPackagingError, match="macOS recording audio"):
        packaging.validate_runtime(root, "macos")


def test_runtime_accepts_recording_receipt_with_unrelated_checkout_files(tmp_path, monkeypatch):
    native = tmp_path / "native"
    (native / "media_playback").mkdir(parents=True)
    shutil.copy2(packaging.MEDIA_PLAYBACK_SOURCE_DIRECTORY / "CMakeLists.txt", native / "media_playback")
    shutil.copytree(packaging._NATIVE_SOURCE_ROOT / "macos_recording_audio", native / "macos_recording_audio")
    monkeypatch.setattr(packaging, "_NATIVE_SOURCE_ROOT", native)
    root = _runtime(tmp_path, "macos")

    for name in (".DS_Store", "module.m.orig", "local_probe.m", "nested/generated.h"):
        _touch(native / "macos_recording_audio" / name, b"local metadata")

    packaging.validate_runtime(root, "macos")


@pytest.mark.parametrize("change", ["parent_recipe", "module_recipe", "header", "add", "remove", "rename"])
def test_macos_runtime_rejects_stale_recording_build_inputs(tmp_path, monkeypatch, change):
    native = tmp_path / "native"
    parent_recipe = native / "media_playback/CMakeLists.txt"
    module_recipe = native / "macos_recording_audio/CMakeLists.txt"
    header = module_recipe.parent / "backend/detail/capture.h"
    inputs = module_recipe.with_name("build-inputs.txt")
    for path in (parent_recipe, module_recipe, header):
        _touch(path, b"original")
    inputs.write_text("solin-recording-audio backend/detail/capture.h\n")
    monkeypatch.setattr(packaging, "_NATIVE_SOURCE_ROOT", native)
    root = _runtime(tmp_path, "macos")
    packaging.validate_runtime(root, "macos")

    edited = {"parent_recipe": parent_recipe, "module_recipe": module_recipe, "header": header}
    if change in edited:
        edited[change].write_bytes(b"modified")
    elif change == "add":
        (header.parent / "capture.m").write_bytes(b"new source")
        inputs.write_text(
            "solin-recording-audio backend/detail/capture.h\n"
            "solin-recording-audio backend/detail/capture.m\n"
        )
    elif change == "remove":
        header.unlink()
    else:
        header.rename(header.with_name("renamed.h"))
        inputs.write_text("solin-recording-audio backend/detail/renamed.h\n")

    with pytest.raises(packaging.LibobsPackagingError, match="macOS recording audio"):
        packaging.validate_runtime(root, "macos")


def test_recording_input_digest_is_independent_of_checkout_path_and_creation_order(tmp_path):
    files = {
        "media_playback/CMakeLists.txt": b"parent recipe",
        "macos_recording_audio/CMakeLists.txt": b"target recipe",
        "macos_recording_audio/build-inputs.txt": (
            b"solin-recording-audio backend/capture.m\nsolin-recording-audio backend/capture.h\n"
        ),
        "macos_recording_audio/backend/capture.m": b"source",
        "macos_recording_audio/backend/capture.h": b"header",
    }
    first, second = tmp_path / "first", tmp_path / "second"
    for name, contents in files.items():
        _touch(first / name, contents)
    for name, contents in reversed(files.items()):
        _touch(second / name, contents)
    assert packaging.recording_audio_inputs_sha256(first) == packaging.recording_audio_inputs_sha256(second)


@pytest.mark.parametrize("failure", [
    "corrupt_json", "wrong_source", "escaping_path", "changed_binary", "missing_patches", "stale_patch",
])
def test_playback_receipt_rejects_unqualified_modules_before_staging(tmp_path, failure):
    package = tmp_path / "installed"
    root = _runtime(package, "windows")
    manifest = root / "media-playback-manifest.json"
    receipt = json.loads(manifest.read_text())
    if failure == "corrupt_json":
        manifest.write_text("{")
    elif failure == "changed_binary":
        (root / "core/solin-media-source/solin-media-source.dll").write_bytes(b"different build")
    else:
        if failure == "wrong_source":
            receipt["source_id"] = "ffmpeg_source"
        elif failure == "missing_patches":
            receipt.pop("patches")
        elif failure == "stale_patch":
            receipt["patches"][0]["sha256"] = "0" * 64
        else:
            receipt["plugin"]["path"] = "../solin-media-source.dll"
        manifest.write_text(json.dumps(receipt))
    with pytest.raises(packaging.LibobsPackagingError, match="playback"):
        packaging.validate_runtime(root, "windows")


@pytest.mark.parametrize("failure", [
    "corrupt_json", "wrong_version", "wrong_source", "escaping_path", "changed_binary",
    "missing_patches", "stale_patch",
])
def test_core_receipt_rejects_unqualified_windows_runtime(tmp_path, failure):
    root = _runtime(tmp_path / "installed", "windows")
    manifest = root / "obs-runtime-manifest.json"
    receipt = json.loads(manifest.read_text())
    if failure == "corrupt_json":
        manifest.write_text("{")
    elif failure == "changed_binary":
        (root / "obs.dll").write_bytes(b"different build")
    else:
        if failure == "wrong_version":
            receipt["obs_version"] = "0.0.0"
        elif failure == "wrong_source":
            receipt["source_sha256"] = "0" * 64
        elif failure == "missing_patches":
            receipt.pop("patches")
        elif failure == "stale_patch":
            receipt["patches"][-1]["sha256"] = "0" * 64
        else:
            receipt["library"]["path"] = "../obs.dll"
        manifest.write_text(json.dumps(receipt))
    with pytest.raises(packaging.LibobsPackagingError, match="core"):
        packaging.validate_runtime(root, "windows")


@pytest.mark.parametrize("missing", [
    "Resources/Info.plist", "Resources/default.effect", "Resources/default_rect.effect",
])
def test_macos_framework_resources_are_required_before_copying(tmp_path, monkeypatch, missing):
    package, app = tmp_path / "installed", tmp_path / "application"
    source = _runtime(package, "macos")
    (source / "Frameworks/libobs.framework/Versions/A" / missing).unlink()
    if missing.endswith(".effect"):
        (source / "Frameworks/libobs.framework/Versions/Current" / missing).unlink()
        (source / "Frameworks/libobs.framework" / missing).unlink()
    _touch(app / "previous", b"previous")
    _touch(tmp_path / "LICENSE")
    monkeypatch.setattr(packaging.shutil, "copytree", lambda *a, **kw: pytest.fail("copied invalid runtime"))

    with pytest.raises(packaging.LibobsPackagingError, match="missing"):
        packaging.stage_runtime(
            package_dir=package, application_dir=app, target_platform="macos",
            architecture="x86_64", license_files=[tmp_path / "LICENSE"],
        )
    assert (app / "previous").read_bytes() == b"previous"


@pytest.mark.parametrize("metadata", [
    b"invalid plist",
    plistlib.dumps({
        "CFBundleExecutable": "../libobs", "CFBundleIdentifier": "com.obsproject.libobs",
        "CFBundlePackageType": "FMWK",
    }),
    plistlib.dumps({
        "CFBundleExecutable": "libobs", "CFBundleIdentifier": "wrong.identifier",
        "CFBundlePackageType": "FMWK",
    }),
    plistlib.dumps({
        "CFBundleExecutable": "libobs", "CFBundleIdentifier": "com.obsproject.libobs",
        "CFBundlePackageType": "BNDL",
    }),
    plistlib.dumps(["not a metadata dictionary"]),
])
def test_macos_framework_rejects_invalid_metadata(tmp_path, metadata):
    root = _runtime(tmp_path, "macos")
    _touch(root / "Frameworks/libobs.framework/Versions/A/Resources/Info.plist", metadata)
    with pytest.raises(packaging.LibobsPackagingError, match="framework"):
        packaging.validate_runtime(root, "macos")


@pytest.mark.parametrize("alias", ["libobs", "Resources", "Versions/Current"])
def test_macos_framework_rejects_divergent_wheel_aliases_before_copying(
    tmp_path, monkeypatch, alias,
):
    root = _runtime(tmp_path / "installed", "macos")
    duplicate = root / "Frameworks/libobs.framework" / alias
    if duplicate.is_dir():
        duplicate = duplicate / ("libobs" if alias == "Versions/Current" else "default.effect")
    duplicate.write_bytes(b"different version")
    app = tmp_path / "application"
    _touch(app / "previous", b"previous")
    _touch(tmp_path / "LICENSE")
    monkeypatch.setattr(packaging.shutil, "copytree", lambda *a, **kw: pytest.fail("copied divergent alias"))
    with pytest.raises(packaging.LibobsPackagingError, match="Conflicting framework alias"):
        packaging.stage_runtime(
            package_dir=tmp_path / "installed", application_dir=app, target_platform="macos",
            architecture="x86_64", license_files=[tmp_path / "LICENSE"],
        )
    assert duplicate.read_bytes() == b"different version"
    assert (app / "previous").read_bytes() == b"previous"


def test_macos_framework_rejects_multiple_real_versions(tmp_path):
    root = _runtime(tmp_path, "macos")
    framework = root / "Frameworks/libobs.framework"
    shutil.copytree(framework / "Versions/A", framework / "Versions/B")
    with pytest.raises(packaging.LibobsPackagingError, match="one canonical framework version"):
        packaging.validate_runtime(root, "macos")


def test_macos_normalization_rebuilds_only_exported_aliases(tmp_path, monkeypatch):
    root = _runtime(tmp_path, "macos")
    framework = root / "Frameworks/libobs.framework"
    version = framework / "Versions/A"
    for entry in ("Headers/obs.h", "Modules/module.modulemap", "_CodeSignature/CodeResources"):
        _touch(version / entry)
        _touch(framework / "Versions/Current" / entry)
    links = []

    def create_link(path, target, target_is_directory=False):
        assert not path.exists()
        links.append((path.relative_to(framework).as_posix(), target, target_is_directory))

    monkeypatch.setattr(Path, "symlink_to", create_link)
    packaging._normalize_macos_frameworks(root)
    assert set(links) == {
        ("Versions/Current", "A", True),
        ("libobs", "Versions/Current/libobs", False),
        ("Resources", "Versions/Current/Resources", True),
        ("Headers", "Versions/Current/Headers", True),
        ("Modules", "Versions/Current/Modules", True),
    }
    assert (version / "libobs").read_bytes() == b"\xcf\xfa\xed\xfe"
    assert (version / "Resources/default.effect").read_bytes() == b"shader"
    assert (version / "_CodeSignature/CodeResources").is_file()
    assert not (framework / "_CodeSignature").exists()


def test_other_framework_uses_its_plist_executable_and_version(tmp_path, monkeypatch):
    root = _runtime(tmp_path, "macos")
    framework = root / "Frameworks/support.framework"
    version = framework / "Versions/B"
    _touch(version / "support-renderer", b"\xcf\xfa\xed\xfe")
    _touch(version / "Resources/Info.plist", plistlib.dumps({
        "CFBundleExecutable": "support-renderer",
        "CFBundleIdentifier": "org.example.support",
        "CFBundlePackageType": "FMWK",
    }))
    links = []

    def create_link(path, target, target_is_directory=False):
        links.append((path, target))

    monkeypatch.setattr(Path, "symlink_to", create_link)
    packaging._normalize_macos_frameworks(root)
    assert (framework / "Versions/Current", "B") in links
    assert (framework / "support-renderer", "Versions/Current/support-renderer") in links
    assert not any(path == framework / "support" for path, _ in links)


def test_native_inventory_returns_each_resolved_binary_once(tmp_path, monkeypatch):
    root = tmp_path / "runtime"
    canonical = root / "Frameworks/libobs.framework/Versions/A/libobs"
    alias = root / "Frameworks/libobs.framework/libobs"
    _touch(canonical, b"\xcf\xfa\xed\xfe")
    _touch(alias, canonical.read_bytes())
    resolve = Path.resolve
    # Exercise the real inventory on hosts that cannot create file symlinks.
    monkeypatch.setattr(Path, "resolve", lambda p, **kw: resolve(canonical if p == alias else p, **kw))
    assert packaging._native_files(root) == [canonical.resolve()]


@pytest.mark.parametrize("explicit", [False, True])
def test_macos_relocation_uses_canonical_binary_parents(tmp_path, monkeypatch, explicit):
    root = tmp_path / "runtime"
    canonical = root / "Frameworks/libobs.framework/Versions/A/libobs"
    alias = root / "Frameworks/libobs.framework/libobs"
    _touch(canonical, b"\xcf\xfa\xed\xfe")
    _touch(alias, canonical.read_bytes())
    resolve = Path.resolve
    monkeypatch.setattr(Path, "resolve", lambda p, **kw: resolve(canonical if p == alias else p, **kw))
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        output = b"binary:\n" if command[:2] == ["otool", "-L"] else b""
        return subprocess.CompletedProcess(command, 0, output, b"")

    monkeypatch.setattr(packaging.subprocess, "run", run)
    packaging._relocate_macos(root, binaries=[alias, canonical] if explicit else None)
    assert ["install_name_tool", "-add_rpath", "@loader_path/../../..", str(canonical)] in calls
    assert [command[-1] for command in calls if command[0] == "codesign"] == [str(canonical)]
    assert not any(command[-1] == str(alias) for command in calls)


@pytest.mark.parametrize("aliases", ["expanded", "symlinks", "absent"])
@pytest.mark.skipif(
    os.name == "nt",
    reason="macOS framework symlink semantics require a POSIX filesystem",
)
def test_macos_staging_restores_versioned_framework_aliases(tmp_path, monkeypatch, aliases):
    _touch(tmp_path / "link-probe-target")
    _symlink(tmp_path / "link-probe", "link-probe-target")
    package, app = tmp_path / "installed", tmp_path / "application"
    source = _runtime(package, "macos")
    _framework(source, "support")
    for framework in (source / "Frameworks").glob("*.framework"):
        if aliases != "expanded":
            shutil.rmtree(framework / "Versions/Current")
            shutil.rmtree(framework / "Resources")
            (framework / framework.stem).unlink()
        if aliases == "symlinks":
            _symlink(framework / "Versions/Current", "A", directory=True)
            _symlink(framework / "Resources", "Versions/Current/Resources", directory=True)
            _symlink(framework / framework.stem, f"Versions/Current/{framework.stem}")
    _touch(app / "Solin")
    _touch(tmp_path / "LICENSE")
    monkeypatch.setattr(packaging, "_relocate_macos", lambda *a, **kw: None)
    destination = packaging.stage_runtime(
        package_dir=package, application_dir=app, target_platform="macos",
        architecture="x86_64", license_files=[tmp_path / "LICENSE"],
    )
    for name in ("libobs", "support"):
        framework = destination / "Frameworks" / f"{name}.framework"
        assert (framework / "Versions/Current").is_symlink()
        assert (framework / "Resources").is_symlink()
        assert (framework / name).is_symlink()
        assert (framework / name).resolve() == framework / "Versions/A" / name
        assert (framework / "Resources/Info.plist").is_file()
    before = {path: path.readlink() for path in destination.rglob("*") if path.is_symlink()}
    packaging._normalize_macos_frameworks(destination)
    assert {path: path.readlink() for path in destination.rglob("*") if path.is_symlink()} == before
    original = source / "Frameworks/libobs.framework"
    assert (original / "libobs").is_symlink() == (aliases == "symlinks")
    assert (original / "libobs").exists() == (aliases != "absent")


def test_macos_rejects_escaping_links_before_copying(tmp_path, monkeypatch):
    root = _runtime(tmp_path / "installed", "macos")
    escape = root / "escape"
    _touch(escape)
    external = tmp_path / "external"
    _touch(external)
    is_symlink, resolve = Path.is_symlink, Path.resolve
    monkeypatch.setattr(Path, "is_symlink", lambda p: p == escape or is_symlink(p))
    monkeypatch.setattr(Path, "resolve", lambda p, **kw: resolve(external if p == escape else p, **kw))
    app = tmp_path / "application"
    app.mkdir()
    _touch(tmp_path / "LICENSE")
    monkeypatch.setattr(packaging.shutil, "copytree", lambda *a, **kw: pytest.fail("copied escaping link"))
    with pytest.raises(packaging.LibobsPackagingError, match="escapes"):
        packaging.stage_runtime(
            package_dir=tmp_path / "installed", application_dir=app, target_platform="macos",
            architecture="x86_64", license_files=[tmp_path / "LICENSE"],
        )


@pytest.mark.parametrize("invalid", ["broken", "cycle", "absolute"])
def test_macos_rejects_non_relocatable_links(tmp_path, monkeypatch, invalid):
    root = _runtime(tmp_path, "macos")
    link = root / "invalid-link"
    _touch(link)
    is_symlink, resolve, readlink = Path.is_symlink, Path.resolve, Path.readlink
    monkeypatch.setattr(Path, "is_symlink", lambda p: p == link or is_symlink(p))

    def resolve_link(path, **kwargs):
        if path == link:
            if invalid == "broken":
                raise FileNotFoundError("broken link")
            return resolve(root if invalid == "cycle" else root / "obs-ffmpeg-mux")
        return resolve(path, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve_link)
    def read_link(path):
        if path == link:
            return resolve(root / "obs-ffmpeg-mux") if invalid == "absolute" else Path(".")
        return readlink(path)

    monkeypatch.setattr(Path, "readlink", read_link)
    with pytest.raises(packaging.LibobsPackagingError, match="link"):
        packaging.validate_runtime(root, "macos")


@pytest.mark.parametrize("target", ["windows", "linux", "macos"])
def test_staging_copies_only_the_host_architecture_preserves_layout_and_notices(
    tmp_path, target, monkeypatch
):
    if target == "macos" and os.name == "nt":
        pytest.skip("macOS framework symlink semantics require a POSIX filesystem")
    if target == "macos":
        _touch(tmp_path / "link-probe-target")
        _symlink(tmp_path / "link-probe", "link-probe-target")
    package, app = tmp_path / "installed", tmp_path / "application"
    source = _runtime(package, target)
    _touch(package / "_libs" / target / "arm64" / "other-architecture")
    _touch(source / "plugins-extra-data.bin")
    _touch(app / "Solin.exe")
    _touch(tmp_path / "LICENSE", b"redistribution notice")
    # Fixtures are not binaries; native loader qualification is covered separately.
    monkeypatch.setattr(packaging, "_relocate_linux", lambda _root, **_kwargs: None)
    monkeypatch.setattr(packaging, "_relocate_macos", lambda _root, **_kwargs: None)
    destination = packaging.stage_runtime(
        package_dir=package,
        application_dir=app,
        target_platform=target,
        architecture="x86_64",
        license_files=[tmp_path / "LICENSE"],
    )
    assert destination == app / "pylibobs" / "_libs" / target / "x86_64"
    assert (destination / "plugins-extra-data.bin").read_bytes() == b"fixture"
    receipt = json.loads((destination / "media-extract-manifest.json").read_text())
    assert receipt["helper"]["path"] == packaging.media_extract_name(target)
    assert not (destination.parent / "arm64").exists()
    assert (app / "licenses/pylibobs/0-LICENSE").read_bytes() == b"redistribution notice"
    repository = Path(packaging.__file__).resolve().parents[1]
    for name in ("LICENSE", "NOTICE"):
        assert (app / "licenses/solin" / name).read_bytes() == (repository / name).read_bytes()
    if target == "windows":
        assert (app / "obs-ffmpeg-mux.exe").read_bytes() == b"fixture"
    else:
        assert (app / "obs-ffmpeg-mux").read_bytes() == b"fixture"
        if os.name != "nt":
            assert (app / "obs-ffmpeg-mux").stat().st_mode & 0o111


@pytest.mark.parametrize("missing_notice", ["LICENSE", "NOTICE"])
def test_staging_rejects_missing_application_notices_before_replacing_runtime(
    tmp_path, monkeypatch, missing_notice
):
    package, app = tmp_path / "installed", tmp_path / "application"
    _runtime(package, "windows")
    _touch(app / "pylibobs/_libs/windows/x86_64/previous.dll", b"previous")
    binding_notice = tmp_path / "binding-LICENSE"
    _touch(binding_notice, b"binding notice")
    repository = tmp_path / "repository"
    for name in ("LICENSE", "NOTICE"):
        if name != missing_notice:
            _touch(repository / name, b"application notice")
    monkeypatch.setattr(packaging, "__file__", str(repository / "scripts" / "staging.py"))

    with pytest.raises(packaging.LibobsPackagingError, match=missing_notice):
        packaging.stage_runtime(
            package_dir=package,
            application_dir=app,
            target_platform="windows",
            architecture="x86_64",
            license_files=[binding_notice],
        )

    assert (app / "pylibobs/_libs/windows/x86_64/previous.dll").read_bytes() == b"previous"


def test_staging_replaces_old_plugins_and_never_keeps_stale_runtime_files(tmp_path):
    package, app = tmp_path / "installed", tmp_path / "application"
    _runtime(package, "windows")
    _touch(tmp_path / "LICENSE")
    _touch(app / "pylibobs/_libs/windows/x86_64/old-plugin.dll")
    destination = packaging.stage_runtime(
        package_dir=package,
        application_dir=app,
        target_platform="windows",
        architecture="x86_64",
        license_files=[tmp_path / "LICENSE"],
    )
    assert not (destination / "old-plugin.dll").exists()


def _playback_candidate(root):
    binary = root / "candidate.dll"
    sources = root / "sources"
    _touch(binary, b"new qualified module")
    _touch(sources / "plugins/obs-ffmpeg/data/locale/en-US.ini", b"new locale")
    _touch(sources / "COPYING", b"new license")
    return binary, sources


def test_staging_reads_a_prepared_runtime_without_opening_it_for_write(tmp_path, monkeypatch):
    package, app = tmp_path / "installed", tmp_path / "application"
    source = _runtime(package, "windows")
    notice = tmp_path / "LICENSE"
    _touch(notice)
    app.mkdir()
    path_open = Path.open

    def open_readonly(path, mode="r", *args, **kwargs):
        if path.is_relative_to(source.parent) and any(flag in mode for flag in "wax+"):
            raise PermissionError(f"Read-only runtime volume: {path}")
        return path_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_readonly)
    packaged = packaging.stage_runtime(
        package_dir=package, application_dir=app, target_platform="windows",
        architecture="x86_64", license_files=[notice],
    )
    packaging.validate_runtime(packaged, "windows")


@pytest.mark.skipif(sys.platform != "linux", reason="models Linux NFS flock semantics")
def test_module_staging_publication_and_recovery_with_nfs_locking(tmp_path, monkeypatch):
    import errno
    import fcntl

    flock = fcntl.flock

    def nfs_flock(descriptor, operation):
        access = fcntl.fcntl(descriptor, fcntl.F_GETFL) & os.O_ACCMODE
        if operation & fcntl.LOCK_EX and access == os.O_RDONLY:
            raise OSError(errno.EBADF, "NFS requires a writable descriptor for an exclusive lock")
        flock(descriptor, operation)

    monkeypatch.setattr(fcntl, "flock", nfs_flock)
    monkeypatch.setattr(builder, "verify_module", lambda *_: None)
    monkeypatch.setattr(packaging, "_relocate_linux", lambda _root, **_kwargs: None)
    package, app = tmp_path / "installed", tmp_path / "application"
    runtime = _runtime(package, "linux")
    binary, sources = _playback_candidate(tmp_path)
    notice = tmp_path / "LICENSE"
    _touch(notice)
    app.mkdir()
    packaged = packaging.stage_runtime(
        package_dir=package, application_dir=app, target_platform="linux",
        architecture="x86_64", license_files=[notice],
    )
    packaging.validate_runtime(packaged, "linux")

    patches = packaging.obs_sources.patch_receipts(packaging._MEDIA_PLAYBACK_PATCHES)
    installed = builder.install_module(binary, sources, runtime, "linux", applied_patches=patches)
    assert installed.read_bytes() == binary.read_bytes()
    manifest = runtime / packaging.MEDIA_PLAYBACK_MANIFEST
    previous = manifest.read_bytes()
    journal = packaging._module_journal(runtime, packaging.MEDIA_PLAYBACK_MODULE)
    journal.mkdir()
    shutil.copy2(manifest, journal / "manifest")
    manifest.write_bytes(b"incomplete publication")

    packaging.validate_runtime(runtime, "linux")

    assert manifest.read_bytes() == previous
    assert not journal.exists()


@pytest.mark.skipif(os.name != "nt", reason="requires the Windows read-only file attribute")
@pytest.mark.parametrize("failure_step", ["data", "committed"])
def test_failed_module_publication_recovers_windows_read_only_receipt(
    tmp_path, monkeypatch, failure_step
):
    runtime = _runtime(tmp_path / "installed", "windows")
    binary, sources = _playback_candidate(tmp_path)
    module = packaging.MEDIA_PLAYBACK_MODULE
    manifest = runtime / packaging.MEDIA_PLAYBACK_MANIFEST
    previous = manifest.read_bytes()
    patches = packaging.obs_sources.patch_receipts(packaging._MEDIA_PLAYBACK_PATCHES)
    monkeypatch.setattr(builder, "verify_module", lambda *_: None)
    replace = packaging._replace_with_retry
    journal = packaging._module_journal(runtime, module)
    data = packaging.module_data_path(runtime, "windows", module)
    read_only_before = failure_step == "data"
    if read_only_before:
        manifest.chmod(stat.S_IREAD)

    def fail_publication(source, destination):
        if read_only_before and destination == data and source != journal / "data":
            raise OSError("failed to publish module data")
        if not read_only_before and destination.name == "committed":
            manifest.chmod(stat.S_IREAD)
            raise OSError("failed to commit publication")
        return replace(source, destination)

    monkeypatch.setattr(packaging, "_replace_with_retry", fail_publication)
    try:
        with pytest.raises(OSError, match="failed to (publish|commit)"):
            builder.install_module(binary, sources, runtime, "windows", applied_patches=patches)
        assert manifest.read_bytes() == previous
        assert bool(manifest.stat().st_file_attributes & stat.FILE_ATTRIBUTE_READONLY) == read_only_before
        assert not journal.exists()
        packaging.validate_runtime(runtime, "windows")
    finally:
        if manifest.exists():
            manifest.chmod(stat.S_IREAD | stat.S_IWRITE)


@pytest.mark.skipif(os.name == "nt", reason="requires POSIX mode bits")
def test_failed_module_publication_restores_identical_receipt_permissions(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path / "installed", "windows")
    binary, sources = _playback_candidate(tmp_path)
    manifest = runtime / packaging.MEDIA_PLAYBACK_MANIFEST
    patches = packaging.obs_sources.patch_receipts(packaging._MEDIA_PLAYBACK_PATCHES)
    monkeypatch.setattr(builder, "verify_module", lambda *_: None)
    builder.install_module(binary, sources, runtime, "windows", applied_patches=patches)
    manifest.chmod(0o644)
    previous = manifest.read_bytes()
    replace = packaging._replace_with_retry

    def fail_after_publishing_receipt(source, destination):
        if destination.name == "committed":
            assert manifest.read_bytes() == previous
            manifest.chmod(0o600)
            raise OSError("failed to commit publication")
        return replace(source, destination)

    monkeypatch.setattr(packaging, "_replace_with_retry", fail_after_publishing_receipt)
    with pytest.raises(OSError, match="failed to commit publication"):
        builder.install_module(binary, sources, runtime, "windows", applied_patches=patches)
    assert manifest.read_bytes() == previous
    assert stat.S_IMODE(manifest.stat().st_mode) == 0o644


def test_packaging_cli_reports_missing_playback_patch(tmp_path, monkeypatch, capsys):
    package, app = tmp_path / "installed", tmp_path / "application"
    _runtime(package, "windows")
    notice = tmp_path / "pylibobs.dist-info/licenses/LICENSE"
    _touch(notice)
    app.mkdir()
    patches = tmp_path / "patches"
    shutil.copytree(packaging._MEDIA_PLAYBACK_PATCHES, patches)
    missing = packaging.obs_sources.patch_series(patches)[0]["file"]
    (patches / missing).unlink()
    monkeypatch.setattr(packaging, "_MEDIA_PLAYBACK_PATCHES", patches)
    monkeypatch.setitem(packaging._PLATFORMS, sys.platform, "windows")
    monkeypatch.setattr(packaging.platform, "machine", lambda: "x86_64")
    monkeypatch.setitem(sys.modules, "pylibobs", SimpleNamespace(__file__=str(package / "__init__.py")))
    monkeypatch.setattr(
        packaging.importlib.metadata, "distribution",
        lambda _: SimpleNamespace(files=[notice.relative_to(tmp_path)], locate_file=tmp_path.joinpath),
    )

    assert packaging.main(["--application-dir", str(app), "--executable", "solin.exe"]) == 1
    message = capsys.readouterr().err
    assert message.startswith("error:")
    assert missing in message


def test_packaging_snapshots_validated_module_before_concurrent_install(tmp_path, monkeypatch):
    package, app = tmp_path / "installed", tmp_path / "application"
    source = _runtime(package, "windows")
    installed = packaging.module_binary_path(source, "windows", packaging.MEDIA_PLAYBACK_MODULE)
    previous = installed.read_bytes()
    candidate, sources = _playback_candidate(tmp_path)
    applied_patches = packaging.obs_sources.patch_receipts(packaging._MEDIA_PLAYBACK_PATCHES)
    notice = tmp_path / "LICENSE"
    _touch(notice)
    app.mkdir()
    copying, resume_copy, publish_lock_attempt, publish_lock_acquired = (threading.Event() for _ in range(4))
    copytree = shutil.copytree
    lock = packaging._file_lock

    @contextmanager
    def observe_lock(*args, **kwargs):
        publisher = copying.is_set()
        if publisher:
            publish_lock_attempt.set()
        with lock(*args, **kwargs):
            if publisher:
                publish_lock_acquired.set()
            yield

    def pause_copytree(source_path, destination, *args, **kwargs):
        if source_path == source:
            copying.set()
            assert resume_copy.wait(10)
        return copytree(source_path, destination, *args, **kwargs)

    monkeypatch.setattr(shutil, "copytree", pause_copytree)
    monkeypatch.setattr(builder, "verify_module", lambda *_: None)
    monkeypatch.setattr(packaging, "_file_lock", observe_lock)
    with ThreadPoolExecutor(max_workers=2) as pool:
        stage = pool.submit(
            packaging.stage_runtime, package_dir=package, application_dir=app,
            target_platform="windows", architecture="x86_64", license_files=[notice],
        )
        try:
            assert copying.wait(10)
            build = pool.submit(
                builder.install_module, candidate, sources, source, "windows", applied_patches=applied_patches,
            )
            assert publish_lock_attempt.wait(10)
            assert not publish_lock_acquired.wait(0.5)
        finally:
            resume_copy.set()
        assert build.result() == installed
        packaged = stage.result()

    assert (packaged / installed.relative_to(source)).read_bytes() == previous
    assert installed.read_bytes() == candidate.read_bytes()
    assert publish_lock_acquired.is_set()
    assert not list(packaged.glob(".solin-media-*"))
    packaging.validate_runtime(packaged, "windows")


@pytest.mark.parametrize("has_previous", [False, True])
def test_packaging_recovers_module_after_publisher_process_exits(tmp_path, has_previous):
    source = _runtime(tmp_path / "installed", "windows")
    installed = packaging.module_binary_path(source, "windows", packaging.MEDIA_PLAYBACK_MODULE)
    data = packaging.module_data_path(source, "windows", packaging.MEDIA_PLAYBACK_MODULE)
    previous = installed.read_bytes()
    if has_previous:
        _touch(data / "COPYING", b"previous license")
    else:
        installed.unlink()
        (source / packaging.MEDIA_PLAYBACK_MANIFEST).unlink()
    candidate, sources = _playback_candidate(tmp_path)
    child = subprocess.run(
        [sys.executable, "-c", """
import os
import sys
from pathlib import Path
from scripts import build_media_playback as builder
from scripts.package_libobs_runtime import MEDIA_PLAYBACK_MANIFEST, _MEDIA_PLAYBACK_PATCHES

binary, sources, runtime = map(Path, sys.argv[1:])
replace = os.replace

def abort_before_receipt(source, destination):
    if destination == runtime / MEDIA_PLAYBACK_MANIFEST:
        os._exit(19)
    replace(source, destination)

os.replace = abort_before_receipt
builder.verify_module = lambda *_: None
applied_patches = builder.obs_sources.patch_receipts(_MEDIA_PLAYBACK_PATCHES)
builder.install_module(binary, sources, runtime, "windows", applied_patches=applied_patches)
""", str(candidate), str(sources), str(source)],
        capture_output=True, text=True, timeout=30,
    )
    assert child.returncode == 19, child.stderr
    assert installed.read_bytes() == candidate.read_bytes()
    assert (data / "COPYING").read_bytes() == b"new license"

    if has_previous:
        packaging.validate_runtime(source, "windows")
        assert installed.read_bytes() == previous
        assert (data / "COPYING").read_bytes() == b"previous license"
    else:
        with pytest.raises(packaging.LibobsPackagingError, match="missing"):
            packaging.validate_runtime(source, "windows")
        assert not installed.exists()
        assert not data.exists()
        assert not (source / packaging.MEDIA_PLAYBACK_MANIFEST).exists()


def test_failed_extraction_qualification_preserves_the_previous_packaged_runtime(tmp_path, monkeypatch):
    package, app = tmp_path / "installed", tmp_path / "application"
    _runtime(package, "windows")
    _touch(tmp_path / "LICENSE")
    previous = app / "pylibobs/_libs/windows/x86_64/previous.dll"
    _touch(previous, b"qualified previous runtime")

    def fail_qualification(*_args, **_kwargs):
        raise packaging.LibobsPackagingError("native extraction failed")

    monkeypatch.setattr(packaging, "verify_media_extract", fail_qualification)
    with pytest.raises(packaging.LibobsPackagingError, match="native extraction failed"):
        packaging.stage_runtime(
            package_dir=package, application_dir=app, target_platform="windows",
            architecture="x86_64", license_files=[tmp_path / "LICENSE"],
        )
    assert previous.read_bytes() == b"qualified previous runtime"


def test_runtime_publish_restores_previous_payload_on_filesystem_failure(tmp_path, monkeypatch):
    staging, destination = tmp_path / "new", tmp_path / "runtime"
    _touch(staging / "new.dll")
    _touch(destination / "previous.dll", b"previous")
    replace = os.replace

    def fail_publish(source, target):
        if source == staging:
            raise OSError("publish failed")
        replace(source, target)

    monkeypatch.setattr(packaging.os, "replace", fail_publish)
    with pytest.raises(OSError, match="publish failed"):
        packaging._publish_runtime(staging, destination)
    assert (destination / "previous.dll").read_bytes() == b"previous"
    assert (staging / "new.dll").is_file()
    assert not list(tmp_path.glob("*.backup"))


def test_failed_runtime_rollback_keeps_recoverable_backup(tmp_path, monkeypatch):
    staging, destination = tmp_path / "new", tmp_path / "runtime"
    _touch(staging / "new.dll")
    _touch(destination / "previous.dll", b"previous")
    replace = os.replace

    def fail_publish_and_rollback(source, target):
        if target == destination:
            raise OSError("destination unavailable")
        replace(source, target)

    monkeypatch.setattr(packaging.os, "replace", fail_publish_and_rollback)
    with pytest.raises(packaging.LibobsPackagingError, match="previous runtime remains"):
        packaging._publish_runtime(staging, destination)
    (backup,) = tmp_path.glob("*.backup")
    assert (backup / "previous.dll").read_bytes() == b"previous"


@pytest.mark.skipif(os.name != "nt", reason="Windows sharing violations")
def test_runtime_publish_retries_transient_windows_sharing_violation(tmp_path, monkeypatch):
    staging, destination = tmp_path / "new", tmp_path / "runtime"
    _touch(staging / "new.dll")
    replace = os.replace
    attempts = []
    waits = []

    def busy_once(source, target):
        attempts.append((source, target))
        if len(attempts) == 1:
            error = PermissionError("transient sharing violation")
            error.winerror = 32
            raise error
        replace(source, target)

    monkeypatch.setattr(packaging.os, "replace", busy_once)
    monkeypatch.setattr(packaging.time, "sleep", waits.append)
    packaging._publish_runtime(staging, destination)
    assert len(attempts) == 2
    assert waits == [0.05]
    assert (destination / "new.dll").is_file()


@pytest.mark.parametrize(
    "missing",
    [
        "obs.dll",
        "solin-media-extract.exe",
        "obs-ffmpeg-mux.exe",
        "core/obs-ffmpeg/obs-ffmpeg.dll",
        "core/solin-media-source/solin-media-source.dll",
        "media-playback-manifest.json",
        "obs-runtime-manifest.json",
        "data/solin-obs-runtime/COPYING",
        "core/win-wasapi/win-wasapi.dll",
        "data/libobs/default.effect",
        "core/obs-ffmpeg/data/locale/en-US.ini",
    ],
)
def test_incomplete_runtime_fails_before_touching_an_existing_package(tmp_path, missing):
    package, app = tmp_path / "installed", tmp_path / "application"
    source = _runtime(package, "windows")
    (source / missing).unlink()
    _touch(tmp_path / "LICENSE")
    sentinel = app / "pylibobs/_libs/windows/x86_64/previous.dll"
    _touch(sentinel)
    with pytest.raises(packaging.LibobsPackagingError, match="missing"):
        packaging.stage_runtime(
            package_dir=package,
            application_dir=app,
            target_platform="windows",
            architecture="x86_64",
            license_files=[tmp_path / "LICENSE"],
        )
    assert sentinel.read_bytes() == b"fixture"


def test_staging_requires_redistribution_notice(tmp_path):
    package, app = tmp_path / "installed", tmp_path / "application"
    _runtime(package, "windows")
    app.mkdir()
    with pytest.raises(packaging.LibobsPackagingError, match="license notice"):
        packaging.stage_runtime(
            package_dir=package,
            application_dir=app,
            target_platform="windows",
            architecture="x86_64",
            license_files=[],
        )


def test_macos_host_mux_copy_resolves_private_dependencies_and_rpath_then_signs(
    tmp_path, monkeypatch
):
    application = tmp_path / "Solin.app/Contents/MacOS"
    root = application / "pylibobs/_libs/macos/x86_64"
    helper = application / "obs-ffmpeg-mux"
    magic = b"\xcf\xfa\xed\xfe"
    _touch(helper, magic)
    _touch(root / "Frameworks/libavcodec.dylib", magic)
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if command[:2] == ["otool", "-L"]:
            output = b"helper:\n\t@loader_path/Frameworks/libavcodec.dylib (compatibility version 61.0.0)\n"
        elif command[:2] == ["otool", "-l"]:
            output = b"cmd LC_RPATH\npath @loader_path/Frameworks (offset 12)\n"
        else:
            output = b""
        return subprocess.CompletedProcess(command, 0, output, b"")

    monkeypatch.setattr(packaging.subprocess, "run", run)
    packaging._relocate_macos(root, binaries=[helper])
    assert [
        "install_name_tool",
        "-change",
        "@loader_path/Frameworks/libavcodec.dylib",
        "@rpath/libavcodec.dylib",
        str(helper),
    ] in calls
    assert ["install_name_tool", "-delete_rpath", "@loader_path/Frameworks", str(helper)] in calls
    assert [
        "install_name_tool",
        "-add_rpath",
        "@loader_path/pylibobs/_libs/macos/x86_64/Frameworks",
        str(helper),
    ] in calls
    assert calls[-1] == ["codesign", "--force", "--sign", "-", str(helper)]


def test_macos_relocation_preserves_valid_rpath_dependencies(tmp_path, monkeypatch):
    root = tmp_path / "runtime"
    binary = root / "Frameworks/libswscale.dylib"
    dependency = root / "Frameworks/libavutil.dylib"
    magic = b"\xcf\xfa\xed\xfe"
    _touch(binary, magic)
    _touch(dependency, magic)
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if command[:2] == ["otool", "-L"]:
            output = f"{command[-1]}:\n"
            if command[-1] == str(binary):
                output += "\t@rpath/libavutil.dylib (compatibility version 59.0.0)\n"
            return subprocess.CompletedProcess(command, 0, output.encode(), b"")
        if command[:2] == ["otool", "-l"]:
            return subprocess.CompletedProcess(
                command, 0, b"cmd LC_RPATH\npath @loader_path (offset 12)\n", b""
            )
        return subprocess.CompletedProcess(command, 0, b"", b"")

    monkeypatch.setattr(packaging.subprocess, "run", run)
    packaging._relocate_macos(root)

    assert not any(command[:2] == ["install_name_tool", "-change"] for command in calls)


def test_linux_host_mux_copy_uses_the_private_runtime_and_checks_its_dependencies(
    tmp_path, monkeypatch
):
    application = tmp_path / "main.dist"
    root = application / "pylibobs/_libs/linux/x86_64"
    helper = application / "obs-ffmpeg-mux"
    _touch(helper, b"\x7fELF")
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, b"libavcodec => private/runtime\n", b"")

    monkeypatch.setattr(packaging.subprocess, "run", run)
    packaging._relocate_linux(root, binaries=[helper])
    assert calls == [
        ["patchelf", "--set-rpath", "$ORIGIN/pylibobs/_libs/linux/x86_64", str(helper)],
        ["readelf", "--dynamic", "--wide", str(helper)],
        ["ldd", str(helper)],
    ]


def test_linux_staging_supplies_the_helper_omitted_from_the_published_wheel(
    tmp_path, monkeypatch,
):
    package, app = tmp_path / "installed", tmp_path / "application"
    source = _runtime(package, "linux")
    (source / "obs-ffmpeg-mux").unlink()
    helper = tmp_path / "official-obs/obs-ffmpeg-mux"
    _touch(helper, b"official pinned helper")
    _touch(app / "Solin.bin")
    _touch(tmp_path / "LICENSE")
    monkeypatch.setattr(packaging, "_relocate_linux", lambda _root, **_kwargs: None)
    destination = packaging.stage_runtime(
        package_dir=package, application_dir=app, target_platform="linux",
        architecture="x86_64", license_files=[tmp_path / "LICENSE"],
        linux_mux_helper=helper,
    )
    assert (destination / "obs-ffmpeg-mux").read_bytes() == helper.read_bytes()
    assert (app / "obs-ffmpeg-mux").read_bytes() == helper.read_bytes()
    assert not (source / "obs-ffmpeg-mux").exists()


def test_external_linux_helper_cannot_override_another_platform(tmp_path):
    root = _runtime(tmp_path, "windows")
    with pytest.raises(packaging.LibobsPackagingError, match="only supported for Linux"):
        packaging.validate_runtime(root, "windows", linux_mux_helper=tmp_path / "helper")


def test_linux_dependency_closure_is_bundled_with_notices_but_keeps_host_graphics(
    tmp_path, monkeypatch,
):
    root, system = tmp_path / "runtime", tmp_path / "system"
    core, codec, codec_dependency = root / "libobs.so.0", system / "libavcodec.so.60", system / "libx264.so.164"
    for library in (core, codec, codec_dependency, system / "libc.so.6", system / "libGL.so.1"):
        _touch(library, b"\x7fELF" + library.name.encode())
    notices, commands = [], []

    def dependencies(binary, *, private_root=None):
        if binary == core:
            return {
                "libavcodec.so.60": root / codec.name if private_root is None else codec,
                "libc.so.6": system / "libc.so.6",
                "libGL.so.1": system / "libGL.so.1",
            }
        if binary == codec:
            return {"libx264.so.164": codec_dependency}
        if binary == root / codec.name:
            return {"libx264.so.164": root / codec_dependency.name}
        return {}

    monkeypatch.setattr(packaging, "_linux_linked_libraries", dependencies)
    monkeypatch.setattr(packaging, "_copy_linux_dependency_notice", lambda library, _root: notices.append(library))
    monkeypatch.setattr(packaging.subprocess, "run", lambda command, **_kwargs: commands.append(command))
    packaging._relocate_linux(root)
    assert (root / codec.name).read_bytes() == codec.read_bytes()
    assert (root / codec_dependency.name).read_bytes() == codec_dependency.read_bytes()
    assert not (root / "libc.so.6").exists() and not (root / "libGL.so.1").exists()
    assert notices == [codec, codec_dependency]
    assert {command[-1] for command in commands} == {str(core), str(root / codec.name), str(root / codec_dependency.name)}


def test_linux_dependency_closure_reuses_identical_duplicate_soname(tmp_path, monkeypatch):
    root, system = tmp_path / "runtime", tmp_path / "system"
    core_a = root / "libobs.so.0"
    core_b = root / "obs-plugins/image-source.so"
    zlib_a = system / "a/libz.so.1"
    zlib_b = system / "b/libz.so.1"
    for binary in (core_a, core_b):
        _touch(binary, b"\x7fELF" + binary.name.encode())
    for library in (zlib_a, zlib_b):
        _touch(library, b"\x7fELF-identical-zlib")
    notices = []
    private = root / "libz.so.1"

    def dependencies(binary, *, private_root=None):
        if binary == core_a:
            return {"libz.so.1": private if private_root is None else zlib_a}
        if binary == core_b:
            return {"libz.so.1": private if private_root is None else zlib_b}
        return {}

    monkeypatch.setattr(packaging, "_linux_linked_libraries", dependencies)
    monkeypatch.setattr(
        packaging, "_copy_linux_dependency_notice", lambda library, _root: notices.append(library)
    )
    monkeypatch.setattr(packaging.subprocess, "run", lambda *_args, **_kwargs: None)

    packaging._relocate_linux(root)

    assert (root / "libz.so.1").read_bytes() == zlib_a.read_bytes()
    assert set(notices) == {zlib_a, zlib_b}


def test_linux_dependency_closure_rejects_divergent_soname_providers(
    tmp_path, monkeypatch,
):
    root, system = tmp_path / "runtime", tmp_path / "system"
    core_a = root / "libobs.so.0"
    core_b = root / "obs-plugins/image-source.so"
    zlib_a = system / "a/libz.so.1"
    zlib_b = system / "b/libz.so.1"
    for binary in (core_a, core_b):
        _touch(binary, b"\x7fELF" + binary.name.encode())
    _touch(zlib_a, b"\x7fELF-zlib-a")
    _touch(zlib_b, b"\x7fELF-zlib-b")

    private = root / "libz.so.1"
    def dependencies(binary, *, private_root=None):
        if binary == core_a:
            return {"libz.so.1": private if private_root is None else zlib_a}
        if binary == core_b:
            return {"libz.so.1": private if private_root is None else zlib_b}
        return {}

    monkeypatch.setattr(packaging, "_linux_linked_libraries", dependencies)
    monkeypatch.setattr(packaging, "_copy_linux_dependency_notice", lambda *_args: None)
    monkeypatch.setattr(packaging.subprocess, "run", lambda *_args, **_kwargs: None)

    with pytest.raises(packaging.LibobsPackagingError, match="Conflicting private libobs dependency"):
        packaging._relocate_linux(root)


def test_linux_dependency_probe_uses_private_paths_before_discovering_plugins(tmp_path, monkeypatch):
    root = tmp_path / "runtime"
    core = root / "libobs.so.30"
    graphics = root / "libobs-opengl.so"
    for binary in (core, graphics):
        _touch(binary, b"\x7fELF" + binary.name.encode())
    relocated = set()

    def relocate(command, **kwargs):
        relocated.add(Path(command[-1]))

    private_probes = []

    def dependencies(binary, *, private_root=None):
        if private_root is not None:
            private_probes.append((binary, private_root))
            return {core.name: core} if binary == graphics else {}
        if binary not in relocated:
            raise packaging.LibobsPackagingError("libobs.so.30 => not found")
        return {core.name: core} if binary == graphics else {}

    monkeypatch.setattr(packaging.subprocess, "run", relocate)
    monkeypatch.setattr(packaging, "_linux_linked_libraries", dependencies)
    packaging._relocate_linux(root)
    assert {binary for binary, _private_root in private_probes} == {core, graphics}
    assert {private_root for _binary, private_root in private_probes} == {root.resolve()}


def test_linux_duplicate_identity_is_checked_before_rpath_mutation(tmp_path, monkeypatch):
    root = tmp_path / "runtime"
    first = root / "libobs.so.30"
    second = root / "obs-plugins/image-source.so"
    library = tmp_path / "system/libbrotlicommon.so.1"
    for binary in (first, second, library):
        _touch(binary, b"\x7fELF" + binary.name.encode())
    relocated = set()

    def relocate(command, **kwargs):
        binary = Path(command[-1])
        relocated.add(binary)
        binary.write_bytes(binary.read_bytes() + b"-relocated")

    def dependencies(binary, *, private_root=None):
        if binary == first:
            return {library.name: root / library.name if private_root is None else library}
        if binary == second:
            return {library.name: root / library.name if private_root is None else library}
        return {}

    monkeypatch.setattr(packaging.subprocess, "run", relocate)
    monkeypatch.setattr(packaging, "_linux_linked_libraries", dependencies)
    monkeypatch.setattr(packaging, "_copy_linux_dependency_notice", lambda *_args: None)
    packaging._relocate_linux(root)


@pytest.mark.parametrize(
    ("stdout", "stderr"),
    [(b"libavcodec.so.60 => not found\n", b""), (b"", b"version GLIBC_2.38 not found\n")],
)
def test_linux_dependency_probe_rejects_missing_libraries_and_incompatible_abi(
    monkeypatch, stdout, stderr,
):
    def probe(command, **_kwargs):
        if command[0] == "readelf":
            return subprocess.CompletedProcess(
                command,
                0,
                b" 0x1 (NEEDED) Shared library: [libavcodec.so.60]\n",
                b"",
            )
        return subprocess.CompletedProcess(command, 0, stdout, stderr)

    monkeypatch.setattr(
        packaging.subprocess, "run",
        probe,
    )
    with pytest.raises(packaging.LibobsPackagingError, match="Unresolved libobs dependencies"):
        packaging._linux_linked_libraries(Path("libobs.so.0"))


@pytest.mark.parametrize("external", [False, True])
def test_linux_dependency_probe_uses_only_staged_runtime_search_paths(tmp_path, monkeypatch, external):
    root = tmp_path / "runtime"
    binary = tmp_path / "system/libpulsecommon.so" if external else root / "obs-plugins/image-source.so"
    captured_environment = {}
    monkeypatch.setenv("LD_LIBRARY_PATH", "/host/injected")
    monkeypatch.setenv("LD_PRELOAD", "/host/preload.so")

    def probe(command, **kwargs):
        if command[0] == "readelf":
            return subprocess.CompletedProcess(
                command,
                0,
                b" 0x1 (NEEDED) Shared library: [libobs.so.30]\n",
                b"",
            )
        captured_environment.update(kwargs["env"])
        return subprocess.CompletedProcess(
            command, 0, b"libobs.so.30 => /runtime/libobs.so.30 (0x0)\n", b"",
        )

    monkeypatch.setattr(packaging.subprocess, "run", probe)
    libraries = packaging._linux_linked_libraries(binary, private_root=root)

    assert libraries == {"libobs.so.30": Path("/runtime/libobs.so.30").resolve()}
    expected_paths = [str(root.resolve())]
    if not external:
        expected_paths.insert(0, str(binary.resolve().parent))
    assert captured_environment["LD_LIBRARY_PATH"].split(os.pathsep) == expected_paths
    assert "LD_PRELOAD" not in captured_environment
    assert "/host/injected" not in captured_environment["LD_LIBRARY_PATH"]


def test_linux_external_graft_reuses_previously_relocated_private_provider(tmp_path, monkeypatch):
    root, system = tmp_path / "runtime", tmp_path / "system"
    core = root / "libobs.so.30"
    private_x11 = root / "libX11.so.6"
    original_x11 = system / private_x11.name
    external = system / "pulseaudio/libpulsecommon-16.1.so"
    for binary in (core, original_x11, external):
        _touch(binary, b"\x7fELF" + binary.name.encode())
    # The helper bootstrap already changed X11's RPATH; it remains the runtime's
    # canonical provider even though its ELF bytes differ from the distro file.
    _touch(private_x11, original_x11.read_bytes() + b"-private-rpath")
    private_bytes = private_x11.read_bytes()
    probes, notices = [], []

    def dependencies(binary, *, private_root=None):
        probes.append((binary, private_root))
        if binary == core:
            return {external.name: external if private_root is not None else root / external.name}
        if binary == external:
            return {private_x11.name: private_x11 if private_root == root.resolve() else original_x11}
        if binary == root / external.name:
            return {private_x11.name: private_x11}
        return {}

    monkeypatch.setattr(packaging, "_linux_linked_libraries", dependencies)
    monkeypatch.setattr(packaging, "_set_linux_rpath", lambda *_args: None)
    monkeypatch.setattr(
        packaging, "_copy_linux_dependency_notice", lambda library, _root: notices.append(library)
    )

    packaging._relocate_linux(root)

    assert private_x11.read_bytes() == private_bytes
    assert (root / external.name).read_bytes() == external.read_bytes()
    assert (external, root.resolve()) in probes
    assert (external, None) not in probes
    assert notices == [external]
    assert all((binary, None) in probes for binary in (core, private_x11, root / external.name))


def test_linux_dependency_probe_ignores_transitive_host_graph(tmp_path, monkeypatch):
    binary = tmp_path / "libSDL2-2.0.so.0"

    def probe(command, **_kwargs):
        if command[0] == "readelf":
            return subprocess.CompletedProcess(
                command,
                0,
                (
                    b" 0x1 (NEEDED) Shared library: [libgbm.so.1]\n"
                    b" 0x1 (NEEDED) Shared library: [libc.so.6]\n"
                ),
                b"",
            )
        return subprocess.CompletedProcess(
            command,
            0,
            (
                b"libgbm.so.1 => /usr/lib/x86_64-linux-gnu/libgbm.so.1 (0x0)\n"
                b"libexpat.so.1 => /usr/lib/x86_64-linux-gnu/libexpat.so.1 (0x0)\n"
                b"libc.so.6 => /usr/lib/x86_64-linux-gnu/libc.so.6 (0x0)\n"
            ),
            b"",
        )

    monkeypatch.setattr(packaging.subprocess, "run", probe)

    libraries = packaging._linux_linked_libraries(binary)

    assert libraries == {
        "libgbm.so.1": Path("/usr/lib/x86_64-linux-gnu/libgbm.so.1").resolve(),
        "libc.so.6": Path("/usr/lib/x86_64-linux-gnu/libc.so.6").resolve(),
    }


def test_linux_dependency_notices_follow_the_owning_distribution_package(tmp_path, monkeypatch):
    documents = tmp_path / "doc"
    _touch(documents / "libavcodec60/copyright", b"FFmpeg redistribution notice")
    monkeypatch.setattr(packaging, "_LINUX_DOCUMENTATION_ROOT", documents)
    monkeypatch.setattr(
        packaging.subprocess, "run",
        lambda command, **_kwargs: subprocess.CompletedProcess(
            command, 0, b"libavcodec60:amd64: /usr/lib/libavcodec.so.60\n", b"",
        ),
    )
    root = tmp_path / "runtime"
    packaging._copy_linux_dependency_notice(Path("/usr/lib/libavcodec.so.60"), root)
    assert (root / "licenses/system/libavcodec60/copyright").read_bytes() == b"FFmpeg redistribution notice"


def test_linux_host_mux_cannot_silently_use_unbundled_ffmpeg(tmp_path, monkeypatch):
    helper = tmp_path / "obs-ffmpeg-mux"
    monkeypatch.setattr(packaging, "_linux_linked_libraries", lambda _binary: {"libavcodec.so.60": tmp_path / "system/libavcodec.so.60"})
    monkeypatch.setattr(packaging.subprocess, "run", lambda _command, **_kwargs: None)
    with pytest.raises(packaging.LibobsPackagingError, match="was not bundled"):
        packaging._relocate_linux(tmp_path / "runtime", binaries=[helper])


def test_linux_dependency_notices_accept_pre_usr_merge_package_records(tmp_path, monkeypatch):
    documents = tmp_path / "doc"
    _touch(documents / "libgcc-s1/copyright", b"GCC runtime notice")
    monkeypatch.setattr(packaging, "_LINUX_DOCUMENTATION_ROOT", documents)
    searched = []

    def query(command, **_kwargs):
        searched.append(command[-1])
        found = command[-1] == "/lib/x86_64-linux-gnu/libgcc_s.so.1"
        return subprocess.CompletedProcess(
            command, 0 if found else 1,
            b"libgcc-s1:amd64: /lib/x86_64-linux-gnu/libgcc_s.so.1\n" if found else b"", b"",
        )

    monkeypatch.setattr(packaging.subprocess, "run", query)
    root = tmp_path / "runtime"
    packaging._copy_linux_dependency_notice(Path("/usr/lib/x86_64-linux-gnu/libgcc_s.so.1"), root)
    assert searched == ["/usr/lib/x86_64-linux-gnu/libgcc_s.so.1", "/lib/x86_64-linux-gnu/libgcc_s.so.1"]
    assert (root / "licenses/system/libgcc-s1/copyright").read_bytes() == b"GCC runtime notice"


def _mock_sidecar(
    monkeypatch, payload=None, returncode=0, corrupt=False, rejected=None, decoded=True,
    event_first=False, missing_ack=None, media_event_identity=None, media_event_source_id=None,
):
    calls = []
    if payload is None:
        payload = {"hardware_compositing": True, "audio_input_capture": True, "system_audio_capture": True}

    def run(command, **kwargs):
        calls.append((command, kwargs))
        stream = io.BytesIO(b"".join(encode_envelope(request) for request in kwargs["requests"]))
        output = b""
        while request := read_envelope(stream):
            response = SceneIpcEnvelope(
                message_type={"hello": "hello_ack", "ping": "heartbeat"}.get(
                    request.message_type, "ack"
                ),
                request_id=request.request_id,
                session_id=request.session_id,
                process_generation=request.process_generation,
                sequence=request.sequence,
                document_revision=0,
                deadline_monotonic_ms=request.deadline_monotonic_ms,
                payload=payload if request.message_type == "hello"
                else {"monotonic_ms": 100}
                if request.message_type == "ping"
                else {"applied": request.message_type != rejected},
            )
            event = b""
            if decoded and request.message_type == "open_media":
                playback_event = replace(
                    response,
                    message_type="media_playback_state",
                    sequence=0,
                    payload={
                        "source_id": media_event_source_id or request.payload["source_id"],
                        "state": 1,
                        "position_ms": 250,
                        "duration_ms": 2000,
                        "path": request.payload["path"],
                        "slot": 0,
                        "error_code": "",
                        "audio_silent": True,
                    },
                )
                event = encode_envelope(replace(playback_event, **(media_event_identity or {})))
            ack = b"" if request.message_type == missing_ack else encode_envelope(response)
            output += event + ack if event_first else ack + event
        return subprocess.CompletedProcess(
            command, returncode, b"native log\n" if corrupt else output, b"runtime diagnostics"
        )

    monkeypatch.setattr(packaging, "_run_preview_smoke", run)
    return calls


def test_smoke_requires_real_runtime_ignores_source_overrides_and_uses_binary_ipc(
    tmp_path, monkeypatch
):
    executable = tmp_path / "application" / "Solin.exe"
    _touch(executable)
    for name in (
        "PYTHONPATH",
        "PYTHONHOME",
        "LIBOBS_PATH",
        "OBS_DATA_PATH",
        "SOLIN_LIBOBS_SIDECAR_NO_RUNTIME",
    ):
        monkeypatch.setenv(name, "developer override")
    calls = _mock_sidecar(monkeypatch)
    packaging.verify_packaged_sidecar(executable)
    command, options = calls[0]
    assert command == [str(executable.resolve()), "--scene-engine-sidecar"]
    assert options["cwd"] != executable.parent
    assert "LIBOBS_PATH" not in options["env"]
    assert "SOLIN_LIBOBS_SIDECAR_NO_RUNTIME" not in options["env"]
    assert options["requests"][0].message_type == "hello"
    assert options["requests"][1].payload["document"]["sources"][0]["type"] == "image"
    opening = next(request for request in options["requests"] if request.message_type == "open_media")
    assert opening.payload["source_id"] != opening.request_id


@pytest.mark.parametrize("missing", ["audio_input_capture", "system_audio_capture"])
def test_macos_smoke_requires_both_recording_capture_capabilities(tmp_path, monkeypatch, missing):
    executable = tmp_path / "Solin"
    _touch(executable)
    _mock_sidecar(monkeypatch, payload={
        "hardware_compositing": True,
        "audio_input_capture": missing != "audio_input_capture",
        "system_audio_capture": missing != "system_audio_capture",
    })

    with pytest.raises(packaging.LibobsPackagingError, match="macOS audio capture sources"):
        packaging.verify_packaged_sidecar(executable, target_platform="macos")


@pytest.mark.parametrize("identity_field", ["request_id", "source_id", "session_id", "process_generation"])
def test_smoke_requires_progress_from_the_open_media_source(tmp_path, monkeypatch, identity_field):
    executable = tmp_path / "Solin.exe"
    _touch(executable)
    if identity_field == "source_id":
        _mock_sidecar(monkeypatch, media_event_source_id=uuid4().hex)
    else:
        _mock_sidecar(monkeypatch, media_event_identity={identity_field: "unrelated"})

    with pytest.raises(packaging.LibobsPackagingError, match="did not decode the smoke WAV"):
        packaging.verify_packaged_sidecar(executable)


@pytest.mark.parametrize("event_first", [True, False])
def test_smoke_accepts_media_event_and_ack_in_either_order(tmp_path, monkeypatch, event_first):
    executable = tmp_path / "Solin.exe"
    _touch(executable)
    _mock_sidecar(monkeypatch, event_first=event_first)
    packaging.verify_packaged_sidecar(executable)


@pytest.mark.parametrize("event_first", [True, False])
@pytest.mark.parametrize(
    "parameters, message",
    [
        ({"missing_ack": "open_media"}, "Missing packaged sidecar ack"),
        ({"rejected": "open_media"}, "rejected open_media"),
    ],
)
def test_smoke_requires_accepted_media_ack_even_when_decoded(
    tmp_path, monkeypatch, event_first, parameters, message
):
    executable = tmp_path / "Solin.exe"
    _touch(executable)
    _mock_sidecar(monkeypatch, event_first=event_first, **parameters)
    with pytest.raises(packaging.LibobsPackagingError, match=message):
        packaging.verify_packaged_sidecar(executable)


@pytest.mark.parametrize(
    "parameters, message",
    [
        ({"payload": {"hardware_compositing": False}}, "failed to initialize"),
        ({"returncode": 2}, "exited with 2"),
        ({"corrupt": True}, "Invalid packaged sidecar IPC"),
        ({"rejected": "hydrate"}, "rejected hydrate"),
        ({"rejected": "open_media"}, "rejected open_media"),
        ({"decoded": False}, "did not decode"),
    ],
)
def test_smoke_rejects_lifecycle_success_without_a_working_runtime(
    tmp_path, monkeypatch, parameters, message
):
    executable = tmp_path / "Solin.exe"
    _touch(executable)
    _mock_sidecar(monkeypatch, **parameters)
    with pytest.raises(packaging.LibobsPackagingError, match=message):
        packaging.verify_packaged_sidecar(executable)
