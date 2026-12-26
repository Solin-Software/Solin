"""Run short-lived, cancellable local probes independently of playback."""

import os
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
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
    path: Path,
    policy: ImagePolicy,
    cancelled: Callable[[], bool],
    deadline: float,
    window: SilenceWindow | None,
) -> Metadata | None:
    command = [
        str(executable()),
        "--source",
        str(path),
        "--image-policy",
        policy.value,
        "--parent-pipe",
        "1",
    ]
    if window:
        command.extend(("--title", "0", "--duration", "0", "--terminal-silence", window.argument()))
    # The helper watches stdin for parent death. Keep it open until exit and
    # spool stdout separately so even a full-sized image cannot block the child.
    with TemporaryFile() as output:
        process = Popen(
            command,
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
            return _run(path.absolute(), policy, cancelled, deadline, window)
    except (OSError, ValueError, RecursionError, subprocess.TimeoutExpired):
        # Invalid media, missing runtimes and failed helpers reject only this file.
        return None
