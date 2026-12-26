"""Local synthetic Program capture. No devices, network or meeting server."""

import os
import struct
import subprocess
import sys
import wave
from contextlib import ExitStack
from dataclasses import asdict
from pathlib import Path
from queue import Queue
from time import monotonic
from unittest.mock import patch

import pytest

from solin.core.media.extraction.process import executable, extract
from solin.core.media.extraction.protocol import ImagePolicy
from solin.core.media.paths import runtime_root
from solin.core.media.protocol import MeetingOutputSettings
from solin.core.media.sidecar.hall_leveler import HallLeveler
from solin.core.media.sidecar.meeting_output import MeetingCommands, MeetingReply
from solin.core.media.sidecar.runtime import OUTPUT_FPS, Runtime


@pytest.mark.skipif(
    os.getenv("SOLIN_TEST_GPU") != "1"
    or not executable().is_file()
    or not (runtime_root() / "pylibobs").is_dir(),
    reason="Requires a prepared media runtime and GPU",
)
def test_program_packets_and_off_scene_music(tmp_path: Path) -> None:
    from PySide6.QtGui import QImage

    image = QImage(1920, 1080, QImage.Format.Format_RGB32)
    image.fill(0xFFFF0000)
    assert image.save(str(tmp_path / "program.png"))
    result = subprocess.run(
        [sys.executable, "-X", "faulthandler", "-m", __name__, str(tmp_path)],
        capture_output=True,
        timeout=35,
    )
    diagnostics = result.stdout + result.stderr
    assert result.returncode == 0, diagnostics[-6000:].decode(errors="replace")
    assert b"Exception ignored from cffi callback" not in diagnostics

    decoded = extract(tmp_path / "program.h264", policy=ImagePolicy.FRAME, cancelled=lambda: False)
    assert decoded and decoded.image
    blue, green, red = decoded.image.pixels[:3]
    assert red > 220 and max(blue, green) < 30


def _capture(directory: Path) -> None:
    """A stdin sink with the same wire contract as the publisher."""
    stamps: dict[int, int] = {}
    first: dict[int, int] = {}
    keyframe = sound = False
    video = bytearray()
    frames = 0
    stream = sys.stdin.buffer
    while header := stream.read(13):
        kind, pts, length = struct.unpack(">BqI", header)
        data = stream.read(length)
        assert len(data) == length and kind in (1, 2)
        assert kind not in stamps or pts > stamps[kind]
        stamps[kind] = pts
        first.setdefault(kind, pts)
        if kind == 1:
            video.extend(data)
            frames += 1
            keyframe |= b"\x00\x00\x01\x67" in data
        else:
            assert length == 1024 * 2 * 4
            sound |= max(struct.unpack("<2048f", data)) > 0.02
        if sound and keyframe and min(stamps[k] - first[k] for k in stamps) > 300_000_000:
            assert abs(first[1] - first[2]) < 5_000_000_000
            # A late encoder may drop frames, never exceed the output rate.
            assert (frames - 1) * 1e9 / (stamps[1] - first[1]) < OUTPUT_FPS * 1.1
            (directory / "program.h264").write_bytes(video)
            print('{"event":"state","state":"connected"}', flush=True)
            stream.read()
            return


def _publish(directory: Path) -> None:
    tone = directory / "music.wav"
    with wave.open(str(tone), "wb") as output:
        output.setparams((2, 2, 48000, 0, "NONE", ""))
        output.writeframes((struct.pack("<hh", 512, 512) * 24 + struct.pack("<hh", -512, -512) * 24) * 10000)
    with ExitStack() as stack:
        runtime = Runtime()
        runtime.start()
        stack.callback(runtime.close)
        program = runtime.ob.Source.create_private(
            "image_source", "program", {"file": str(directory / "program.png"), "unload": False}
        )
        stack.callback(program.release)
        runtime.lib.obs_set_output_source(0, program._ptr)
        stack.callback(runtime.lib.obs_set_output_source, 0, runtime.ffi.NULL)
        source = runtime.ob.Source.create_private(
            "ffmpeg_source",
            "music",
            {
                "local_file": str(tone),
                "is_local_file": True,
                "restart_on_activate": False,
            },
        )
        stack.callback(source.release)
        source.audio_mixers = 0
        leveler = HallLeveler(runtime.ob, source, "6", stack)
        replies: Queue[MeetingReply] = Queue()
        meeting = MeetingCommands(runtime, replies.put)
        stack.callback(meeting.close)
        meeting.background.report(source, True)
        settings = MeetingOutputSettings(
            "fixture", "http://127.0.0.1:1/.whip", "fixture", hall_feed_mode="none"
        )
        command = [
            sys.executable,
            "-m",
            "tests.integration.test_native_meeting_output",
            "capture",
            str(directory),
        ]
        stack.enter_context(
            patch("solin.core.media.sidecar.meeting_output.publish_command", return_value=command)
        )
        meeting.submit(dict(operation="start", serial=1, settings=asdict(settings)))
        deadline = monotonic() + 15
        live = audible = False
        while not (live and audible):
            event = replies.get(timeout=max(0, deadline - monotonic())).message
            assert event.get("state") != "failed"
            live |= event.get("state") == "live"
            audible |= event.get("program", -100) > -45
        leveler.tick(False)
        assert leveler.level_db > -45
        meeting.submit(dict(operation="stop", serial=2))
        while replies.get(timeout=5).message.get("state") != "idle":
            assert monotonic() < deadline
        assert source.audio_mixers == 0


if __name__ == "__main__":
    if sys.argv[1] == "capture":
        _capture(Path(sys.argv[2]))
    else:
        _publish(Path(sys.argv[1]))
