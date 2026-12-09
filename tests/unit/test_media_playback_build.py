from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from types import ModuleType, SimpleNamespace

import pytest

from scripts import build_media_playback as builder
from scripts import package_libobs_runtime as packaging


@pytest.fixture
def runtime(tmp_path):
    root = tmp_path / "runtime"
    effect = root / "data/libobs/default.effect"
    effect.parent.mkdir(parents=True)
    effect.write_text("upstream OBS effect")
    return root


@pytest.mark.parametrize("corrupted", [False, True])
def test_sdk_cache_reuse_checks_headers_against_verified_archive(tmp_path, monkeypatch, corrupted):
    sdk = tmp_path / "sdk-windows-x86_64"
    header = sdk / "include/libavcodec/avcodec.h"
    header.parent.mkdir(parents=True)
    header.write_bytes(b"corrupted" if corrupted else b"verified header")
    archive = tmp_path / "sdk.zip"
    with zipfile.ZipFile(archive, "w") as output:
        output.writestr("include/libavcodec/avcodec.h", b"verified header")
    monkeypatch.setattr(builder, "_download_sdk", lambda *_args: archive)
    rebuilt = []
    monkeypatch.setattr(builder, "prepare_sdk", lambda *_args: rebuilt.append(True) or sdk)
    assert builder.prepare_playback_sdk("windows", "x86_64", tmp_path) == sdk
    assert bool(rebuilt) == corrupted


@pytest.mark.parametrize(
    "platform, plugin_path, data_path, upstream_path",
    [
        (
            "windows",
            "core/solin-media-source/solin-media-source.dll",
            "core/solin-media-source/data",
            "core/obs-ffmpeg/obs-ffmpeg.dll",
        ),
        (
            "linux",
            "obs-modules/core/solin-media-source.so",
            "data/obs-modules/core/solin-media-source",
            "obs-modules/core/obs-ffmpeg.so",
        ),
        (
            "macos",
            "obs-plugins/solin-media-source.dylib",
            "data/obs-plugins/solin-media-source",
            "obs-plugins/obs-ffmpeg.dylib",
        ),
    ],
)
@pytest.mark.parametrize("failed", [False, True])
@pytest.mark.parametrize("identical", [False, True])
def test_install_qualifies_candidate_before_publishing_module_and_receipt(
    tmp_path, runtime, monkeypatch, failed, identical, platform, plugin_path, data_path, upstream_path
):
    binary = tmp_path / Path(plugin_path).name
    binary.write_bytes(b"new compiled module")
    installed = runtime / plugin_path
    installed.parent.mkdir(parents=True)
    previous = binary.read_bytes() if identical else b"previous module"
    installed.write_bytes(previous)
    unrelated = runtime / upstream_path
    unrelated.parent.mkdir(parents=True, exist_ok=True)
    unrelated.write_bytes(b"original upstream module")
    sources = tmp_path / "sources"
    locale = sources / "plugins/obs-ffmpeg/data/locale/en-US.ini"
    locale.parent.mkdir(parents=True)
    locale.write_text("upstream locale")
    (sources / "COPYING").write_text("upstream license")
    applied_patches = builder.obs_sources.patch_receipts(packaging._MEDIA_PLAYBACK_PATCHES)

    def qualify(candidate, data, module_name):
        assert candidate.read_bytes() == binary.read_bytes()
        assert installed.read_bytes() == previous
        assert (data / "locale/en-US.ini").is_file()
        assert (data / "COPYING").is_file()
        assert module_name == packaging.MEDIA_PLAYBACK_MODULE
        if failed:
            raise builder.MediaPlaybackBuildError("qualification failed")

    monkeypatch.setattr(builder, "verify_module", qualify)
    relocated = []
    monkeypatch.setattr(builder, "_relocate_macos", lambda *args, **kwargs: relocated.append(True))
    replace = builder.os.replace

    def replace_unlocked(source, destination):
        if destination == installed and identical:
            pytest.fail("An identical loaded module must not be replaced")
        return replace(source, destination)

    monkeypatch.setattr(builder.os, "replace", replace_unlocked)
    if failed:
        with pytest.raises(builder.MediaPlaybackBuildError, match="qualification"):
            builder.install_module(binary, sources, runtime, platform, applied_patches=applied_patches)
        assert installed.read_bytes() == previous
        assert not (runtime / packaging.MEDIA_PLAYBACK_MANIFEST).exists()
    else:
        assert builder.install_module(binary, sources, runtime, platform, applied_patches=applied_patches) == installed
        receipt = json.loads((runtime / packaging.MEDIA_PLAYBACK_MANIFEST).read_text())
        assert receipt["source_id"] == packaging.MEDIA_PLAYBACK_SOURCE_ID
        assert receipt["source_sha256"] == builder.obs_sources.SOURCE_SHA256
        assert runtime / receipt["plugin"]["path"] == installed
        assert receipt["plugin"]["sha256"] == hashlib.sha256(installed.read_bytes()).hexdigest()
        assert (runtime / data_path / "COPYING").is_file()
        assert (runtime / data_path / "locale/en-US.ini").is_file()
    assert bool(relocated) == (platform == "macos")
    assert unrelated.read_bytes() == b"original upstream module"
    assert not list(runtime.glob(".solin-media-*"))


