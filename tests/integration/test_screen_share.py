"""Simulate the desktop boundary while exercising real profile/player interactions."""

import unittest
from dataclasses import replace
from threading import Event, get_ident
from unittest.mock import patch

from PySide6.QtCore import QObject
from PySide6.QtGui import QGuiApplication, QImage

from solin.core.media.assets.service import MediaAssetService
from solin.features.automations.screen_share import ScreenShare
from solin.features.playback.presenter import Playback
from solin.features.playback.queue import Track
from solin.features.profiles.model import ProfileData
from solin.features.profiles.preferences import Preferences
from solin.platform import screen_share
from tests.support.playback import Transport, simulate_playback
from tests.support.qml import require_type
from tests.support.qt import owned
from tests.support.signals import wait_for_signal, wait_until


class ScreenShareTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        simulate_playback(self)
        self.enterContext(patch.object(screen_share, "supported", return_value=True))
        self.enterContext(patch.object(screen_share, "macos_accessibility_trusted", return_value=True))
        self.start = self.enterContext(patch.object(screen_share, "start_share", return_value=True))
        self.stop = self.enterContext(patch.object(screen_share, "stop_share", return_value=True))
        owner = owned(self, QObject())
        self.settings = Preferences(ProfileData(), owner)
        assets = MediaAssetService(None)
        self.addCleanup(assets.close)
        player = Playback(self.settings, owner, assets)
        self.addCleanup(player.wait_for_shutdown)
        self.player = player.service
        self.transport = require_type(self.player.engine, Transport)
        self.share = ScreenShare(self.settings, self.player, owner)
        self.addCleanup(self.share.shutdown)
        self.warnings = []
        self.share.warning.connect(self.warnings.append)
        self.video = Track("v", "v.mp4", "Video", 10000, "video")
        self.settings.setShareHotkey("Alt+S")
        self.settings.setSharePosition(42, 75)
        self.settings.setAutoShare(True)
        self.settings.setPlaybackProtection(False)

    def settle(self):
        self.assertTrue(wait_until(self.share.tasks.idle, lambda: not self.share.tasks.running))

    def play(self, track: Track):
        self.player.request((track,), track.key)
        wait_for_signal(self.player.trackChanged)
        return next(c for c in reversed(self.transport.commands) if c["action"] == "open")

    def attach(self):
        self.player.output("display", "endpoint", 1280, 720)

    def test_only_visual_content_with_an_audience_triggers_one_toggle_pair(self):
        self.assertFalse(self.play(self.video)["startPaused"])
        self.start.assert_not_called()
        self.attach()
        self.settle()
        self.assertEqual(self.start.call_args.args, ("Alt+S", 42, 75))
        self.transport.report("paused", video=True)
        self.assertFalse(self.play(replace(self.video, key="second"))["startPaused"])
        self.player.present("Browser", QImage(12, 12, QImage.Format.Format_RGB32), source="browser")
        self.player.output("windowed", "endpoint-2", 1280, 720)
        self.player.detach_output("display")
        self.settle()
        self.start.assert_called_once()
        self.stop.assert_not_called()
        self.play(Track("a", "track.wav", "Audio", 10000, "audio"))
        self.settle()
        self.player.close_session()
        self.player.detach_output("windowed")
        self.settle()
        self.stop.assert_called_once_with("Alt+S")

    def test_confirmation_and_decoder_readiness_are_both_required(self):
        self.attach()
        thread_ids = []

        def begin(*args, **kwargs):
            thread_ids.append(get_ident())
            return True

        self.start.side_effect = begin
        self.assertTrue(self.play(self.video)["startPaused"])
        self.settle()
        self.assertNotEqual(thread_ids, [get_ident()])
        self.assertNotIn("play", [c["action"] for c in self.transport.commands])
        self.transport.report("paused", video=True)
        self.assertEqual(self.transport.commands[-1]["action"], "play")
        self.settings.setAutoShare(False)
        self.settle()
        self.stop.assert_called_once_with("Alt+S")

    def test_failure_leaves_video_paused_without_repeated_toggles(self):
        self.attach()
        self.start.return_value = False
        self.assertTrue(self.play(self.video)["startPaused"])
        self.transport.report("paused", video=True)
        self.settle()
        self.transport.report("paused", video=True, position=30)
        self.assertFalse(self.player.locked)
        self.assertNotIn("play", [c["action"] for c in self.transport.commands])
        self.assertEqual(self.warnings, ["start"])
        self.player.close_session()
        self.settle()
        self.start.assert_called_once()
        self.stop.assert_not_called()

    def test_close_during_native_click_compensates_without_releasing_obsolete_video(self):
        self.attach()
        entered, release = Event(), Event()
        self.addCleanup(release.set)

        def begin(*args, **kwargs):
            entered.set()
            return release.wait(5)

        self.start.side_effect = begin
        self.assertTrue(self.play(self.video)["startPaused"])
        self.assertTrue(entered.wait(2))
        self.assertTrue(self.player.locked)
        self.transport.report("paused", video=True)
        self.player.detach_output("display")
        self.assertTrue(self.start.call_args.kwargs["cancelled"]())
        release.set()
        self.settle()
        self.assertNotIn("play", [c["action"] for c in self.transport.commands])
        self.stop.assert_called_once_with("Alt+S")
        self.assertFalse(self.player.locked)

    def test_shutdown_drains_a_success_even_without_gui_delivery(self):
        self.attach()
        completed = Event()

        def begin(*args, **kwargs):
            completed.set()
            return True

        self.start.side_effect = begin
        self.play(self.video)
        self.assertTrue(completed.wait(2))
        self.share.shutdown()
        self.stop.assert_called_once_with("Alt+S")
        self.assertFalse(self.player.locked)

    def test_changed_calibration_cancels_a_pending_click(self):
        self.attach()
        entered, release = Event(), Event()
        self.addCleanup(release.set)

        def begin(*args, **kwargs):
            entered.set()
            return release.wait(5) and not kwargs["cancelled"]()

        self.start.side_effect = begin
        self.play(self.video)
        self.assertTrue(entered.wait(2))
        pending = self.start.call_args.kwargs["cancelled"]
        self.settings.setSharePosition(200, 300)
        release.set()
        self.assertTrue(pending())
        self.settle()
        self.assertEqual(self.start.call_args.args, ("Alt+S", 200, 300))
        self.assertFalse(self.player.locked)

    def test_late_click_for_obsolete_target_is_stopped_before_recalibration(self):
        self.attach()
        committed, confirm = Event(), Event()
        self.addCleanup(confirm.set)

        def begin(*args, **kwargs):
            committed.set()
            return confirm.wait(5)

        self.start.side_effect = begin
        self.play(self.video)
        self.assertTrue(committed.wait(2))
        self.settings.setShareHotkey("Alt+D")
        confirm.set()
        self.settle()
        self.stop.assert_called_once_with("Alt+S")
        self.assertEqual(self.start.call_args.args, ("Alt+D", 42, 75))
        self.player.close_session()
        self.settle()
        self.assertEqual(self.stop.call_args.args, ("Alt+D",))

    def test_granting_accessibility_reconsiders_the_current_presentation_once(self):
        with patch("solin.features.automations.screen_share.sys") as platform:
            platform.platform = "darwin"
            with patch.object(screen_share, "macos_accessibility_trusted", return_value=False):
                self.share.refreshPermission()
                self.attach()
                self.play(self.video)
                self.transport.report("paused", video=True)
                self.assertEqual(self.warnings, ["permission"])
                self.start.assert_not_called()
            self.share.refreshPermission()
            self.share.refreshPermission()
            self.settle()
            self.start.assert_called_once()
            self.assertNotIn("play", [c["action"] for c in self.transport.commands])

    def test_disabled_and_incomplete_settings_do_not_hold_a_video(self):
        self.attach()
        self.settings.setAutoShare(False)
        self.assertFalse(self.play(self.video)["startPaused"])
        self.settings.setShareHotkey("")
        self.settings.setAutoShare(True)
        self.assertFalse(self.play(self.video)["startPaused"])
        self.start.assert_not_called()
