"""Supervise isolated FFmpeg probes and offline video exports independently of playback."""

import os
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from subprocess import Popen
from tempfile import TemporaryFile
from threading import BoundedSemaphore
from time import monotonic

from solin.core.media.paths import runtime_root

from .protocol import MAX_RESPONSE, ImagePolicy, Metadata, SilenceWindow, decode

_SLOTS = BoundedSemaphore(2)
_TIMEOUT = 10.0
_CANCEL_INTERVAL = 0.05


def executable() -> Path:
    return runtime_root() / ("solin-media-extract.exe" if sys.platform == "win32" else "solin-media-extract")


def _environment() -> dict[str, str]:
    """Keep loader overrides out of the private FFmpeg runtime."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LD_", "DYLD_"))}
    env["PATH"] = (
        str(Path(env.get("SystemRoot", "C:/Windows")) / "System32") if sys.platform == "win32" else ""
    )
    return env


def _run(
    command: list[str],
    cancelled: Callable[[], bool],
    deadline: float,
    policy: ImagePolicy = ImagePolicy.NONE,
    window: SilenceWindow | None = None,
) -> Metadata | None:
    if cancelled():
        return None
    # The helper watches stdin for parent death. Keep it open until exit and
    # spool stdout separately so even a full-sized image cannot block the child.
    with TemporaryFile() as output:
        process = Popen(
            [str(executable()), *command, "--parent-pipe", "1"],
            stdin=subprocess.PIPE,
            stdout=output,
            stderr=subprocess.DEVNULL,
            env=_environment(),
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        assert process.stdin is not None
        try:
            while not cancelled() and (remaining := deadline - monotonic()) > 0:
                try:
                    status = process.wait(timeout=min(remaining, _CANCEL_INTERVAL))
                except subprocess.TimeoutExpired:
                    if os.fstat(output.fileno()).st_size > MAX_RESPONSE:
                        return None
                    continue
                if status or cancelled() or monotonic() >= deadline:
                    return None
                output.seek(0)
                return decode(output.read(MAX_RESPONSE + 1), policy=policy, window=window)
            return None
        finally:
            process.stdin.close()
            if process.poll() is None:
                process.kill()
                process.wait(timeout=1)


@contextmanager
def extraction_slot(
    path: Path, cancelled: Callable[[], bool], *, deadline: float | None = None
) -> Iterator[float | None]:
    """Share admission across metadata, native artwork and still image readers."""
    if deadline is None:
        deadline = monotonic() + _TIMEOUT
    if not cancelled() and path.is_file():
        while not cancelled() and (remaining := deadline - monotonic()) > 0:
            if _SLOTS.acquire(timeout=min(remaining, _CANCEL_INTERVAL)):
                try:
                    yield None if cancelled() or monotonic() >= deadline else deadline
                finally:
                    _SLOTS.release()
                return
    yield None


def extract(
    path: Path,
    *,
    policy: ImagePolicy,
    cancelled: Callable[[], bool],
    window: SilenceWindow | None = None,
    deadline: float | None = None,
) -> Metadata | None:
    """Bound both admission and process lifetime by one worker-side deadline."""
    if window and policy is not ImagePolicy.NONE:
        raise ValueError("Terminal silence analysis cannot extract images")
    try:
        with extraction_slot(path, cancelled, deadline=deadline) as deadline:
            if deadline is None:
                return None
            command = ["--source", str(path.absolute()), "--image-policy", policy.value]
            if window:
                command.extend(("--title", "0", "--duration", "0", "--terminal-silence", window.argument()))
            return _run(command, cancelled, deadline, policy, window)
    except (OSError, ValueError, RecursionError, subprocess.TimeoutExpired):
        # Invalid media, missing runtimes and failed helpers reject only this file.
        return None


@dataclass(frozen=True, slots=True)
class VideoProfile:
    """16:9 output and codec settings for a sequence of stills."""

    height: int
    fps: int
    crf: int
    preset: str
    audio_kbps_per_channel: int

    @property
    def width(self) -> int:
        return self.height * 16 // 9


@dataclass(frozen=True, slots=True)
class VideoPage:
    """Half-open interval on the original audio clock."""

    start_ms: int
    end_ms: int
    path: Path


def encode_video(
    source: Path,
    output: Path,
    pages: tuple[VideoPage, ...],
    profile: VideoProfile,
    cancelled: Callable[[], bool],
) -> int:
    """Join source intervals on a continuous output clock. Return the duration in ms."""
    if not pages or not source.is_file():
        raise ValueError("Missing audio or pages")
    manifest = output.with_suffix(".tsv")
    with manifest.open("x", encoding="utf-8", newline="\n") as stream:
        for page in pages:
            path = page.path.absolute()
            if any(c in str(path) for c in "\t\r\n"):
                raise ValueError("Invalid page path")
            stream.write(f"{page.start_ms}\t{page.end_ms}\t{path}\n")
    duration = sum(page.end_ms - page.start_ms for page in pages)
    command = [
        "--source",
        str(source.absolute()),
        "--encode-video",
        str(manifest.absolute()),
        "--output",
        str(output.absolute()),
        "--video-height",
        str(profile.height),
        "--fps",
        str(profile.fps),
        "--crf",
        str(profile.crf),
        "--preset",
        profile.preset,
        "--audio-kbps",
        str(profile.audio_kbps_per_channel),
    ]
    # Exports use the ingest queue, never the slots reserved for interactive probes.
    result = _run(command, cancelled, monotonic() + 30 * 60)
    if not result or not result.has_video or result.duration != duration or not output.is_file():
        raise OSError("Video encoding failed")
    return duration