def test_module_qualification_failure_includes_native_diagnostics(tmp_path, monkeypatch):
    from subprocess import CompletedProcess

    monkeypatch.setattr(
        builder.subprocess,
        "run",
        lambda *_a, **_k: CompletedProcess([], 3, "native output", "native error"),
    )
    with pytest.raises(builder.MediaPlaybackBuildError, match="native error"):
        builder.verify_module(
            tmp_path / "module.dll", tmp_path / "data", packaging.MEDIA_PLAYBACK_MODULE,
        )


def test_concurrent_install_keeps_qualified_module_and_receipt_together(tmp_path, runtime, monkeypatch):
    first, second = tmp_path / "first.dll", tmp_path / "second.dll"
    first.write_bytes(b"first build")
    second.write_bytes(b"second build")
    sources = tmp_path / "sources"
    locale = sources / "plugins/obs-ffmpeg/data/locale/en-US.ini"
    locale.parent.mkdir(parents=True)
    locale.write_text("upstream locale")
    (sources / "COPYING").write_text("upstream license")
    manifest = runtime / packaging.MEDIA_PLAYBACK_MANIFEST
    applied_patches = builder.obs_sources.patch_receipts(packaging._MEDIA_PLAYBACK_PATCHES)
    before_first_receipt, publish_first = threading.Event(), threading.Event()
    second_lock_attempt, second_lock_acquired = threading.Event(), threading.Event()
    replace = builder.os.replace
    lock = packaging._exclusive_file_lock

    @contextmanager
    def observe_lock(*args, **kwargs):
        second_publisher = before_first_receipt.is_set()
        if second_publisher:
            second_lock_attempt.set()
        with lock(*args, **kwargs):
            if second_publisher:
                second_lock_acquired.set()
            yield

    def interleave(source, destination):
        if destination == manifest and not before_first_receipt.is_set():
            before_first_receipt.set()
            assert publish_first.wait(10)
        replace(source, destination)

    monkeypatch.setattr(builder, "verify_module", lambda *_: None)
    monkeypatch.setattr(builder.os, "replace", interleave)
    monkeypatch.setattr(packaging, "_exclusive_file_lock", observe_lock)
    with ThreadPoolExecutor(max_workers=2) as pool:
        install_first = pool.submit(
            builder.install_module, first, sources, runtime, "windows", applied_patches=applied_patches,
        )
        try:
            assert before_first_receipt.wait(10)
            install_second = pool.submit(
                builder.install_module, second, sources, runtime, "windows", applied_patches=applied_patches,
            )
            assert second_lock_attempt.wait(10)
            assert not second_lock_acquired.wait(0.5)
        finally:
            publish_first.set()
        assert install_first.result() == install_second.result()

    packaging._media_playback_receipt(runtime, "windows")
    assert second_lock_acquired.is_set()


