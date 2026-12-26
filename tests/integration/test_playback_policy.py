"""Projection start policy at the session and decoder boundary."""

import unittest
from dataclasses import replace

from PySide6.QtCore import QObject
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QSignalSpy

from solin.core.media.assets.service import MediaAssetService
from solin.features.automations.commands import MediaCommands
from solin.features.playback.presenter import Playback
from solin.features.playback.queue import Order, Track
from solin.features.profiles.model import ProfileData
from solin.features.profiles.preferences import Preferences
from tests.support.playback import Transport, simulate_playback
from tests.support.qml import require_type
from tests.support.qt import owned
from tests.support.signals import wait_for_signal


class PlaybackPolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        simulate_playback(self)
        owner = owned(self, QObject())
        self.settings = Preferences(ProfileData(), owner)
        assets = MediaAssetService(None)
        self.addCleanup(assets.close)
        self.player = Playback(self.settings, owner, assets)
        self.addCleanup(self.player.wait_for_shutdown)
        self.service = self.player.service
        self.engine = require_type(self.service.engine, Transport)
        self.commands = MediaCommands(self.player, owner)
        self.video = Track("video", "video.mp4", "Video", 10000, "video")

    def open(self, *tracks: Track, paused: bool = False, order: Order = Order.NEXT) -> dict:
        self.player.request(tracks, tracks[0].key, start_paused=paused, order=order)
        wait_for_signal(self.player.trackChanged)
        return self.engine.commands[-1]

    def test_automation_lock_does_not_require_protection_or_prevent_advance(self):
        self.settings.setPlaybackProtection(False)
        self.player.request((self.video, replace(self.video, key="next")), self.video.key)
        wait_for_signal(self.player.trackChanged)
        self.engine.report("paused")
        changes = QSignalSpy(self.player.lockedChanged)
        blocked = QSignalSpy(self.player.manualChangeBlocked)
        self.service.set_automation_locked(True)
        self.service.set_automation_locked(True)
        self.assertTrue(self.player.locked)
        self.assertFalse(self.commands.execute("next"))
        self.player.skip(1)
        self.player.toggle(1)
        self.player.seek(500)
        self.player.request((self.video,), self.video.key)
        self.assertFalse(self.player.selecting)
        self.assertEqual(blocked.count(), 0)
        self.assertEqual(len(self.engine.commands), 1)
        self.engine.report("ended")
        self.assertEqual(self.player.index, 1)
        self.assertTrue(self.player.locked)
        self.service.set_automation_locked(False)
        self.assertEqual(changes.count(), 2)
        self.assertTrue(self.commands.execute("previous"))

    def configure(self, *, paused: bool = False, announce: bool = True, loop: bool = False):
        self.settings.setAnnounceSongs(announce)
        self.settings.setStartVideosPaused(paused)
        self.settings.setPlaybackProtection(False)
        self.settings.setLoop(loop)

    def sample(self, state: str, position: int, duration: int):
        self.engine.stateChanged.emit(
            dict(
                epoch=self.service.epoch,
                state=state,
                position=position,
                duration=duration,
                videoWidth=640,
                videoHeight=360,
                error="",
                audioSilent=False,
            )
        )

    def test_video_policy_is_scoped_to_the_initial_selection_and_trim(self):
        song = replace(self.video, song=True)
        self.configure(paused=True)
        for track in (
            self.video,
            replace(song, duration=5000),
            replace(song, start_trim_ticks=1),
            replace(song, end_trim_ticks=1),
        ):
            with self.subTest(track=track):
                command = self.open(track)
                self.assertTrue(command["startPaused"])
                self.assertEqual(command["volume"], self.player.volume)
        for duration in (0, 5001):
            command = self.open(replace(song, duration=duration))
            self.assertFalse(command["startPaused"])
            self.assertEqual(command["volume"], 0)
        self.configure(paused=True, announce=False)
        self.assertTrue(self.open(song)["startPaused"])
        self.configure(paused=True)
        self.service.video_hold_required = lambda: True
        audio = replace(song, media_type="audio", path="song.mp3")
        self.assertFalse(self.open(audio)["startPaused"])
        self.assertFalse(self.service.resolve_video_hold(self.service.epoch, True))
        self.assertTrue(self.open(audio, paused=True)["startPaused"])

    def test_share_wait_releases_once_in_either_order_and_respects_pause(self):
        self.service.video_hold_required = lambda: True
        for early in (True, False):
            for success, profile, explicit in (
                (True, False, False),
                (False, False, False),
                (True, True, False),
                (True, False, True),
            ):
                with self.subTest(early=early, success=success, profile=profile, explicit=explicit):
                    self.configure(paused=profile)
                    self.assertTrue(self.open(self.video, paused=explicit)["startPaused"])
                    epoch = self.service.epoch
                    before = len(self.engine.commands)
                    if not early:
                        self.engine.report("paused")
                    self.assertFalse(self.commands.execute("toggle"))
                    self.player.toggle(0)
                    self.player.seek(100)
                    self.assertTrue(self.service.resolve_video_hold(epoch, success))
                    self.assertFalse(self.service.resolve_video_hold(epoch, not success))
                    if early:
                        self.engine.report("buffering")
                        self.assertEqual(len(self.engine.commands), before)
                        self.engine.report("paused")
                    self.engine.report("paused")
                    actions = [c["action"] for c in self.engine.commands[before:]]
                    self.assertEqual(actions, ["play"] if success and not (profile or explicit) else [])
                    self.assertTrue(self.commands.can_execute("toggle"))

    def test_replaced_stopped_or_failed_holds_never_restart(self):
        self.service.video_hold_required = lambda: True
        self.open(self.video)
        first = self.service.epoch
        self.open(self.video)
        self.assertFalse(self.service.resolve_video_hold(first, True))
        self.player.stop()
        self.assertFalse(self.service.resolve_video_hold(self.service.epoch, True))
        self.open(self.video)
        self.engine.report("error")
        self.assertFalse(self.service.resolve_video_hold(self.service.epoch, True))
        self.open(self.video)
        self.assertTrue(self.service.resolve_video_hold(self.service.epoch, True))
        self.player.closeSession()
        self.engine.report("paused")
        self.assertEqual(self.engine.commands[-1]["action"], "stop")

    def test_announcement_gates_by_position_and_restores_the_latest_operator_volume(self):
        self.configure(paused=True)
        self.open(replace(self.video, song=True))
        self.engine.report("playing", position=3499)
        self.assertFalse(self.player.audio.expected)
        self.assertFalse(self.player.silent)
        self.assertFalse(self.commands.execute("toggle"))
        self.player.seek(500)
        self.assertEqual(len(self.engine.commands), 1)
        self.commands.adjustVolume(0.72)
        self.assertEqual(self.engine.commands[-1]["volume"], 0)
        self.engine.report("playing", position=3500)
        self.engine.report("playing", position=3550)
        self.engine.report("paused", position=3550)
        self.player.seek(500)
        self.assertEqual([c["action"] for c in self.engine.commands].count("pause"), 1)
        self.assertEqual(self.engine.commands[-1]["action"], "pause")
        self.assertTrue(self.commands.execute("toggle"))
        seek, volume, play = self.engine.commands[-3:]
        self.assertEqual((seek["action"], seek["position"]), ("seek", 0))
        self.assertEqual(volume["volume"], 0.72)
        self.assertEqual(play["action"], "play")
        self.engine.report("playing")
        self.assertTrue(self.player.audio.expected)
        self.player.seek(500)
        self.assertEqual(self.engine.commands[-1]["position"], 500)

    def test_announcement_after_share_including_failure_and_explicit_pause(self):
        self.configure(paused=True)
        self.service.video_hold_required = lambda: True
        for success in (True, False):
            for explicit in (True, False):
                with self.subTest(success=success, explicit=explicit):
                    song = replace(self.video, song=True)
                    self.assertTrue(self.open(song, paused=explicit)["startPaused"])
                    self.engine.report("paused")
                    self.assertTrue(self.service.resolve_video_hold(self.service.epoch, success))
                    if explicit:
                        self.assertEqual(self.engine.commands[-1]["action"], "open")
                        self.assertTrue(self.commands.execute("toggle"))
                    self.assertEqual(self.engine.commands[-1]["action"], "play")
                    self.assertFalse(self.commands.execute("toggle"))
                    self.engine.report("playing", position=4000)
                    self.assertEqual(self.engine.commands[-1]["action"], "pause")

    def test_short_duration_received_before_or_after_release_uses_regular_video_policy(self):
        self.service.video_hold_required = lambda: True
        for success, profile in ((True, False), (True, True), (False, False)):
            for early in (True, False):
                with self.subTest(success=success, profile=profile, early=early):
                    self.configure(paused=profile)
                    self.open(replace(self.video, song=True, duration=0))
                    self.sample("paused", 0, 2000 if early else 0)
                    self.service.resolve_video_hold(self.service.epoch, success)
                    autoplay = success and not profile
                    if early:
                        self.assertEqual(self.engine.commands[-1]["action"], "play" if autoplay else "volume")
                    else:
                        self.sample("playing", 100, 2000)
                        self.assertEqual(self.engine.commands[-2]["position"], 0)
                        if not autoplay:
                            self.assertEqual(self.engine.commands[-3]["action"], "pause")
                    volume = next(c for c in reversed(self.engine.commands) if c["action"] == "volume")
                    self.assertEqual(volume["volume"], self.player.volume)
                    self.assertTrue(self.commands.can_execute("toggle"))

    def test_ended_lead_in_waits_for_audible_replay_before_advancing_or_looping(self):
        for loop in (True, False):
            self.configure(paused=True, loop=loop)
            song = replace(self.video, duration=0, song=True)
            self.open(song)
            epoch = self.service.epoch
            self.sample("ended", 0, 2000)
            self.assertEqual(self.service.epoch, epoch)
            self.assertTrue(self.player.hasSession)
            self.assertFalse(self.player.playing)
            self.assertTrue(self.commands.execute("toggle"))
            self.assertGreater(self.service.epoch, epoch)
            self.assertEqual(self.engine.commands[-1]["volume"], self.player.volume)
            self.assertFalse(self.engine.commands[-1]["startPaused"])
            self.engine.report("ended")
            self.assertEqual(self.player.hasSession, loop)
            if loop:
                self.assertFalse(self.engine.commands[-1]["startPaused"])
                self.assertEqual(self.engine.commands[-1]["volume"], self.player.volume)

    def test_manual_navigation_and_auto_advance_do_not_repeat_the_lead_in(self):
        self.configure(paused=True)
        song = replace(self.video, song=True)
        other = replace(song, key="other")
        self.open(song, other)
        self.commands.execute("mute")
        self.player.skip(1)
        self.assertTrue(self.engine.commands[-1]["startPaused"])
        self.assertEqual(self.engine.commands[-1]["volume"], 0)
        self.commands.execute("mute")
        self.player.toggle(0)
        self.assertTrue(self.engine.commands[-1]["startPaused"])
        self.engine.report("ended")
        self.assertEqual(self.player.index, 1)
        self.assertTrue(self.engine.commands[-1]["startPaused"])
        self.assertEqual(self.engine.commands[-1]["volume"], self.player.volume)

    def test_held_video_does_not_claim_audio_while_opening_or_buffering(self):
        self.configure()
        self.open(self.video)
        self.engine.report("playing")
        self.assertTrue(self.player.audio.expected)
        self.service.video_hold_required = lambda: True
        self.open(self.video)
        self.assertFalse(self.player.audio.expected)
        self.engine.report("buffering")
        self.assertFalse(self.player.audio.expected)
        self.assertFalse(self.service.playing)
        self.service.resolve_video_hold(self.service.epoch, True)
        self.engine.report("paused")
        self.engine.report("playing")
        self.assertTrue(self.player.audio.expected)

    def test_late_short_duration_does_not_override_explicit_play(self):
        self.configure(paused=True)
        song = replace(self.video, duration=0, song=True)
        self.open(song, paused=True)
        self.sample("paused", 0, 0)
        self.assertTrue(self.commands.execute("toggle"))
        self.sample("playing", 0, 2500)
        self.assertEqual([c["action"] for c in self.engine.commands], ["open", "play", "volume"])
        self.assertEqual(self.engine.commands[-1]["volume"], self.player.volume)
        self.assertTrue(self.player.audio.expected)
        self.assertTrue(self.commands.can_execute("toggle"))
