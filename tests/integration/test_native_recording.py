"""Record the main mix in a separate process with no capture sources or displays."""

import os
import struct
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path
from threading import Event
from time import monotonic

import pytest

from solin.core.media.extraction.process import executable, extract
from solin.core.media.extraction.protocol import ImagePolicy
from solin.core.media.paths import runtime_root
from solin.core.media.sidecar.recording import Recorder
from solin.core.media.sidecar.runtime import CANVAS, OUTPUT_FPS, Runtime

_SILENT = {"mode": "none", "device_id": ""}
_HEIGHTS = (360, 540, 720, 1080)


@pytest.mark.skipif(
    os.getenv("SOLIN_TEST_GPU") != "1"
    or not (runtime_root() / "pylibobs").is_dir()
    or not executable().is_file(),
    reason="Requires a prepared media runtime and GPU",
)
@pytest.mark.parametrize("hardware", ["0", "1"], ids=["software", "hardware-with-fallback"])
def test_silent_program_recording(tmp_path: Path, hardware: str) -> None:
    from PySide6.QtGui import QImage

    image = QImage(*CANVAS, QImage.Format.Format_RGB32)
    image.fill(0xFFFF0000)
    assert image.save(str(tmp_path / "red.png"))
    result = subprocess.run(
        [sys.executable, "-X", "faulthandler", "-m", __name__, str(tmp_path)],
        capture_output=True,
        env=os.environ | {"SOLIN_RECORD_HW_ENCODE": hardware, "TEMP": str(tmp_path), "TMP": str(tmp_path)},
        timeout=90,
    )
    diagnostics = result.stdout + result.stderr
    assert result.returncode == 0, diagnostics[-6000:].decode(errors="replace")
    assert b"Exception ignored from cffi callback" not in diagnostics
    for height in _HEIGHTS:
        path = tmp_path / f"program-{height}.mp4"
        data = path.read_bytes()
        # The video sample entry carries the actual encoded dimensions.
        offset = data.index(b"avc1", data.index(b"stsd"))
        assert struct.unpack_from(">HH", data, offset + 28) == (height * 16 // 9, height)
        assert b"mp4a" in data
        assert _video_rate(data) == OUTPUT_FPS
        decoded = extract(path, policy=ImagePolicy.FRAME, cancelled=lambda: False)
        assert decoded and decoded.has_video and decoded.duration > 0 and decoded.image
        blue, green, red = decoded.image.pixels[:3]
        assert red > 220 and max(blue, green) < 30


def _video_rate(data: bytes) -> float:
    """Frame rate of a constant-rate video track, from its time scale and sample duration."""
    # The muxer finalizes with a complete index after the one that opened the file.
    handler = data.index(b"vide", data.rindex(b"moov"))
    (scale,) = struct.unpack_from(">I", data, data.rindex(b"mdhd", 0, handler) + 16)
    entries, _, duration = struct.unpack_from(">III", data, data.index(b"stts", handler) + 8)
    assert entries == 1
    return scale / duration


def _record(directory: Path) -> None:
    with ExitStack() as stack:
        runtime = Runtime()
        runtime.start()
        stack.callback(runtime.close)
        source = runtime.ob.Source.create_private(
            "image_source", "program", {"file": str(directory / "red.png"), "unload": False}
        )
        stack.callback(source.release)
        runtime.lib.obs_set_output_source(0, source._ptr)
        stack.callback(runtime.lib.obs_set_output_source, 0, runtime.ffi.NULL)

        recorder = Recorder(runtime)
        stack.callback(recorder.close)
        for height in _HEIGHTS:
            path = directory / f"program-{height}.mp4"
            recorder.start(str(path), height, _SILENT, _SILENT)
            assert recorder.active and not any(recorder.warnings.values())
            deadline = monotonic() + 12
            tick = Event()
            while recorder.frames < 12:
                recorder.poll()
                assert monotonic() < deadline, recorder.frames
                tick.wait(0.05)
            recorder.stop()
            assert not recorder.active
            info = runtime.ffi.new("struct obs_video_info *")
            assert runtime.lib.obs_get_video_info(info)
            assert (info.output_width, info.output_height) == CANVAS


if __name__ == "__main__":
    _record(Path(sys.argv[1]))
