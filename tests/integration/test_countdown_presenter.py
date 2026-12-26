from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, current_thread, main_thread
from typing import cast
from unittest import TestCase
from unittest.mock import patch

from PySide6.QtCore import QObject, QUrl, Signal
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter

from solin.core.media.assets.service import MediaAssetService
from solin.features.meetings.model import Meeting, Schedule
from solin.features.meetings.weeks import MeetingWeeks
from solin.features.monitors.presenter import Monitors
from solin.features.playback.presenter import Playback
from solin.features.profiles.model import ProfileData
from solin.features.profiles.preferences import Preferences
from solin.features.profiles.repository import ProfileRepository
from solin.features.timer.commands import Run
from solin.features.timer.countdown_presenter import CountdownPresenter
from solin.features.timer.countdown_render import render
from solin.features.timer.operations import TimerRequest, TimerResult
from solin.features.timer.service import Timers
from solin.features.yeartext.painting import BADGE_ROW, footer_layout, paint
from solin.features.yeartext.presenter import YearText
from tests.support.playback import Transport, simulate_playback, tracks
from tests.support.qml import require_type
from tests.support.qt import owned
from tests.support.signals import wait_until


class Preview(QObject):
    previewChanged = Signal()
    preview = QUrl()
    footer_layout = BADGE_ROW

    def publish(self, path: Path, image: QImage) -> None:
        if not image.save(str(path)):
            raise OSError(path)
        self.preview = QUrl.fromLocalFile(str(path))
        self.footer_layout = footer_layout(image)
        self.previewChanged.emit()


class CountdownProjectionTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        simulate_playback(self)
        self.root = owned(self, QObject())
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.store = ProfileRepository(self.directory / "profiles.db")
        self.addCleanup(self.store.close)
        data = ProfileData(schedule=Schedule(Meeting(1, "19:30")))
        self.key = self.store.create("Test", data)
        self.preferences = Preferences(data, self.root)
        self.now = datetime(2026, 6, 8, 19, 25).timestamp()
        self.requests: list[TimerRequest] = []
        self.year = Preview(self.root)
        self.monitors = Monitors(self.preferences, self.root)
        assets = MediaAssetService(None)
        self.addCleanup(assets.close)
        self.player = Playback(self.preferences, self.root, assets)
        self.addCleanup(self.player.wait_for_shutdown)
        self.transport = require_type(self.player.findChild(Transport), Transport)
        self.frames: list[QImage] = []
        self.transport.frameSubmitted.connect(lambda _, image: self.frames.append(image))
        self.open()
        self.commit()

    def open(self):
        self.timers = Timers(
            self.key,
            self.preferences,
            MeetingWeeks(self.root),
            self.requests.append,
            self.root,
            now=lambda: self.now,
        )
        self.addCleanup(self.timers.shutdown)
        self.panel = CountdownPresenter(
            self.timers, self.player, self.monitors, cast(YearText, self.year), self.root
        )
        self.addCleanup(self.panel.shutdown)
        self.assertTrue(self.timers.load())

    def commit(self):
        result = self.store.timer(self.requests.pop())
        self.assertFalse(result.error)
        self.timers.completed(result)

    def drain(self):
        self.assertTrue(wait_until(self.panel.activityChanged, lambda: not self.panel.running))

    def test_protection_blocks_manual_projection_and_retires_an_unpublished_run(self):
        self.player.request(tracks(1), "0")
        self.assertTrue(wait_until(self.player.trackChanged, lambda: bool(self.player.timed)))
        epoch = self.player.epoch
        blocked = []
        self.player.manualChangeBlocked.connect(lambda: blocked.append(True))
        self.transport.report("playing")
        self.assertFalse(self.panel.property("model")["canStart"])
        self.panel.startDuration(60)
        self.assertEqual(len(blocked), 1)
        self.assertFalse(self.panel.property("model")["active"])
        self.assertFalse(self.panel.property("model")["error"])
        self.transport.report("paused")
        self.panel.startDuration(60)
        self.assertTrue(self.panel.running)
        self.transport.report("playing")
        self.drain()
        self.assertFalse(self.panel.property("model")["active"])
        self.assertEqual(self.player.epoch, epoch)
        self.preferences.setPlaybackProtection(False)
        self.assertTrue(self.panel.property("model")["canStart"])
        self.assertFalse(self.panel.property("model")["active"])
        self.panel.startToTime(19, 30)
        self.drain()
        self.assertEqual(self.player.property("current")["mediaType"], "timer")

    def test_saved_automation_requires_a_loaded_profile_and_attached_healthy_media_target(self):
        self.panel.configure(False, True, 600)
        self.commit()
        self.panel.close()
        self.timers.close()
        self.open()
        self.monitors.setWindowed(True)
        self.player.output("windowed", "fake", 800, 600)
        self.assertFalse(self.panel.running)
        self.monitors.reportFailure("windowed", True)
        self.commit()
        self.assertFalse(self.panel.property("model")["active"])
        self.monitors.reportFailure("windowed", False)
        self.drain()
        self.assertTrue(self.panel.property("model")["automatic"])
        self.assertEqual(self.player.property("current")["mediaType"], "timer")
        self.player.closeSession()
        self.timers.refresh()
        self.assertFalse(self.panel.property("model")["active"])
        self.assertFalse(self.panel.running)

    def test_displacement_during_first_paint_retries_when_idle_and_never_closes_the_replacement(self):
        self.monitors.setWindowed(True)
        self.player.output("windowed", "fake", 800, 600)
        self.panel.configure(False, True, 600)
        self.commit()
        self.assertTrue(self.panel.running)
        other = QImage(4, 4, QImage.Format.Format_RGB32)
        other.fill(0)
        self.player.present("Test", other, source="browser")
        self.drain()
        self.assertEqual(self.frames, [other])
        self.player.closeSession()
        self.drain()
        self.assertEqual(self.player.property("current")["mediaType"], "timer")
        self.player.present("Second", other, source="browser")
        self.panel.close()
        self.assertEqual(self.player.property("current")["mediaType"], "browser")

    def test_lead_edit_keeps_the_active_dial_and_its_displayed_start_in_sync(self):
        self.monitors.setWindowed(True)
        self.player.output("windowed", "fake", 800, 600)
        self.panel.configure(False, True, 600)
        self.commit()
        self.drain()
        initial = self.panel.property("model")
        self.panel.configure(False, True, 900)
        self.commit()
        current = self.panel.property("model")
        self.assertEqual(current["leadSeconds"], 900)
        self.assertEqual(current["trigger"], initial["target"].addSecs(-600))
        self.assertEqual(current["fraction"], 0.5)

    def test_browser_displacement_resumes_the_dial_relative_to_the_scheduled_start(self):
        self.monitors.setWindowed(True)
        self.player.output("windowed", "fake", 800, 600)
        self.panel.configure(False, True, 600)
        self.commit()
        self.drain()
        initial = self.panel.property("model")
        self.assertEqual(initial["total"], 600)
        self.assertEqual(initial["fraction"], 0.5)
        first_epoch = self.player.epoch

        other = QImage(4, 4, QImage.Format.Format_RGB32)
        other.fill(0)
        self.player.present("Browser", other, source="browser")
        self.now += 150
        self.player.closeSession()
        self.drain()

        resumed = self.panel.property("model")
        self.assertTrue(resumed["automatic"])
        self.assertNotEqual(self.player.epoch, first_epoch)
        self.assertEqual(resumed["remaining"], 150)
        self.assertEqual(resumed["total"], initial["total"])
        self.assertEqual(resumed["fraction"], 0.25)

    def test_restart_refreshes_title_and_reuses_only_the_new_epoch_for_ticks(self):
        self.panel.startToTime(19, 30)
        self.drain()
        first = self.player.epoch
        self.panel.startDuration(12)
        self.drain()
        self.assertNotEqual(self.player.epoch, first)
        self.assertEqual(self.player.property("current")["title"], "19:25:12")
        second = self.player.epoch
        self.now += 2
        self.timers.refresh()
        self.drain()
        self.assertEqual(self.player.epoch, second)
        self.assertEqual(len(self.frames), 3)
        self.assertNotEqual(self.frames[-1], self.frames[-2])
        self.transport.report("error")
        self.assertFalse(self.player.hasSession)
        self.assertFalse(self.panel.property("model")["active"])
        self.assertTrue(self.panel.property("model")["error"])

    def test_annual_frame_arriving_late_and_part_timer_survive_preference_change(self):
        plan = self.timers.plan
        assert plan
        self.assertTrue(self.timers.execute(Run("start", next(plan.parts()).id)))
        self.commit()
        self.panel.configure(True, False, 301)
        self.commit()
        self.panel.startDuration(60)
        self.drain()
        epoch = self.player.epoch
        self.panel.configure(False, False, 301)
        self.commit()
        path = self.directory / "annual.png"
        image = QImage(1920, 1080, QImage.Format.Format_ARGB32)
        image.fill(0xFF000000)
        image.setPixel(800, 500, 0xFFFFFFFF)
        self.year.publish(path, image)
        self.drain()
        self.assertEqual(self.player.epoch, epoch)
        self.assertEqual(self.frames[-1].pixel(800, 500), image.pixel(800, 500))
        self.assertNotEqual(self.frames[-1], image)
        self.assertTrue(self.panel.property("model")["activeAnnual"])
        self.panel.stop()
        sample = self.timers.parts.sample()
        self.assertTrue(sample and sample.timer.active)

    def test_stop_preserves_pending_operator_selection(self):
        self.panel.startDuration(60)
        self.drain()
        self.player.request(tracks(1), "0")
        self.panel.stop()
        self.assertTrue(wait_until(self.player.trackChanged, lambda: bool(self.player.timed)))

    def test_close_discards_worker_and_coalesces_obsolete_ticks(self):
        gate = Event()
        drawn = []

        def blocked(job, cached, stop):
            drawn.append((job.frame.remaining, current_thread()))
            gate.wait(3)
            return render(job, cached, stop)

        with patch("solin.features.timer.countdown_output.render", blocked):
            self.panel.startDuration(60)
            for _ in range(5):
                self.now += 1
                self.timers.refresh()
            gate.set()
            self.drain()
            self.assertEqual([remaining for remaining, _ in drawn], [60, 55])
            self.assertTrue(all(thread is not main_thread() for _, thread in drawn))
            self.assertEqual(len(self.frames), 1)
            self.panel.startDuration(30)
            self.panel.close()
            self.drain()
            self.assertFalse(self.player.hasSession)
            self.assertEqual(len(self.frames), 1)

    def test_pending_selection_and_frozen_profile_block_automation(self):
        self.panel.freeze(True)
        self.monitors.setWindowed(True)
        self.player.output("windowed", "fake", 800, 600)
        self.panel.startDuration(90)
        self.assertFalse(self.panel.running)
        self.panel.freeze(False)
        self.player.request(tracks(2), "1")
        self.panel.configure(False, True, 600)
        self.commit()
        self.assertFalse(self.panel.running)
        self.assertTrue(wait_until(self.player.trackChanged, lambda: bool(self.player.timed)))
        self.player.stop()
        self.timers.refresh()
        self.assertFalse(self.panel.running)
        self.assertTrue(self.player.hasSession)
        self.panel.freeze(True)
        self.player.closeSession()
        self.assertFalse(self.panel.running)
        self.panel.freeze(False)
        self.drain()
        self.assertTrue(self.panel.property("model")["automatic"])

    def test_reentrant_player_replacement_does_not_transfer_epoch_ownership(self):
        other = QImage(4, 4, QImage.Format.Format_RGB32)
        other.fill(0)

        def replace_timer():
            if self.player.property("current")["mediaType"] == "timer":
                self.player.present("Other", other, source="browser")

        self.player.trackChanged.connect(replace_timer)
        self.panel.startDuration(60)
        self.drain()
        self.panel.stop()
        self.assertFalse(self.panel.property("model")["active"])
        self.assertEqual(self.player.property("current")["mediaType"], "browser")

    def test_loss_of_last_eligible_output_before_first_frame_prevents_publication(self):
        self.monitors.setWindowed(True)
        self.player.output("unassigned", "other", 640, 480)
        self.panel.configure(False, True, 600)
        self.commit()
        self.assertFalse(self.panel.running)
        self.player.output("windowed", "fake", 800, 600)
        self.assertTrue(self.panel.running)
        self.player.detachOutput("windowed")
        self.drain()
        self.assertFalse(self.player.hasSession)
        self.now += 300
        self.player.output("windowed", "fake", 800, 600)
        self.drain()
        self.assertFalse(self.player.hasSession)

    def test_failed_automation_write_never_arms_projection_and_can_be_retried(self):
        self.monitors.setWindowed(True)
        self.player.output("windowed", "fake", 800, 600)
        self.panel.configure(True, True, 500)
        self.timers.completed(TimerResult(self.requests.pop(), error="storage"))
        self.assertFalse(self.panel.running)
        self.assertFalse(self.panel.property("model")["enabled"])
        self.assertTrue(self.panel.property("model")["error"])
        self.panel.configure(True, True, 500)
        self.commit()
        self.drain()
        self.assertTrue(self.player.hasSession)
        self.assertFalse(self.panel.property("model")["error"])

    def test_annual_preview_keeps_its_geometry_across_start_and_stop(self):
        self.panel.configure(True, False, 600)
        self.commit()

        def geometry():
            model = self.panel.property("model")
            return model["artworkScale"], model["footerCenter"]

        for lines in (2, 8):
            with self.subTest(lines=lines):
                image = paint("Line\n" * lines, "Reference", "E", "")
                path = self.directory / f"quote-{lines}.png"
                self.year.publish(path, image)
                self.drain()
                before = geometry()
                self.assertFalse(self.player.hasSession)
                self.panel.startDuration(180)
                self.drain()
                active = geometry()
                self.panel.stop()
                self.drain()
                self.assertEqual(before, active)
                self.assertEqual(geometry(), active)
                self.assertEqual(active[0] == 1, lines == 2)

    def test_countdown_minutes_stay_fixed_when_seconds_change(self):
        image = QImage(1920, 1080, QImage.Format.Format_ARGB32)
        image.fill(0xFF000000)
        self.year.publish(self.directory / "annual.png", image)
        for annual in (False, True):
            with self.subTest(annual=annual):
                if annual:
                    self.panel.configure(True, False, 600)
                    self.commit()
                self.panel.startDuration(188)
                self.drain()
                before = self.frames[-1]
                self.now += 1
                self.timers.refresh()
                self.drain()
                after = self.frames[-1]
                self.panel.stop()
                self.assertNotEqual(before, after)
                # Compare the minutes only, excluding the moving arc and progress bar.
                w, h = before.width(), before.height()
                center = int(h * 0.805) if annual else h // 2
                size = h // 8 if annual else h // 4
                area = (w // 2 - size, center - size // 2, size, size)
                self.assertEqual(before.copy(*area), after.copy(*area))

    def test_annual_bar_tracks_the_same_remaining_fraction_as_the_panel(self):
        image = QImage(1920, 1080, QImage.Format.Format_ARGB32)
        image.fill(0xFF000000)
        path = self.directory / "annual.png"
        self.year.publish(path, image)
        self.panel.configure(True, False, 600)
        self.commit()

        # Hold the digits at one minute so only the progress bar changes.
        self.panel.startDuration(60)
        self.drain()
        full = self.frames[-1]
        for duration in (120, 240):
            self.panel.startDuration(duration)
            self.now += duration - 60
            self.timers.refresh()
            self.drain()
            model = self.panel.property("model")
            self.assertEqual(model["remaining"], 60)
            frame = self.frames[-1]
            # The dimmed part of the track grows from the right edge towards the left.
            footer = range(int(frame.height() * 0.72), frame.height())
            right = frame.width() // 2 + 3
            changed = [y for y in footer if frame.pixel(right, y) != full.pixel(right, y)]
            self.assertTrue(changed)
            row = changed[len(changed) // 2]
            track = [x for x in range(frame.width()) if full.pixelColor(x, row).lightness() > 0]
            lit = sum(frame.pixel(x, row) == full.pixel(x, row) for x in track)
            self.assertAlmostEqual(lit / len(track), model["fraction"], delta=0.02)

    def test_long_annual_text_clears_the_final_blink_area(self):
        image = QImage(1920, 1080, QImage.Format.Format_ARGB32)
        image.fill(0xFF000000)
        # Simulate a final line covering the normal countdown footer.
        with QPainter(image) as painter:
            painter.fillRect(940, 845, 40, 35, QColor("lime"))
        path = self.directory / "long.png"
        self.year.publish(path, image)
        self.panel.configure(True, False, 600)
        self.commit()
        elapsed = 0
        self.timers.countdown.monotonic_ns = lambda: elapsed
        self.panel.startDuration(10)
        self.drain()
        line = [y for y in range(image.height()) if self.frames[-1].pixel(960, y) == image.pixel(960, 850)]
        self.assertTrue(line)
        self.assertLess(max(line), 845)

        self.now += 10
        self.timers.refresh()
        self.drain()
        first_zero = self.frames[-1]
        elapsed = 400_000_000
        self.timers.refresh()
        self.drain()
        self.assertNotEqual(self.frames[-1], first_zero)
        elapsed = 5_000_000_000
        self.timers.refresh()
        self.assertFalse(self.player.hasSession)
