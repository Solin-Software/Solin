"""Exercise the Windows producer without binding the installed device's pipe."""

import json
import os
import subprocess
import sys
from contextlib import ExitStack
from functools import partial
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Thread
from time import monotonic
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest

from solin.core.media.paths import runtime_root
from solin.core.media.sidecar.runtime import Runtime
from solin.core.media.sidecar.virtual_camera import VirtualCamera, windows

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="DirectShow transport")


def _pipe() -> str:
    return rf"\\.\pipe\Solin.Tests.VirtualCamera.{uuid4().hex}"


def test_only_producer_can_write_and_last_close_removes_ring(monkeypatch, tmp_path):
    if sys.platform != "win32":
        pytest.skip("Win32 file permissions")
    from solin.core.media.sidecar.virtual_camera.windows import win32

    monkeypatch.setattr(win32.tempfile, "tempdir", str(tmp_path))
    with win32.mapping(win32.user_sid(), 4096) as (path, buffer):
        buffer[:4] = b"NV12"
        # Mirror the filter's sharing flags, including FILE_SHARE_DELETE.
        write = win32.kernel.CreateFileW(path, 0x40000000, 7, None, 3, 0, None)
        if write != win32.INVALID_HANDLE:
            win32.kernel.CloseHandle(write)
            pytest.fail("A subsequent opener can overwrite published frames")
        read = win32.kernel.CreateFileW(path, 0x80000000, 7, None, 3, 0, None)
        assert read != win32.INVALID_HANDLE
        win32.kernel.CloseHandle(read)
    assert not Path(path).exists()


def test_partial_start_and_pending_clients_release_the_exclusive_pipe(monkeypatch):
    if sys.platform != "win32":
        pytest.skip("Win32 named pipes")
    from solin.core.media.sidecar.virtual_camera.windows import broker, win32
    from solin.core.media.sidecar.virtual_camera.windows.transport import Endpoint, Layout

    name = _pipe()
    sid = win32.user_sid()
    session = win32.session_id(os.getpid())
    endpoint = Endpoint("unused.frames", Layout(4, 2), 1, 30)

    serve = partial(broker.serve, name, sid, session, endpoint)

    attempts = 0

    class Interrupted(Thread):
        def start(self):
            nonlocal attempts
            super().start()
            attempts += 1
            if attempts == 2:
                raise RuntimeError("Interrupted worker startup")

    with monkeypatch.context() as patcher:
        patcher.setattr(broker, "Thread", Interrupted)
        with pytest.raises(RuntimeError, match="Interrupted worker startup"), serve():
            pytest.fail("Partial ownership must not be advertised")

    with ExitStack() as clients:
        with serve() as workers:
            with pytest.raises(OSError), serve():
                pytest.fail("Two brokers cannot share a pipe")
            for _ in range(4):
                fd = os.open(name, os.O_RDWR | os.O_BINARY)
                clients.callback(os.close, fd)
                assert os.write(fd, b"SLN") == 3
            assert all(worker.is_alive() for worker in workers)
        assert not any(worker.is_alive() for worker in workers)
    with serve() as workers:
        assert all(worker.is_alive() for worker in workers)


def test_callback_failure_unwinds_every_resource_and_broker_loss_is_observable(monkeypatch, tmp_path):
    if sys.platform != "win32":
        pytest.skip("Win32 named pipes")
    from solin.core.media.sidecar.virtual_camera.windows import broker, win32

    name = _pipe()
    monkeypatch.setattr(windows, "pipe_name", lambda *_: name)
    monkeypatch.setattr(win32.tempfile, "tempdir", str(tmp_path))
    runtime = Mock()
    runtime.lib.obs_add_raw_video_callback2.side_effect = RuntimeError
    camera = VirtualCamera(runtime)
    try:
        camera.start()
        assert camera.poll() == "recovering"
        assert not list(tmp_path.glob("*.frames"))
        camera.stop()
        runtime.lib.obs_add_raw_video_callback2.side_effect = None
        workers = []

        def track_worker(**kwargs):
            thread = Thread(**kwargs)
            workers.append(thread)
            return thread

        monkeypatch.setattr(broker, "Thread", track_worker)
        monkeypatch.setattr(broker._Pipe, "serve", lambda *_: None)
        camera.start()
        for thread in workers:
            thread.join(timeout=3)
        assert camera.poll() == "recovering"
        assert camera.error == "output_broker_unavailable"
        runtime.lib.obs_remove_raw_video_callback.assert_called_once()
    finally:
        camera.close()
    assert not list(tmp_path.glob("*.frames"))