@pytest.mark.parametrize(
    "module_name, source_id, settings, valid_source, stop_available, error", [
        (packaging.MEDIA_PLAYBACK_MODULE, packaging.MEDIA_PLAYBACK_SOURCE_ID,
         {"is_local_file": True, "local_file": ""}, True, False, None),
        (packaging.MEDIA_PLAYBACK_MODULE, packaging.MEDIA_PLAYBACK_SOURCE_ID,
         {"is_local_file": True, "local_file": ""}, False, False, "OBS source could not be created"),
        (packaging.MACOS_RECORDING_AUDIO_MODULE, packaging.MACOS_RECORDING_AUDIO_SOURCE_ID,
         {"device_id": ""}, True, True, None),
        (packaging.MACOS_RECORDING_AUDIO_MODULE, packaging.MACOS_RECORDING_AUDIO_SOURCE_ID,
         {"device_id": ""}, False, True, "did not report the invalid device"),
        (packaging.MACOS_RECORDING_AUDIO_MODULE, packaging.MACOS_RECORDING_AUDIO_SOURCE_ID,
         {"device_id": ""}, True, False, "cannot stop capture explicitly"),
    ],
)
def test_module_requires_its_own_behavioral_check(
    tmp_path, monkeypatch, module_name, source_id, settings, valid_source, stop_available, error,
):
    opened, created, released, procedures, properties_released = [], [], [], [], []
    binary, data = tmp_path / "module.dll", tmp_path / "data"
    properties = SimpleNamespace(
        get=lambda key: SimpleNamespace(description="device_unavailable" if valid_source else "")
        if key == "solin_capture_error" else None,
        release=lambda: properties_released.append(True),
    )
    source = SimpleNamespace(
        _ptr=object(), id=source_id if valid_source else "", get_properties=lambda: properties,
        release=lambda: released.append(True),
    )
    proc_handler = object()

    def call_proc(handler, name, _params):
        assert handler is proc_handler
        assert not released
        procedures.append(name)
        return stop_available

    class Context:
        def __init__(self, **_options):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def set_audio(self, **_options):
            pass

    library = SimpleNamespace(
        obs_open_module=lambda handle, binary, data: opened.append((binary, data)) or 0,
        obs_init_module=lambda _handle: True,
        obs_source_get_proc_handler=lambda pointer: proc_handler if pointer is source._ptr else None,
        proc_handler_call=call_proc,
    )
    package = ModuleType("pylibobs")
    package.enum_source_types = lambda: [source_id]
    context_module = ModuleType("pylibobs.context")
    context_module.OBSContext = Context
    source_module = ModuleType("pylibobs.source")
    source_module.Source = SimpleNamespace(create=lambda *_args: created.append(_args[-1]) or source)
    ffi_module = ModuleType("pylibobs._ffi")
    ffi_module.ffi = SimpleNamespace(
        new=lambda _declaration: [object()],
        cast=lambda _declaration, function: function,
        addressof=getattr,
        NULL=None,
    )
    ffi_module.get_lib = lambda: library
    for module in (package, context_module, source_module, ffi_module):
        monkeypatch.setitem(sys.modules, module.__name__, module)
    if error is None:
        builder._qualify_module(binary, data, module_name)
    else:
        with pytest.raises(RuntimeError, match=error):
            builder._qualify_module(binary, data, module_name)
    assert opened == [(binary.as_posix().encode(), data.as_posix().encode())]
    assert created == [settings]
    assert procedures == (
        [b"stop_capture"] if module_name == packaging.MACOS_RECORDING_AUDIO_MODULE and valid_source else []
    )
    assert released == [True]
    assert properties_released == ([True] if module_name == packaging.MACOS_RECORDING_AUDIO_MODULE else [])


def test_module_without_required_qualification_is_rejected(tmp_path):
    with pytest.raises(builder.MediaPlaybackBuildError, match="qualification check"):
        builder.verify_module(tmp_path / "module.dll", tmp_path / "data", "unqualified_module")


def test_recording_qualification_uses_the_runtime_status_reader(monkeypatch):
    from solin.core.media.obs_runtime import ObsRuntime

    source = object()
    calls = []

    def read_status(ob_source):
        calls.append(("status", ob_source))
        return "device_unavailable"

    monkeypatch.setattr(ObsRuntime, "recording_audio_capture_status", read_status)
    monkeypatch.setattr(ObsRuntime, "stop_recording_audio_capture", lambda ob_source: calls.append(("stop", ob_source)))

    builder._check_recording_audio(source, packaging.MACOS_RECORDING_AUDIO_SOURCE_ID)

    assert calls == [("status", source), ("stop", source)]


