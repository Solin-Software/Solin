"""Stage the matching FFmpeg providers and qualify the protocol in a clean child."""

import json
import os
import struct
import subprocess
import tempfile
import wave
import zlib
from pathlib import Path

_MEDIA_EXTRACT_ABI = {"avcodec": 62, "avformat": 62, "avutil": 60, "swscale": 9}


def _require_file(path: Path) -> None:
    if not path.is_file() or path.stat().st_size == 0:
        raise RuntimeError(f"Required libobs runtime file is missing or empty: {path}")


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
    from . import linux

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
    linux.stage_dependencies(root, pending)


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


def _verify_video_encoding(helper: Path, work: Path, environment: dict[str, str]) -> None:
    """Exercise the actual codec build, including libx264 availability and MP4 muxing."""

    def chunk(tag: bytes, content: bytes) -> bytes:
        return struct.pack(">I", len(content)) + tag + content + struct.pack(">I", zlib.crc32(tag + content))

    page = work / "página.png"
    header = struct.pack(">IIBBBBB", 1280, 720, 8, 2, 0, 0, 0)
    page.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(bytes((1280 * 3 + 1) * 720)))
        + chunk(b"IEND", b"")
    )
    chapter = work / "chapter.mp3"
    # Five silent MPEG-1 Layer III frames at 128 kbps, 44.1 kHz.
    chapter.write_bytes((b"\xff\xfb\x90\x00" + bytes(413)) * 5)
    pages = work / "pages.tsv"
    pages.write_text(f"10\t60\t{page}\n75\t200\t{page}\n", encoding="utf-8")
    output = work / "clip.mp4"
    command = [
        str(helper),
        "--source",
        str(chapter),
        "--encode-video",
        str(pages),
        "--output",
        str(output),
        "--video-height",
        "720",
        "--fps",
        "5",
        "--crf",
        "16",
        "--preset",
        "fast",
        "--audio-kbps",
        "80",
    ]
    # The recording ends at about 131 ms. A longer export must fail without
    # leaving a partial file or synthesizing the rest of the audio.
    short = subprocess.run(command, capture_output=True, timeout=35, env=environment, cwd=work)
    if (
        short.returncode != 2
        or output.exists()
        or json.loads(short.stdout)["error"]["code"] != "audio_too_short"
    ):
        raise RuntimeError(f"Expected a clean short-audio failure, got {short.stdout[:1024]!r}")
    pages.write_text(f"10\t60\t{page}\n75\t125\t{page}\n", encoding="utf-8")
    for args in (command, [str(helper), "--source", str(output)]):
        metadata, pixels = _run_media_extract(args, environment=environment, cwd=work)
        if (
            pixels
            or metadata.get("has_audio") is not True
            or metadata.get("has_video") is not True
            or metadata.get("duration_ms") != 100
        ):
            raise RuntimeError(f"Invalid encoded video: {metadata}")


def verify(helper: Path, root: Path, system: str, video: Path) -> None:
    environment = _media_extract_environment(system)
    with tempfile.TemporaryDirectory(prefix="solin-extraction-smoke-") as directory:
        work = Path(directory)
        version, extra = _run_media_extract([str(helper), "--version"], environment=environment, cwd=work)
        if extra:
            raise RuntimeError("Unexpected binary data after version header")
        _verify_media_extract_abi(version, root, system)
        _verify_video_encoding(helper, work, environment)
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