@pytest.mark.parametrize("arch", ["x64", "x86"])
@pytest.mark.skipif(
    os.getenv("SOLIN_TEST_GPU") != "1" or not (runtime_root() / "pylibobs").is_dir(),
    reason="Requires prepared GPU runtime",
)
def test_native_output(arch: str, tmp_path: Path) -> None:
    from PySide6.QtGui import QImage

    root = Path(__file__).resolve().parents[2] / "build/native/foundation"
    probe = root / f"virtual-camera-{arch}/Release/solin-virtual-camera-broker-probe.exe"
    if not probe.is_file():
        pytest.skip(f"Missing isolated {arch} broker probe")
    image = QImage(1920, 1080, QImage.Format.Format_RGB32)
    image.fill(0xFFFF0000)
    path = str(tmp_path / "red.png")
    assert image.save(path)
    result = subprocess.run(
        [sys.executable, "-X", "faulthandler", "-m", __name__, str(probe), path],
        capture_output=True,
        timeout=30,
        env=os.environ | {"TEMP": str(tmp_path), "TMP": str(tmp_path)},
    )
    diagnostics = result.stdout + result.stderr
    assert result.returncode == 0, diagnostics[-5000:].decode(errors="replace")
    assert b"Exception ignored from cffi callback" not in diagnostics
    assert not list(tmp_path.glob("*.frames"))


def _exercise(probe: str, path: str) -> None:
    pipe = _pipe()
    with ExitStack() as stack:
        stack.enter_context(patch.object(windows, "pipe_name", return_value=pipe))
        runtime = Runtime()
        runtime.start()
        stack.callback(runtime.close)
        ob = runtime.ob
        info = runtime.ffi.new("struct obs_video_info *")
        assert runtime.lib.obs_get_video_info(info)
        assert (info.output_width, info.output_height) == (1920, 1080)
        assert (info.output_format, info.colorspace, info.range) == (
            ob.VideoFormat.NV12,
            ob.ColorSpace.CS709,
            ob.VideoRange.PARTIAL,
        )
        source = ob.Source.create_private("image_source", "program", {"file": path, "unload": False})
        stack.callback(source.release)
        runtime.lib.obs_set_output_source(0, source._ptr)
        stack.callback(runtime.lib.obs_set_output_source, 0, runtime.ffi.NULL)

        deliver = Event()
        deliver.set()
        publish = windows.Publisher.publish

        def forward(owner, parameter, frame):
            if deliver.is_set():
                publish(owner, parameter, frame)

        stack.enter_context(patch.object(windows.Publisher, "publish", forward))
        camera = VirtualCamera(runtime)
        stack.callback(camera.close)
        camera.start()
        assert camera.poll() in ("starting", "ready"), camera.error
        samples: Queue[dict] = Queue()
        with subprocess.Popen([probe, pipe, "20000"], stdout=subprocess.PIPE, text=True) as process:

            def read() -> None:
                assert process.stdout
                for line in process.stdout:
                    samples.put(json.loads(line))

            def wait(predicate):
                deadline = monotonic() + 6
                last = {}
                while monotonic() < deadline:
                    state = camera.poll()
                    if predicate(state, last):
                        return last
                    assert process.poll() is None
                    try:
                        last = samples.get(timeout=0.1)
                    except Empty:
                        continue
                raise AssertionError((camera.poll(), camera.error, last))

            reader = Thread(target=read, daemon=True)
            reader.start()
            try:
                # Limited-range BT.709 red has Y=63 and U=102.
                first = wait(
                    lambda state, sample: (
                        state == "ready" and sample.get("live") and abs(sample["bytes"][0] - 63) <= 2
                    )
                )
                assert abs(first["bytes"][1] - 102) <= 2
                wait(lambda _, sample: sample.get("sequence", 0) >= first["sequence"] + 3)
                deliver.clear()
                wait(lambda state, _: state == "recovering")
                assert camera.error == "output_no_frames"
                deliver.set()
                recovered = wait(
                    lambda state, sample: (
                        state == "ready"
                        and sample.get("live")
                        and sample["generation"] != first["generation"]
                    )
                )
                assert recovered["bytes"] == first["bytes"]
                camera.stop()
                wait(lambda state, sample: state == "off" and sample.get("live") is False)
            finally:
                process.terminate()
                process.wait(timeout=3)
                reader.join(timeout=3)


if __name__ == "__main__":
    _exercise(*sys.argv[1:])
