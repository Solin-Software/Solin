"""Profile commands work without a workspace, window or QML engine."""

import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QGuiApplication, QImage
from PySide6.QtQuick import QQuickItem

from solin.core.jw.language_catalog import LanguageCatalog
from solin.features.browser.presenter import Browser
from solin.features.profiles.model import ProfileData
from solin.features.profiles.repository import ProfileRepository
from solin.features.profiles.session import ProfileSession
from solin.features.profiles.worker import StorageWorker
from tests.support.playback import Transport, simulate_playback, start_playback, tracks
from tests.support.qml import require_type
from tests.support.qt import owned
from tests.support.signals import wait_for_signal


class MediaCommandTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        simulate_playback(self)
        database = Path(self.enterContext(TemporaryDirectory())) / "profiles.db"
        with closing(ProfileRepository(database)) as store:
            profile = store.create("Test")
        self.owner = owned(self, QObject())
        worker = StorageWorker(database, self.owner)
        worker.start()
        self.addCleanup(worker.finish)
        languages = LanguageCatalog(worker.database.parent / "cache", self.owner)
        self.addCleanup(languages.tasks.shutdown)
        self.session = ProfileSession(profile, ProfileData(), worker, self.owner, languages)
        self.addCleanup(self.session.shutdown)
        self.player = self.session.player
        self.transport = require_type(self.player.findChild(Transport), Transport)
        self.execute = self.session.commands.execute

    def test_protection_updates_admission_without_replacing_the_track(self):
        start_playback(self.player, 2)
        self.transport.report("playing")
        self.assertFalse(self.execute("next"))
        self.assertFalse(self.execute("previous"))
        self.assertTrue(self.execute("toggle"))
        self.assertEqual(self.transport.commands[-1]["action"], "pause")
        self.assertTrue(self.execute("up"))
        self.assertTrue(self.execute("mute"))
        self.session.settings.setPlaybackProtection(False)
        self.assertTrue(self.execute("next"))
        self.assertEqual(self.player.index, 1)
        self.transport.report("playing")
        self.session.settings.setPlaybackProtection(True)
        self.assertFalse(self.execute("previous"))
        self.assertTrue(self.execute("stop"))
        self.assertTrue(self.execute("previous"))

    def test_audio_monitor_is_shared_and_only_publishes_effective_changes(self):
        self.session.settings.setPlaybackProtection(False)
        audio = self.player.audio
        changes = []
        audio.expectedChanged.connect(changes.append)
        a, b = object(), object()
        start_playback(self.player, 2)
        self.assertFalse(self.transport.commands[-1]["monitorAudio"])
        audio.monitor(a, True)
        audio.monitor(a, True)
        audio.monitor(b, True)
        audio.monitor(a, False)
        self.assertEqual([m["action"] for m in self.transport.commands], ["open", "monitor_audio"])
        self.transport.report("playing")
        self.transport.report("playing", position=10)
        self.player.skip(1)
        self.assertTrue(self.transport.commands[-1]["monitorAudio"])
        self.transport.report("playing", epoch=self.transport.epoch - 1, silent=True)
        self.transport.report("buffering")
        self.assertEqual(changes, [True])
        self.transport.report("playing", silent=True)
        self.assertTrue(audio.source_silent)
        self.player.toggle_mute()
        self.transport.report("playing")
        self.assertFalse(audio.source_silent)
        self.assertEqual(changes, [True, False])
        self.player.toggle_mute()
        self.transport.report("paused")
        self.transport.report("playing")
        self.player.present("Page", QImage(4, 4, QImage.Format.Format_RGB32), source="browser")
        self.assertEqual(changes, [True, False, True, False, True, False])
        audio.monitor(b, False)
        self.assertFalse(audio.monitored)

    def test_transport_uses_the_current_queue_and_rechecks_availability(self):
        for key in ("toggle", "previous", "next", "stop", "unknown"):
            self.assertFalse(self.execute(key))
        start_playback(self.player, 2)
        self.assertTrue(self.execute("toggle"))
        self.assertEqual(self.transport.commands[-1]["action"], "pause")
        self.assertTrue(self.execute("previous"))
        self.assertEqual(self.player.index, 1)
        self.assertTrue(self.execute("next"))
        self.assertEqual(self.player.index, 0)
        self.assertTrue(self.execute("stop"))
        self.assertTrue(self.player.hasSession)
        self.assertTrue(self.execute("toggle"))
        self.assertEqual(self.transport.commands[-1]["action"], "open")
        frame = QImage(4, 4, QImage.Format.Format_RGB32)
        self.player.present("Page", frame, source="browser")
        for key in ("toggle", "previous", "next", "up", "mute", "down"):
            self.assertFalse(self.execute(key))
        self.assertTrue(self.execute("stop"))
        self.assertFalse(self.player.hasSession)

    def test_stop_cancels_selection_before_the_first_track_is_published(self):
        self.player.request(tracks(1), "0")
        self.assertTrue(self.execute("stop"))
        while self.player.running:
            wait_for_signal(self.player.activityChanged)
        self.assertFalse(self.transport.commands)

    def browser_output(self):
        class Output(QObject):
            frameChanged = Signal(QImage)

        output = Output(self.owner)
        with patch("solin.features.browser.presenter.SideViewFrameOutput", return_value=output):
            return require_type(self.session.browser, Browser), output

    def test_protection_rejects_cast_and_releases_a_pending_capture_on_first_frame(self):
        browser, output = self.browser_output()
        source = QQuickItem()
        start_playback(self.player)
        epoch = self.player.epoch
        self.transport.report("playing")
        browser.cast("tab", source, "Page")
        self.assertFalse(browser.pinned)
        self.transport.report("paused")
        browser.cast("tab", source, "Page")
        self.assertTrue(browser.pinned)
        self.transport.report("playing")
        frame = QImage(4, 4, QImage.Format.Format_RGB32)
        output.frameChanged.emit(frame)
        self.assertFalse(browser.pinned)
        self.transport.report("paused")
        output.frameChanged.emit(frame)
        self.assertEqual(self.player.epoch, epoch)
        browser.cast("tab", source, "Page")
        output.frameChanged.emit(frame)
        self.assertEqual(self.player.property("current")["mediaType"], "browser")
        browser.cast("tab", source, "Page")
        self.assertFalse(self.player.hasSession)

    def test_stop_from_pin_observer_does_not_reactivate_browser_capture(self):
        browser, output = self.browser_output()
        source = QQuickItem()
        browser.pinChanged.connect(browser.stop)
        browser.cast("tab", source, "Page")
        self.assertFalse(browser.pinned)
        self.assertFalse(output.property("active"))

    def test_stop_prevents_a_late_first_browser_frame_from_opening_playback(self):
        browser, output = self.browser_output()
        source = QQuickItem()
        browser.cast("tab", source, "Page")
        self.assertTrue(self.execute("stop"))
        self.assertFalse(browser.pinned)
        output.frameChanged.emit(QImage(4, 4, QImage.Format.Format_RGB32))
        self.assertFalse(self.player.hasSession)
        self.assertFalse(self.transport.commands)

    def test_mute_survives_navigation_and_volume_edits_restore_sound(self):
        self.assertTrue(self.session.commands.adjustVolume(0.5))
        self.assertTrue(self.execute("mute"))
        start_playback(self.player, 2)
        self.assertEqual(self.transport.commands[-1]["volume"], 0)
        self.execute("next")
        self.assertEqual(self.transport.commands[-1]["volume"], 0)
        original = self.session.settings.data.options.volume
        self.assertTrue(self.execute("up"))
        self.assertAlmostEqual(self.transport.commands[-1]["volume"], original + 0.05)
        self.assertTrue(self.execute("down"))
        self.assertAlmostEqual(self.transport.commands[-1]["volume"], original)
        self.session.commands.adjustVolume(0.125)
        self.session.commands.adjustVolume(-1)
        self.assertTrue(self.execute("mute"))
        self.assertEqual(self.transport.commands[-1]["volume"], 0.13)
        self.session.commands.adjustVolume(2)
        self.execute("mute")
        self.execute("up")
        self.assertEqual(self.transport.commands[-1]["volume"], 1)

    def test_frozen_and_retired_sessions_reject_commands(self):
        start_playback(self.player)
        for invalid in (float("nan"), float("inf"), float("-inf")):
            self.assertFalse(self.session.commands.adjustVolume(invalid))
        self.session.freeze(True)
        self.assertFalse(self.session.commands.adjustVolume(0))
        self.assertFalse(self.execute("mute"))
        self.assertFalse(self.execute("stop"))
        self.session.freeze(False)
        self.assertTrue(self.execute("mute"))
        self.session.retire()
        self.assertFalse(self.execute("up"))
