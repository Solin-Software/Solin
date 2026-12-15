"""Stage the matching FFmpeg providers and qualify the protocol in a clean child."""

import json
import os
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path

_LINUX_HOST_LIBRARIES = frozenset(
    {
        "libc.so.6",
        "libm.so.6",
        "libdl.so.2",
        "librt.so.1",
        "libpthread.so.0",
        "libutil.so.1",
        "libresolv.so.2",
        "libGL.so.1",
        "libEGL.so.1",
        "libGLX.so.0",
        "libGLdispatch.so.0",
        "libOpenGL.so.0",
        "libglapi.so.0",
        "libgbm.so.1",
        "libvulkan.so.1",
        "libva.so.2",
        "libva-drm.so.2",
        "libva-x11.so.2",
        "ld-linux-x86-64.so.2",
        "ld-linux-aarch64.so.1",
    }
)
_LINUX_DOCUMENTATION_ROOT = Path("/usr/share/doc")
_MEDIA_EXTRACT_ABI = {"avcodec": 62, "avformat": 62, "avutil": 60, "swscale": 9}


def _require_file(path: Path) -> None:
    if not path.is_file() or path.stat().st_size == 0:
        raise RuntimeError(f"Required libobs runtime file is missing or empty: {path}")


def _linux_host_library(name: str) -> bool:
    return name in _LINUX_HOST_LIBRARIES or name.startswith(("libdrm", "libnss_"))


def _linux_needed_libraries(binary: Path) -> frozenset[str]:
    environment = dict(os.environ)
    environment["LC_ALL"] = "C"
    result = subprocess.run(
        ["readelf", "--dynamic", "--wide", str(binary)],
        check=True,
        capture_output=True,
        env=environment,
    )
    needed = set()
    marker = "Shared library: ["
    for line in result.stdout.decode("utf-8", errors="replace").splitlines():
        if "(NEEDED)" not in line:
            continue
        start = line.find(marker)
        end = line.find("]", start + len(marker)) if start >= 0 else -1
        if start < 0 or end < 0:
            raise RuntimeError(f"Invalid ELF dependency record in {binary}: {line.strip()}")
        name = line[start + len(marker) : end]
        if not name or Path(name).name != name:
            raise RuntimeError(f"Invalid shared-library name: {name}")
        needed.add(name)
    return frozenset(needed)


def _linux_linked_libraries(
    binary: Path,
    *,
    private_root: Path | None = None,
) -> dict[str, Path]:
    needed = _linux_needed_libraries(binary)
    environment = dict(os.environ)
    environment.pop("LD_LIBRARY_PATH", None)
    environment.pop("LD_PRELOAD", None)
    environment["LC_ALL"] = "C"
    if private_root is not None:
        private_root = private_root.resolve()
        resolved_binary = binary.resolve()
        search_paths = [private_root]
        if resolved_binary.is_relative_to(private_root):
            search_paths = list(dict.fromkeys((resolved_binary.parent, private_root)))
        environment["LD_LIBRARY_PATH"] = os.pathsep.join(map(str, search_paths))
    result = subprocess.run(
        ["ldd", str(binary)],
        check=True,
        capture_output=True,
        env=environment,
    )
    if b"not found" in result.stdout or b"not found" in result.stderr:
        raise RuntimeError(
            f"Unresolved libobs dependencies in {binary}: "
            + (result.stdout + result.stderr).decode("utf-8", errors="replace")
        )
    libraries = {}
    for line in result.stdout.decode("utf-8").splitlines():
        fields = line.split()
        if len(fields) >= 3 and fields[1] == "=>" and fields[2].startswith("/"):
            name = fields[0]
            if name not in needed:
                continue
            if Path(name).name != name:
                raise RuntimeError(f"Invalid shared-library name: {name}")
            libraries[name] = Path(fields[2]).resolve()
        elif len(fields) >= 2 and fields[0].startswith("/"):
            library = Path(fields[0]).resolve()
            if library.name in needed:
                libraries[library.name] = library
    missing = sorted(needed.difference(libraries))
    if missing:
        raise RuntimeError(f"Unresolved direct libobs dependencies in {binary}: {', '.join(missing)}")
    return libraries


