"""Deterministic envelope, cancellation and native ownership checks for background audio."""

from pathlib import Path
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from solin.core.media.sidecar.background_audio import BackgroundAudio, BackgroundReply, _Decoder
from solin.core.media.sidecar.source import Source, State

_OPEN = dict(type="background_open", serial=1, path=str(Path(__file__)), volume=0.8, muted=False)
_UPDATE = dict(type="background_update", serial=1)


class BackgroundDecoderTests(TestCase):
    def setUp(self) -> None:
        self.now = 10.0
        self.enterContext(patch("solin.core.media.sidecar.background_audio.monotonic", lambda: self.now))
        self.create = self.enterContext(patch("solin.core.media.sidecar.background_audio.Source"))
        self.native = self.create.return_value.native
        self.native.media_state = State.PLAYING
        self.native.media_time = 50
        self.events: list[BackgroundReply] = []
        self.decoder = _Decoder(Mock(), self.events.append)
        self.addCleanup(self.decoder.finish, "stopped")

    def open(self, request: dict) -> None:
        self.decoder.step(request)
        self.decoder.step(None)

    def test_reverse_duck_and_stop_from_partial_gain_without_rising(self):
        self.open(_OPEN)
        self.decoder.step(_UPDATE | {"muted": True})
        self.now += 0.1
        self.decoder.step(_UPDATE | {"muted": False})
        self.assertAlmostEqual(self.native.volume, 0.4)
        self.now += 0.1
        self.decoder.step(_UPDATE | {"fadeStart": self.now, "fadeMs": 2000})
        self.assertAlmostEqual(self.native.volume, 0.6)
        self.now += 1
        self.decoder.step(_UPDATE | {"volume": 1, "muted": False})
        self.assertAlmostEqual(self.native.volume, 0.3)
        self.now += 1
        self.assertIsNone(self.decoder.step(None))
        self.create.return_value.close.assert_called_once()
        self.assertEqual(self.events, [BackgroundReply(1, "playing"), BackgroundReply(1, "stopped")])

    def test_stop_while_muted_prevents_foreground_release_from_restoring_audio(self):
        self.open(_OPEN)
        self.decoder.step(_UPDATE | {"muted": True})
        self.now += 0.3
        self.decoder.step(_UPDATE | {"fadeStart": self.now, "fadeMs": 5000})
        self.decoder.step(_UPDATE | {"muted": False})
        self.now += 1
        self.decoder.step(None)
        self.assertEqual(self.native.volume, 0)
        self.assertIsNone(self.decoder.step(_UPDATE | {"fadeStart": self.now, "fadeMs": 0}))
        self.assertEqual(self.events[-1].state, "stopped")

    def test_mute_does_not_prevent_progress_or_restore_stale_volume(self):
        self.open(_OPEN | {"muted": True})
        self.assertEqual(self.events, [BackgroundReply(1, "playing")])
        self.decoder.step(_UPDATE | {"volume": 0.5})
        self.decoder.step(_UPDATE | {"muted": False})
        self.now += 0.3
        self.decoder.step(None)
        self.assertEqual(self.native.volume, 0.5)
        self.native.media_state = State.ENDED
        self.assertIsNone(self.decoder.step(None))
        self.assertEqual(self.events[-1].state, "ended")

    def test_fade_budget_includes_startup_and_never_opens_after_expiry(self):
        self.open(_OPEN | {"fadeStart": self.now - 2, "fadeMs": 1000})
        self.create.assert_not_called()
        self.assertEqual(self.events, [BackgroundReply(1, "stopped")])
        self.open(_OPEN | {"serial": 2, "fadeStart": self.now - 2, "fadeMs": 4000})
        self.assertAlmostEqual(self.native.volume, 0.4)
        self.now += 2
        self.assertIsNone(self.decoder.step(None))
        self.assertEqual(self.events[-1], BackgroundReply(2, "stopped"))

    def test_opening_has_a_stop_deadline_even_before_first_audio(self):
        self.native.media_state = State.OPENING
        self.open(_OPEN)
        self.decoder.step(_UPDATE | {"fadeStart": self.now, "fadeMs": 300})
        self.now += 0.4
        self.assertIsNone(self.decoder.step(None))
        self.assertEqual(self.events, [BackgroundReply(1, "stopped")])

    def test_stalled_decoder_stops_scheduling_and_reports_a_single_error(self):
        self.open(_OPEN)
        self.now += 16
        self.assertIsNone(self.decoder.step(None))
        self.assertIsNone(self.decoder.step(None))
        self.assertEqual(self.events, [BackgroundReply(1, "playing"), BackgroundReply(1, "error")])
        self.create.return_value.close.assert_called_once()

    def test_bad_controls_fail_only_the_current_track(self):
        self.open(_OPEN | {"volume": True})
        self.create.assert_not_called()
        self.open(_OPEN | {"serial": 2})
        self.assertIsNone(self.decoder.step(_UPDATE | {"serial": 2, "fadeMs": -1, "fadeStart": self.now}))
        self.assertEqual(
            self.events,
            [BackgroundReply(1, "error"), BackgroundReply(2, "playing"), BackgroundReply(2, "error")],
        )


class BackgroundWorkerTests(TestCase):
    def test_skipping_during_open_coalesces_to_latest_and_releases_skipped_track(self):
        opening, resume, ready = Event(), Event(), Event()
        events: list[BackgroundReply] = []
        decoders = []

        def create(*args, **kwargs):
            opening.set()
            if not resume.wait(3):
                raise TimeoutError
            decoder = Mock(native=Mock(media_state=State.PLAYING, media_time=1, volume=args[2]))
            decoders.append(decoder)
            return decoder

        def receive(reply):
            events.append(reply)
            if reply == BackgroundReply(3, "playing"):
                ready.set()

        with patch("solin.core.media.sidecar.background_audio.Source", side_effect=create) as source:
            worker = BackgroundAudio(Mock(), receive)
            try:
                worker.submit(_OPEN)
                self.assertTrue(opening.wait(3))
                worker.submit(_OPEN | {"serial": 2})
                worker.submit(_OPEN | {"serial": 3})
                worker.submit(_UPDATE | {"serial": 3, "muted": True})
                worker.submit(_UPDATE | {"serial": 2, "fadeMs": 0, "fadeStart": 0})
                resume.set()
                self.assertTrue(ready.wait(3))
            finally:
                resume.set()
                worker.close()
            self.assertEqual(source.call_count, 2)
            self.assertEqual([d.native.volume for d in decoders], [0.0, 0.0])
            self.assertNotIn(BackgroundReply(1, "playing"), events)
            self.assertCountEqual([e.serial for e in events if e.state == "stopped"], [1, 2, 3])

    def test_audio_monitor_has_no_render_subscription(self):
        runtime = Mock()
        with patch("solin.core.media.sidecar.source._MediaProcedures"):
            source = Source(runtime, "music.wav", 0, 100, audio_only=True)
            source.close()
        runtime.monitor.assert_called_once()
        runtime.ob.add_main_render_callback.assert_not_called()
        runtime.lib.obs_source_release.assert_called_once()