@pytest.mark.parametrize("input_edit", ["none", "persistent", "reverted", "playback_patch"])
def test_macos_build_publishes_receipts_for_the_compiled_inputs(
    tmp_path, runtime, monkeypatch, input_edit,
):
    native = tmp_path / "native"
    recipe = native / "media_playback/CMakeLists.txt"
    child_recipe = native / "macos_recording_audio/CMakeLists.txt"
    for path in (recipe, child_recipe):
        path.parent.mkdir(parents=True)
        path.write_text("local build recipe")
    implementation = child_recipe.with_name("capture.m")
    original = b"capture implementation"
    implementation.write_bytes(original)
    child_recipe.with_name("build-inputs.txt").write_text("solin-recording-audio capture.m\n")
    shutil.copytree(builder.MEDIA_PLAYBACK_SOURCE_DIRECTORY / "patches", recipe.parent / "patches")
    patches = recipe.parent / "patches"
    applied_patches = builder.obs_sources.patch_receipts(patches)
    monkeypatch.setattr(builder, "MEDIA_PLAYBACK_SOURCE_DIRECTORY", recipe.parent)
    monkeypatch.setattr(packaging, "_NATIVE_SOURCE_ROOT", native)
    monkeypatch.setattr(packaging, "_MEDIA_PLAYBACK_PATCHES", patches)
    build_dir = tmp_path / "build"
    build_dir.mkdir()
    sources = tmp_path / "sources"
    locale = sources / "plugins/obs-ffmpeg/data/locale/en-US.ini"
    locale.parent.mkdir(parents=True)
    locale.write_text("upstream locale")
    (sources / "COPYING").write_text("upstream license")

    compile_input = implementation

    def compile_modules(command):
        nonlocal compile_input
        if "-S" in command:
            source_dir = Path(command[command.index("-S") + 1])
            compile_input = source_dir.parent / "macos_recording_audio" / implementation.name
        if "--build" in command:
            output = Path(command[command.index("--build") + 1])
            output.mkdir(parents=True, exist_ok=True)
            if input_edit == "playback_patch":
                patch = patches / applied_patches[0]["file"]
                patch.write_bytes(patch.read_bytes() + b"\n")
            if input_edit in {"persistent", "reverted"}:
                implementation.write_bytes(b"changed capture implementation")
            (output / f"{packaging.MEDIA_PLAYBACK_MODULE}.dylib").write_bytes(b"playback")
            (output / f"{packaging.MACOS_RECORDING_AUDIO_MODULE}.dylib").write_bytes(
                compile_input.read_bytes()
            )
        if "--test-dir" in command and input_edit == "reverted":
            implementation.write_bytes(original)

    qualified = []
    monkeypatch.setattr(builder, "target", lambda: ("macos", "arm64"))
    monkeypatch.setattr(builder, "installed_runtime", lambda *_: runtime)
    monkeypatch.setattr(builder.obs_sources, "download_sources", lambda cache: cache / "obs.tar.gz")
    monkeypatch.setattr(builder, "prepare_sources", lambda *_: (sources, applied_patches))
    monkeypatch.setattr(builder, "prepare_playback_sdk", lambda *_: tmp_path / "sdk")
    monkeypatch.setattr(builder.shutil, "which", lambda _: "cmake")
    monkeypatch.setattr(builder, "_run", compile_modules)
    monkeypatch.setattr(builder, "_relocate_macos", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(builder, "verify_module", lambda _binary, _data, module: qualified.append(module))
    options = {"build_directory": build_dir, "cache_directory": tmp_path / "cache"}
    if input_edit in {"persistent", "playback_patch"}:
        with pytest.raises(builder.MediaPlaybackBuildError, match="changed during compilation"):
            builder.build_media_playback(**options)
        assert not qualified
        assert not (runtime / packaging.MEDIA_PLAYBACK_MANIFEST).exists()
        assert not (runtime / packaging.MACOS_RECORDING_AUDIO_MANIFEST).exists()
    else:
        builder.build_media_playback(**options)
        assert set(qualified) == {packaging.MEDIA_PLAYBACK_MODULE, packaging.MACOS_RECORDING_AUDIO_MODULE}
        packaging._macos_recording_audio_receipt(runtime)
        binary = packaging.module_binary_path(runtime, "macos", packaging.MACOS_RECORDING_AUDIO_MODULE)
        assert binary.read_bytes() == original
        playback_receipt = json.loads((runtime / packaging.MEDIA_PLAYBACK_MANIFEST).read_text())
        assert playback_receipt["patches"] == applied_patches


def test_concurrent_macos_build_publishes_its_own_recording_binary(tmp_path, runtime, monkeypatch):
    sources = tmp_path / "sources"
    locale = sources / "plugins/obs-ffmpeg/data/locale/en-US.ini"
    locale.parent.mkdir(parents=True)
    locale.write_text("upstream locale")
    (sources / "COPYING").write_text("upstream license")
    first_tested, finish_first = threading.Event(), threading.Event()
    applied_patches = builder.obs_sources.patch_receipts(packaging._MEDIA_PLAYBACK_PATCHES)
    def run_cmake(command):
        if "--build" in command:
            output = Path(command[command.index("--build") + 1])
            output.mkdir(parents=True, exist_ok=True)
            configuration = command[command.index("--config") + 1]
            for module in (packaging.MEDIA_PLAYBACK_MODULE, packaging.MACOS_RECORDING_AUDIO_MODULE):
                (output / f"{module}.dylib").write_bytes(f"{module}:{configuration}".encode())
        elif "--test-dir" in command and command[command.index("--build-config") + 1] == "Release":
            first_tested.set()
            assert finish_first.wait(10)

    monkeypatch.setattr(builder, "target", lambda: ("macos", "arm64"))
    monkeypatch.setattr(builder, "installed_runtime", lambda *_: runtime)
    monkeypatch.setattr(builder.obs_sources, "download_sources", lambda cache: cache / "obs.tar.gz")
    monkeypatch.setattr(builder, "prepare_sources", lambda *_: (sources, applied_patches))
    monkeypatch.setattr(builder, "prepare_playback_sdk", lambda *_: tmp_path / "sdk")
    monkeypatch.setattr(builder.shutil, "which", lambda _: "cmake")
    monkeypatch.setattr(builder, "_run", run_cmake)
    monkeypatch.setattr(builder, "_relocate_macos", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(builder, "verify_module", lambda *_: None)

    def build(configuration):
        builder.build_media_playback(
            build_directory=tmp_path / "build", cache_directory=tmp_path / "cache",
            configuration=configuration,
        )

    def assert_installed(configuration):
        packaging._macos_recording_audio_receipt(runtime)
        binary = packaging.module_binary_path(runtime, "macos", packaging.MACOS_RECORDING_AUDIO_MODULE)
        assert binary.read_bytes() == f"{packaging.MACOS_RECORDING_AUDIO_MODULE}:{configuration}".encode()

    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(build, "Release")
        try:
            assert first_tested.wait(10)
            build("Debug")
            assert_installed("Debug")
        finally:
            finish_first.set()
        first.result(timeout=10)

    assert_installed("Release")


@pytest.mark.parametrize("provider_present", [True, False])
def test_linux_cmake_links_the_runtime_soname_and_rejects_only_legacy_provider(
    tmp_path, provider_present
):
    cmake = shutil.which("cmake")
    if cmake is None:
        pytest.skip("CMake is required for the native link contract")
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    provider = runtime / "libobs.so.30"
    if provider_present:
        provider.write_bytes(b"current runtime provider")
    (runtime / "libobs.so.0").write_bytes(b"obsolete provider")
    recipe = (packaging.MEDIA_PLAYBACK_SOURCE_DIRECTORY / "CMakeLists.txt").read_text(encoding="utf-8")
    # Configure the production resolver and Linux invocation with a controlled
    # provider directory. No compiler or OBS process is needed for this contract.
    function = re.search(r"(?ms)^function\(runtime_library\b.*?^endfunction\(\)", recipe)
    invocation = re.search(r"runtime_library\(obs libobs\.so(?:\.\d+)*\)", recipe)
    assert function is not None and invocation is not None
    (tmp_path / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.25)\n"
        "project(obs_link_contract LANGUAGES NONE)\n"
        "set(WIN32 FALSE)\n"
        f'set(SOLIN_OBS_RUNTIME "{runtime.as_posix()}")\n'
        "add_library(solin-media-runtime INTERFACE)\n"
        f"{function.group()}\n{invocation.group()}\n"
        "get_target_property(provider solin-media-runtime INTERFACE_LINK_LIBRARIES)\n"
        'file(WRITE "${CMAKE_BINARY_DIR}/obs-link.txt" "${provider}")\n',
        encoding="utf-8",
    )
    configured = subprocess.run(
        [cmake, "-S", str(tmp_path), "-B", str(tmp_path / "build")],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if provider_present:
        assert configured.returncode == 0, configured.stdout + configured.stderr
        linked = (tmp_path / "build/obs-link.txt").read_text(encoding="utf-8")
        assert Path(linked).resolve() == provider.resolve()
    else:
        assert configured.returncode != 0
        assert str(provider.as_posix()) in configured.stderr