def _copy_linux_dependency_notice(library: Path, root: Path) -> None:
    """Preserve the distribution's copyright notice for each bundled dependency."""
    candidates = [library.as_posix()]
    # Older package records may retain /lib paths on a merged-/usr host.
    if candidates[0].startswith("/usr/lib/"):
        candidates.append(candidates[0].removeprefix("/usr"))
    owner = []
    for candidate in candidates:
        result = subprocess.run(
            ["dpkg-query", "--search", candidate],
            check=False,
            capture_output=True,
        )
        if result.returncode == 0:
            owner = result.stdout.decode("utf-8").splitlines()
            break
    if not owner or ": " not in owner[0]:
        raise RuntimeError(f"No distribution package owns {library}")
    package = owner[0].split(": ", 1)[0].split(":", 1)[0]
    if not package or Path(package).name != package:
        raise RuntimeError(f"Invalid dependency package name: {package}")
    notice = _LINUX_DOCUMENTATION_ROOT / package / "copyright"
    _require_file(notice)
    destination = root / "licenses" / "system" / package / "copyright"
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(notice, destination)


def _set_linux_rpath(root: Path, binary: Path, *, include_binary_directory: bool = True) -> None:
    relative = os.path.relpath(root, binary.parent).replace(os.sep, "/")
    rpath = f"$ORIGIN:$ORIGIN/{relative}" if include_binary_directory else f"$ORIGIN/{relative}"
    subprocess.run(
        ["patchelf", "--set-rpath", rpath, str(binary)],
        check=True,
        capture_output=True,
    )


def stage_media_extract_dependencies(root: Path, target_platform: str) -> None:
    """Fill missing Linux dependencies from the installed archive, never replace wheel libraries."""
    if target_platform == "macos":
        for name, major in _MEDIA_EXTRACT_ABI.items():
            alias = root / "Frameworks" / f"lib{name}.{major}.dylib"
            if not alias.exists():
                canonical = alias.with_name(f"lib{name}.dylib")
                _require_file(canonical)
                alias.symlink_to(canonical.name)
        return
    if target_platform != "linux":
        return
    result = subprocess.run(
        ["pkg-config", "--variable=libdir", "libavformat"],
        check=True,
        capture_output=True,
        text=True,
    )
    libdir = Path(result.stdout.strip())
    pending = [
        (f"lib{name}.so.{major}", libdir / f"lib{name}.so.{major}")
        for name, major in _MEDIA_EXTRACT_ABI.items()
    ]
    visited: set[str] = set()
    while pending:
        name, source = pending.pop()
        if name in visited or _linux_host_library(name):
            continue
        visited.add(name)
        destination = root / name
        if destination.exists():
            _require_file(destination)
            continue
        _require_file(source)
        dependencies = _linux_linked_libraries(source)
        with tempfile.NamedTemporaryFile(dir=root, delete=False) as stream:
            candidate = Path(stream.name)
        try:
            shutil.copy2(source, candidate)
            _set_linux_rpath(root, candidate)
            candidate.replace(destination)
        finally:
            candidate.unlink(missing_ok=True)
        _copy_linux_dependency_notice(source, root)
        pending.extend(dependencies.items())


def _media_extract_environment(target_platform: str) -> dict[str, str]:
    environment = os.environ.copy()
    for name in (
        "LD_LIBRARY_PATH",
        "LD_PRELOAD",
        "DYLD_LIBRARY_PATH",
        "DYLD_FALLBACK_LIBRARY_PATH",
        "DYLD_INSERT_LIBRARIES",
        "DISPLAY",
        "WAYLAND_DISPLAY",
        "LIBOBS_PATH",
        "OBS_DATA_PATH",
        "SOLIN_MEDIA_EXTRACT_FFMPEG_DIR",
    ):
        environment.pop(name, None)
    environment["PATH"] = (
        str(Path(environment.get("SystemRoot", "C:/Windows")) / "System32")
        if target_platform == "windows"
        else ""
    )
    return environment


