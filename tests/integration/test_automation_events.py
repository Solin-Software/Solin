"""Projection activity at the simulated engine and profile boundary."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from PySide6.QtCore import QObject
from PySide6.QtGui import QGuiApplication, QImage

from solin.features.automations.events import AutomationEvents
from solin.features.playback.preparation import RenderedStill
from solin.features.playback.queue import Order, Track
from solin.features.playback.service import PlaybackService
from solin.features.profiles.model import ProfileData
from solin.features.profiles.preferences import Preferences
from tests.support.playback import Transport, simulate_playback
from tests.support.qml import require_type
from tests.support.qt import owned
from tests.support.signals import wait_for_signal


class AutomationEventsTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        simulate_playback(self)
        owner = owned(self, QObject())
        settings = Preferences(ProfileData(), owner)
        settings.setPlaybackProtection(False)
        self.player = PlaybackService(settings, owner)
        self.addCleanup(self.player.wait_for_shutdown)
        self.engine = require_type(self.player.engine, Transport)
        self.events = AutomationEvents(owner, player=self.player)
        self.addCleanup(self.events.shutdown)
        self.received: list[str] = []
        self.active: list[bool] = []
        self.events.event.connect(self.received.append)
        self.events.obsActiveChanged.connect(self.active.append)
        self.events.start()
        self.video = Track("v", "v.mp4", "Video", 10000, "video")
        self.audio = Track("a", "song.wav", "Song", 10000, "audio")

    def play(self, *items: Track):
        self.player.request(items, items[0].key, order=Order.NEXT)
        wait_for_signal(self.player.trackChanged)

    def test_successive_videos_reset_pause_without_restarting_media(self):
        self.play(self.video, Track("next", "next.mp4", "Next", 10000, "video"))
        first = self.player.epoch
        for state in ("paused", "paused", "buffering", "paused", "playing", "playing", "paused", "ended"):
            self.engine.report(state, video=True)
        self.engine.report("ended", epoch=first)
        self.engine.report("playing", video=True)
        self.engine.report("ended")
        self.assertEqual(
            self.received,
            [
                "media_started",
                "video_started",
                "media_paused",
                "media_resumed",
                "media_paused",
                "video_ended",
                "media_ended",
            ],
        )
        self.assertFalse(self.active)

    def test_file_images_and_video_share_a_visual_session_until_audio(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "image.png"
        frame = QImage(8, 8, QImage.Format.Format_RGB32)
        frame.fill(0)
        self.assertTrue(frame.save(str(path)))
        image = Track("i", str(path), "Image", 0, "image")
        self.player.output("first", "target", 800, 600)
        self.play(image, self.video, self.audio)
        self.engine.report("paused", video=True)
        self.player.skip(1)
        self.engine.report("playing", video=True)
        self.player.skip(-1)
        self.player.skip(1)
        self.engine.report("ended")
        self.engine.report("paused")
        self.engine.report("playing")
        self.player.close_session()
        self.assertEqual(
            self.received,
            ["media_started", "video_started", "video_ended", "video_started", "video_ended", "media_ended"],
        )
        self.assertEqual(self.active, [True, False])

    def test_live_presentations_and_compositions_only_drive_obs_with_an_audience(self):
        frame = QImage(8, 8, QImage.Format.Format_RGB32)
        frame.fill(0)
        self.player.present("Page", frame, source="browser")
        self.assertFalse(self.active)
        self.player.output("first", "target", 800, 600)
        self.player.output("second", "other", 800, 600)
        self.player.detach_output("first")
        self.player.present("Clock", frame, source="timer")
        self.play(RenderedStill("c", "", "Composition", 0, "image", image=frame))
        self.engine.outputFailed.emit(self.player.epoch, "second", "lost")
        self.assertEqual(self.active, [True, False])
        self.assertFalse(self.received)
        self.player.output("second", "other", 800, 600)
        self.play(self.video)
        self.engine.report("error")
        self.player.stop()
        self.assertEqual(self.active, [True, False, True, False])
        self.assertEqual(self.received, ["media_started", "video_started", "video_ended", "media_ended"])

    def test_freeze_resyncs_obs_without_replaying_events_and_shutdown_is_final(self):
        self.events.start()
        self.events.freeze(True)
        self.player.output("first", "target", 800, 600)
        self.play(self.video)
        self.engine.report("paused", video=True)
        self.assertFalse(self.active)
        self.events.freeze(False)
        self.assertEqual(self.active, [True])
        self.assertFalse(self.received)
        self.engine.report("playing", video=True)
        self.events.shutdown()
        self.events.start()
        self.player.close_session()
        self.assertEqual(self.received, ["media_resumed"])
        self.assertEqual(self.active, [True])

    def test_reentrant_stop_during_start_cannot_publish_a_stale_video_or_obs_activation(self):
        self.player.output("first", "target", 800, 600)
        self.events.event.connect(lambda name: self.player.stop() if name == "media_started" else None)
        self.play(self.video)
        self.assertEqual(self.received, ["media_started", "media_ended"])
        self.assertFalse(self.active)
