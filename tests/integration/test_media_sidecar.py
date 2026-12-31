"""Native transport in the supervised process, with no Qt application or preview endpoint."""

import os
import subprocess
import sys
import tempfile
import unittest
import wave
from io import BytesIO
from pathlib import Path
from queue import Queue
from threading import Thread
from time import monotonic
from typing import BinaryIO, cast

from solin.core.media import protocol
from solin.core.media.extraction.process import executable
from solin.core.media.paths import runtime_root
from tests.support.media_http import Resource, origin

_MODULE = [sys.executable, "-m", "solin.core.media.sidecar"]


class SidecarTests(unittest.TestCase):
    @unittest.skipUnless(
        sys.platform in ("win32", "darwin") and (runtime_root() / "pylibobs").is_dir(),
        "Requires the Windows or macOS media runtime",
    )
    def test_playback_startup_does_not_activate_capture_helpers(self) -> None:
        # Inspect the loaded modules inside an isolated process, without matching OBS log text.
        script = """
from solin.core.media.sidecar.runtime import Runtime
runtime = Runtime()
runtime.start()
try:
    for module in (b"win-capture", b"solin-window-capture", b"solin-window-capture.dylib"):
        if runtime.lib.obs_get_module(module) != runtime.ffi.NULL:
            raise RuntimeError("Unexpected capture module")
finally:
    runtime.close()
"""
        subprocess.run([sys.executable, "-c", script], check=True, timeout=25)

    def test_missing_runtime_reports_unavailable_before_exit(self) -> None:
        with tempfile.TemporaryDirectory() as empty:
            result = subprocess.run(
                _MODULE, input=b"", capture_output=True, timeout=10, env=os.environ | {"SOLIN_RUNTIME": empty}
            )
        hello = protocol.read_message(BytesIO(result.stdout))
        assert hello
        self.assertEqual(hello["type"], "hello")
        self.assertFalse(hello["available"])
        self.assertTrue(hello["error"])
        self.assertNotEqual(result.returncode, 0)