def _run_media_extract(command: list[str], *, environment: dict[str, str], cwd: Path) -> tuple[dict, bytes]:
    result = subprocess.run(command, capture_output=True, timeout=35, env=environment, cwd=cwd)
    if result.returncode != 0:
        diagnostics = result.stderr or result.stdout.partition(b"\n")[0]
        raise RuntimeError(
            f"Extraction helper failed qualification (exit {result.returncode}): "
            + diagnostics.decode("utf-8", errors="replace")[-4000:]
        )
    header, separator, pixels = result.stdout.partition(b"\n")
    try:
        metadata = json.loads(header)
    except (UnicodeDecodeError, ValueError) as error:
        raise RuntimeError("Extraction helper returned invalid JSON") from error
    if (
        not separator
        or not isinstance(metadata, dict)
        or metadata.get("protocol") != 1
        or metadata.get("status") != "ok"
    ):
        raise RuntimeError("Extraction helper protocol is unsupported")
    return metadata, pixels


def _verify_media_extract_abi(version: dict, root: Path, target_platform: str) -> None:
    abi = version.get("abi")
    expected = _MEDIA_EXTRACT_ABI
    if not isinstance(abi, dict) or set(abi) != set(expected):
        raise RuntimeError("Extraction helper FFmpeg ABI inventory is incomplete")
    for name, major in expected.items():
        entry = abi[name]
        if not isinstance(entry, dict):
            raise RuntimeError("Extraction helper FFmpeg ABI record is invalid")
        compiled, runtime = entry.get("compiled"), entry.get("runtime")
        if (
            type(compiled) is not int
            or type(runtime) is not int
            or compiled >> 16 != major
            or runtime >> 16 != major
            or runtime < compiled
        ):
            raise RuntimeError("Extraction helper FFmpeg ABI does not match the packaged runtime")
        filename = (
            f"{name}-{major}.dll"
            if target_platform == "windows"
            else f"lib{name}.so.{major}"
            if target_platform == "linux"
            else f"Frameworks/lib{name}.{major}.dylib"
        )
        library = entry.get("library")
        wanted = root / filename
        _require_file(wanted)
        if (
            not isinstance(library, str)
            or not Path(library).is_absolute()
            or Path(library).resolve() != wanted.resolve()
            or not wanted.resolve().is_relative_to(root.resolve())
        ):
            raise RuntimeError(f"Extraction helper loaded an unbundled FFmpeg library: {name}")


def verify(helper: Path, root: Path, system: str, video: Path) -> None:
    environment = _media_extract_environment(system)
    with tempfile.TemporaryDirectory(prefix="solin-extraction-smoke-") as directory:
        work = Path(directory)
        version, extra = _run_media_extract([str(helper), "--version"], environment=environment, cwd=work)
        if extra:
            raise RuntimeError("Unexpected binary data after version header")
        _verify_media_extract_abi(version, root, system)
        audio = work / "canção.wav"
        with wave.open(str(audio), "wb") as output:
            output.setnchannels(1)
            output.setsampwidth(2)
            output.setframerate(48000)
            output.writeframes(bytes(96000))
        image = work / "still.ppm"
        image.write_bytes(b"P6\n1 1\n255\n\xff\x00\x00")
        subtitle = work / "sub.srt"
        subtitle.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n\n", encoding="utf-8")
        for source in (audio, video, image, subtitle):
            metadata, pixels = _run_media_extract(
                [str(helper), "--source", str(source)], environment=environment, cwd=work
            )
            if (
                pixels
                or metadata.get("has_audio") is not (source == audio)
                or metadata.get("has_video") is not (source == video)
            ):
                raise RuntimeError(f"Invalid stream classification for {source.name}: {metadata}")
