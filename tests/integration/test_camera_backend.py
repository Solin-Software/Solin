"""Run native camera checks without accessing a physical capture stream."""

import os
import socket
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from threading import Event
from time import monotonic
from unittest.mock import patch

import pytest

from solin.core.media.paths import runtime_root
from solin.core.media.sidecar.cameras import Captures
from solin.core.media.sidecar.runtime import Runtime


@pytest.mark.skipif(
    os.getenv("SOLIN_TEST_GPU") != "1" or not (runtime_root() / "pylibobs").is_dir(),
    reason="Requires prepared GPU runtime",
)
def test_authenticated_camera_failure_never_logs_the_address():
    result = subprocess.run([sys.executable, "-m", __name__], capture_output=True, timeout=30)
    diagnostics = result.stdout + result.stderr
    assert b"syntheticSecret" not in diagnostics
    assert b"privateCameraPath" not in diagnostics
    assert result.returncode == 0, diagnostics[-2000:]


def _exercise():
    with ExitStack() as stack:
        runtime = Runtime()
        runtime.start()
        stack.callback(runtime.close)
        captures = Captures(runtime)
        stack.callback(captures.close)
        _verify_frames(runtime, captures)
        listener = stack.enter_context(socket.socket())
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(10)
        port = listener.getsockname()[1]
        camera = dict(
            kind="rtsp",
            id="test",
            profileId="fixture",
            uri=f"rtsp://127.0.0.1:{port}/privateCameraPath",
            credentialRef="login",
            transport="tcp",
            latency=200,
        )
        stack.enter_context(
            patch("solin.core.cameras.settings.resolve", return_value=("fixture", "syntheticSecret"))
        )
        workers = stack.enter_context(ThreadPoolExecutor(max_workers=1))
        prepared = workers.submit(captures.get, camera)
        stream, _ = listener.accept()
        with stream:
            stream.settimeout(5)
            assert stream.recv(4096)
            stream.sendall(b"RTSP/1.0 404 Not Found\r\nCSeq: 1\r\n\r\n")
        source = prepared.result(timeout=5)
        assert source.muted and workers.submit(captures.get, camera).result(timeout=5) is source


def _verify_frames(runtime: Runtime, captures: Captures):
    """Push synthetic video through the real async filter and show/hide signals."""
    ob = runtime.ob
    assert ob.register_frame_source()
    camera = dict(kind="local", deviceId="synthetic", mode={})
    with ExitStack() as stack:
        stack.enter_context(patch("solin.core.cameras.settings.local", return_value=(ob.FRAME_SOURCE_ID, {})))
        clock = stack.enter_context(patch("solin.core.cameras.frames.monotonic", return_value=0.0))
        source = captures.get(camera)
        tick = Event()
        handle = ob.add_main_render_callback(lambda *_: tick.set())
        stack.callback(ob.remove_main_render_callback, handle)
        runtime.lib.obs_source_inc_showing(source._ptr)
        stack.callback(runtime.lib.obs_source_dec_showing, source._ptr)
        deadline = monotonic() + 5
        while not captures.issue(camera):
            tick.clear()
            assert tick.wait(deadline - monotonic())
            clock.return_value += 6
        while captures.issue(camera):
            tick.clear()
            ob.push_video_frame(source, bytes(64 * 32 * 4), 64, 32)
            assert tick.wait(deadline - monotonic())


if __name__ == "__main__":
    _exercise()