@unittest.skipUnless((runtime_root() / "pylibobs").is_dir(), "Requires prepared OBS runtime")
@unittest.skipIf(sys.platform.startswith("linux") and not os.getenv("DISPLAY"), "Requires X11 EGL")
class NativeTransportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.child = self.enterContext(
            subprocess.Popen(
                _MODULE,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                env=os.environ | {"SOLIN_PLAYBACK_SILENCE_HOLD_MS": "700"},
            )
        )
        self.events: Queue[dict | None] = Queue()
        assert self.child.stdout
        self.reader = Thread(target=self._read, daemon=True)
        self.reader.start()
        self.addCleanup(self._close)
        hello = self.events.get(timeout=20)
        assert hello
        self.assertEqual(hello["version"], protocol.VERSION)
        self.assertTrue(hello["available"], hello["error"])

    def _read(self) -> None:
        assert self.child.stdout
        try:
            while event := protocol.read_message(cast(BinaryIO, self.child.stdout)):
                self.events.put(event)
        finally:
            self.events.put(None)

    def _close(self) -> None:
        try:
            if self.child.poll() is None:
                assert self.child.stdin
                self.child.stdin.close()
            self.assertEqual(self.child.wait(timeout=6), 0)
        finally:
            self.child.kill()
            self.reader.join(timeout=3)

    def send(self, command: str, epoch: int, **fields: object) -> None:
        assert self.child.stdin
        protocol.write_message(cast(BinaryIO, self.child.stdin), dict(type=command, epoch=epoch, **fields))

    def expect(self, epoch: int, state: str, *, silent: bool | None = None) -> dict:
        deadline = monotonic() + 15
        while True:
            event = self.events.get(timeout=max(0, deadline - monotonic()))
            if not event:
                self.fail("Sidecar exited before the expected event")
            if event.get("epoch") == epoch:
                if event["state"] == state and (silent is None or event["audioSilent"] is silent):
                    return event
                self.assertNotIn(event["state"], ("error", "ended"), event)

    def expect_music(self, serial: int, state: str) -> None:
        deadline = monotonic() + 10
        while True:
            event = self.events.get(timeout=max(0, deadline - monotonic()))
            assert event
            if event["type"] == "background_state":
                self.assertEqual((event["serial"], event["state"]), (serial, state))
                return
            self.assertNotIn(event.get("state"), ("ended", "error"), event)

    @unittest.skipUnless(sys.platform in ("win32", "darwin"), "Requires a dedicated window module")
    def test_window_discovery_has_no_live_routes_or_capture_side_effects(self) -> None:
        self.send("window_choices", 0, serial=1)
        deadline = monotonic() + 10
        while True:
            event = self.events.get(timeout=max(0, deadline - monotonic()))
            assert event
            if event["type"] == "scene_result":
                self.assertEqual(event["serial"], 1)
                if sys.platform == "darwin" and event["error"]:
                    self.assertEqual(event["error"], "screen_permission")
                    self.assertNotIn("choices", event)
                else:
                    self.assertFalse(event["error"])
                    self.assertIsInstance(event["choices"], list)
                    self.assertIsInstance(event["wgcAvailable"], bool)
                self.assertNotIn("programId", event)
                self.assertNotIn("liveId", event)
                return

    def test_background_and_foreground_have_independent_transports(self) -> None:
        path = self.folder / "music.wav"
        with wave.open(str(path), "wb") as audio:
            audio.setparams((1, 2, 16000, 0, "NONE", ""))
            audio.writeframes(bytes(2 * 16000 * 12))
        self.send("background_open", 0, serial=1, path=str(path), volume=0.25, muted=True)
        self.expect_music(1, "playing")
        self.send("open", 1, path=str(path), volume=0, rate=1)
        self.expect(1, "playing")
        self.send("pause", 1)
        self.expect(1, "paused")
        self.send("background_update", 0, serial=1, muted=False)
        self.send("background_update", 0, serial=1, volume=0.5)
        self.send("background_update", 0, serial=1, fadeStart=monotonic(), fadeMs=300)
        self.expect_music(1, "stopped")
        self.send("play", 1)
        self.expect(1, "playing")
        self.send(
            "background_open", 0, serial=2, path=str(self.folder / "missing.mp3"), volume=0, muted=False
        )
        self.expect_music(2, "error")
        self.send("background_open", 0, serial=3, path=str(path), volume=0, muted=False)
        self.expect_music(3, "playing")
        self.send("stop", 1)
        self.expect(1, "stopped")
        self.send("background_update", 0, serial=2, fadeStart=monotonic(), fadeMs=0)
        self.send("background_update", 0, serial=3, fadeStart=monotonic(), fadeMs=0)
        self.expect_music(3, "stopped")

    def test_progressive_background_ends_and_late_fade_respects_its_deadline(self) -> None:
        # MPEG-1 Layer III, 128 kbit/s, 44.1 kHz. Zero side data encodes silent frames.
        frame = b"\xff\xfb\x90\x00" + bytes(413)
        resource = Resource(frame * 80)
        with origin({"/song.mp3": resource}) as host:
            self.send("background_open", 0, serial=1, path=host + "/song.mp3", volume=0.25, muted=True)
            self.expect_music(1, "playing")
            self.expect_music(1, "ended")
        self.send(
            "background_open",
            0,
            serial=2,
            path="missing.mp3",
            volume=0,
            muted=False,
            fadeMs=1000,
            fadeStart=monotonic() - 2,
        )
        self.expect_music(2, "stopped")

    def test_invalid_initial_framing_rejects_only_the_current_epoch(self) -> None:
        self.send("open_content", 1, framing=dict(zoom=True, x=0, y=0))
        self.assertTrue(self.expect(1, "error")["error"])
        self.send("open_content", 2, framing=None)
        self.expect(2, "opening")
        self.send("stop", 2)
        self.expect(2, "stopped")

    def activity_clip(self) -> Path:
        path = self.folder / "activity.wav"
        with wave.open(str(path), "wb") as audio:
            audio.setparams((1, 2, 8000, 0, "NONE", ""))
            tone = (b"\x00\x10" * 10 + b"\x00\xf0" * 10) * 200
            audio.writeframes(tone + bytes(24000) + tone + bytes(32000))
        return path

    def test_remote_live_meter_detects_the_middle_gap_and_return_of_sound(self) -> None:
        resource = Resource(self.activity_clip().read_bytes())
        with origin({"/activity.wav": resource}) as host:
            self.send("open", 1, path=host + "/activity.wav", volume=0, rate=1, monitorAudio=True)
            quiet = self.expect(1, "playing", silent=True)
            self.assertLess(quiet["position"], 2000)
            audible = self.expect(1, "playing", silent=False)
            self.assertLess(audible["position"], 2700)
            self.expect(1, "playing", silent=True)
            self.expect(1, "ended", silent=False)

    @unittest.skipUnless(executable().is_file(), "Requires the prepared FFmpeg runtime")
    def test_local_monitoring_uses_only_the_quiet_tail_and_can_be_switched_off(self) -> None:
        self.send(
            "open", 1, path=str(self.activity_clip()), volume=0, rate=1.0, monitorAudio=True, leased=True
        )
        first = self.expect(1, "playing", silent=True)
        self.assertGreaterEqual(first["position"], 2500)
        self.assertLess(first["position"], 3200)
        self.send("monitor_audio", 1, enabled=False)
        self.expect(1, "playing", silent=False)
        self.send("monitor_audio", 1, enabled=True)
        self.expect(1, "playing", silent=True)
        self.send("pause", 1)
        self.assertIs(self.expect(1, "paused")["audioSilent"], False)
        self.send("seek", 1, position=500)
        self.send("play", 1)
        self.assertIs(self.expect(1, "playing")["audioSilent"], False)
        self.send("stop", 1)
        self.assertIs(self.expect(1, "stopped")["audioSilent"], False)
        self.assertEqual(self.events.get(timeout=5), {"type": "released", "epoch": 1})

    @unittest.skipUnless(executable().is_file(), "Requires the prepared FFmpeg runtime")
    def test_trim_turns_the_middle_gap_into_terminal_silence(self) -> None:
        # Keep 250–1750 ms. The second tone starts at 2000 ms.
        self.send(
            "open",
            1,
            path=str(self.activity_clip()),
            volume=0,
            rate=1,
            monitorAudio=True,
            startTrimTicks=2_500_000,
            endTrimTicks=27_500_000,
        )
        first = self.expect(1, "playing")
        self.assertEqual(first["duration"], 1500)
        quiet = self.expect(1, "playing", silent=True)
        self.assertGreaterEqual(quiet["position"], 250)
        self.assertLess(quiet["position"], 1500)
        self.assertEqual(self.expect(1, "ended", silent=False)["position"], 1500)

    def test_fixed_end_survives_a_longer_decoded_duration_locally_and_over_http(self) -> None:
        # The stored 250–1750 ms selection was made against 4 s. The WAV lasts 4.5 s.
        clip = self.activity_clip()
        with origin({"/clip.wav": Resource(clip.read_bytes())}) as host:
            for epoch, path in enumerate((str(clip), host + "/clip.wav"), 1):
                with self.subTest(path=path):
                    self.send(
                        "open",
                        epoch,
                        path=path,
                        volume=0,
                        rate=1,
                        startPaused=True,
                        baseDurationTicks=40_000_000,
                        startTrimTicks=2_500_000,
                        endTrimTicks=22_500_000,
                    )
                    self.assertEqual(self.expect(epoch, "paused")["duration"], 1500)
                    self.send("seek", epoch, position=1000)
                    self.assertEqual(self.expect(epoch, "paused")["position"], 1000)
                    self.send("play", epoch)
                    self.assertEqual(self.expect(epoch, "ended")["position"], 1500)

    def test_start_paused_recovers_when_audio_ends_before_the_first_sample(self) -> None:
        path = self.folder / "short.wav"
        with wave.open(str(path), "wb") as stream:
            stream.setparams((1, 2, 16000, 0, "NONE", ""))
            stream.writeframes(bytes(320))
        self.send("open", 1, path=str(path), volume=0.75, rate=1, startPaused=True)
        paused = self.expect(1, "paused")
        self.assertEqual((paused["position"], paused["duration"]), (0, 10))
        self.send("play", 1)
        self.assertEqual(self.expect(1, "ended")["position"], 10)

    def test_start_paused_holds_the_in_point_and_resumes_after_seek(self) -> None:
        audio = self.folder / "silent.wav"
        with wave.open(str(audio), "wb") as stream:
            stream.setparams((1, 2, 16000, 0, "NONE", ""))
            stream.writeframes(bytes(2 * 16000 * 2))
        video = Path(__file__).parents[1] / "fixtures/media_extract/video.mp4"
        for epoch, (path, start) in enumerate(((audio, 0), (audio, 650), (video, 0), (video, 650)), 1):
            with self.subTest(path=path.name, start=start):
                self.send(
                    "open",
                    epoch,
                    path=str(path),
                    volume=0,
                    rate=1,
                    startPaused=True,
                    startTrimTicks=start * 10_000,
                    endTrimTicks=4_500_000 if start else 0,
                )
                paused = self.expect(epoch, "paused")
                self.assertEqual(paused["position"], 0)
                self.assertEqual(paused["duration"], 900 if start else 2000)
                self.assertEqual(paused["videoWidth"] > 0, path == video)
                self.send("seek", epoch, position=400)
                self.assertEqual(self.expect(epoch, "paused")["position"], 400)
                self.send("play", epoch)
                self.assertGreaterEqual(self.expect(epoch, "playing")["position"], 400)
                self.send("stop", epoch)
                self.expect(epoch, "stopped")

    def test_trimmed_video_seeks_and_replays_from_the_in_point(self) -> None:
        video = Path(__file__).parents[1] / "fixtures/media_extract/video.mp4"
        self.send(
            "open", 1, path=str(video), volume=0, rate=1, startTrimTicks=6_500_000, endTrimTicks=4_500_000
        )
        self.send("pause", 1)
        self.send("seek", 1, position=400)
        paused = self.expect(1, "paused")
        self.assertEqual((paused["duration"], paused["position"]), (900, 400))
        self.send("play", 1)
        self.assertEqual(self.expect(1, "ended")["position"], 900)
        self.send("play", 1)
        self.send("pause", 1)
        replay = self.expect(1, "paused")
        self.assertEqual((replay["position"], replay["duration"]), (0, 900))
        self.send("open", 2, path=str(video), volume=0, rate=1, startTrimTicks=20_000_000)
        self.expect(2, "error")
        self.send("open", 3, path=str(video), volume=0, rate=1)
        self.assertEqual(self.expect(3, "playing")["duration"], 2000)

    def test_audio_pause_seek_rate_completion_video_resume_and_stop(self) -> None:
        path = self.folder / "áudio.wav"
        with wave.open(str(path), "wb") as audio:
            audio.setparams((1, 2, 16000, 0, "NONE", ""))
            audio.writeframes(bytes(2 * 16000 * 3))

        self.send("open", 1, path=str(path), volume=0, rate=1.0)
        self.send("pause", 1)
        self.send("preview", 1, endpoint="", width=0, height=0)
        paused = self.expect(1, "paused")
        self.assertEqual((paused["videoWidth"], paused["videoHeight"]), (0, 0))
        self.assertGreater(paused["duration"], 2000)
        self.send("seek", 1, position=1600)
        self.send("rate", 1, rate=1.5)
        self.send("play", 1)
        self.assertGreaterEqual(self.expect(1, "playing")["position"], 1600)
        ended = self.expect(1, "ended")
        self.assertEqual(ended["position"], paused["duration"])

        video = Path(__file__).parents[1] / "fixtures" / "media_extract" / "video.mp4"
        self.send("open", 2, path=str(video), volume=0, rate=1.0)
        self.send("pause", 2)
        self.send("seek", 2, position=800)
        paused = self.expect(2, "paused")
        self.assertEqual((paused["videoWidth"], paused["videoHeight"]), (32, 24))
        self.assertEqual(paused["position"], 800)
        self.send("preview", 2, endpoint="invalid", binding=2, width=320, height=180)
        failure = self.events.get(timeout=5)
        assert failure
        self.assertEqual(failure["type"], "surface_error")
        self.assertEqual(failure["target"], "")
        self.assertEqual(failure["epoch"], 2)
        self.assertEqual(failure["binding"], 2)
        self.assertTrue(failure["error"])
        self.send("play", 2)
        self.assertGreaterEqual(self.expect(2, "playing")["position"], 800)
        self.send("stop", 2)
        self.assertEqual(self.expect(2, "stopped")["position"], 0)
        self.send("shutdown", 2)
        self.assertEqual(self.child.wait(timeout=6), 0)

    def test_progressive_video_accepts_seek_and_ends_once(self) -> None:
        video = Path(__file__).parents[1] / "fixtures/media_extract/video.mp4"
        resource = Resource(video.read_bytes())
        with origin({"/video.mp4?token=1": resource}) as host:
            self.send("open", 1, path=host + "/video.mp4?token=1", volume=0, rate=1.0)
            self.send("pause", 1)
            self.send("seek", 1, position=800)
            paused = self.expect(1, "paused")
            self.assertEqual((paused["videoWidth"], paused["videoHeight"]), (32, 24))
            self.assertEqual(paused["position"], 800)
            self.send("rate", 1, rate=1.5)
            self.send("play", 1)
            self.assertGreaterEqual(self.expect(1, "playing")["position"], 800)
            self.assertEqual(self.expect(1, "ended")["position"], paused["duration"])
            self.assertTrue(resource.requests)

    def test_bad_file_is_not_completion_and_eof_closes_an_active_decoder(self) -> None:
        path = self.folder / "bad.wav"
        path.write_bytes(b"invalid")
        self.send("open", 1, path=str(path), volume=0, rate=1.0)
        self.assertTrue(self.expect(1, "error")["error"])
        video = Path(__file__).parents[1] / "fixtures" / "media_extract" / "video.mp4"
        self.send("open", 2, path=str(video), volume=0, rate=1.0)
        self.assertGreater(self.expect(2, "playing")["videoWidth"], 0)
