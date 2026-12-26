"""The same command path as a live profile, with deterministic time and disposable SQLite."""

import sqlite3
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PySide6.QtCore import QObject
from PySide6.QtGui import QGuiApplication

from solin.features.meetings.weeks import MeetingWeeks
from solin.features.profiles.controller import ProfileController
from solin.features.profiles.model import ProfileData
from solin.features.profiles.preferences import Preferences
from solin.features.profiles.repository import ProfileRepository
from solin.features.profiles.session import ProfileSession
from solin.features.profiles.worker import StorageWorker
from solin.features.timer import commands as cmd
from solin.features.timer.application import DetectedMeetingPart
from solin.features.timer.countdown_policy import (
    CountdownRun,
    CountdownSettings,
    CountdownStatus,
    DestinationState,
)
from solin.features.timer.models import MediaCountdownPresentation, MeetingType, PartState, Section
from solin.features.timer.pacing_models import PacingMode
from solin.features.timer.service import Timers
from solin.features.timer.snapshots import Plan
from solin.features.timer.workbook import WorkbookLookup
from tests.support.playback import simulate_playback
from tests.support.qt import owned
from tests.support.signals import wait_until


class Time:
    def __init__(self):
        self.now = datetime(2026, 12, 16, 19, 0).timestamp()

    def __call__(self) -> float:
        return self.now


class TimerServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        self.root = owned(self, QObject())
        self.time = Time()
        self.path = Path(self.enterContext(TemporaryDirectory())) / "profiles.db"
        with closing(ProfileRepository(self.path)) as store:
            self.a, self.b = store.create("A"), store.create("B")
        self.worker = StorageWorker(self.path, self.root)
        self.worker.start()
        self.addCleanup(self.worker.finish)
        self.preferences = Preferences(ProfileData(), self.root)
        self.weeks = MeetingWeeks(self.root)
        self.service = self.open(self.a)
        self.first, self.second, *_ = self.plan.parts()

    def open(self, profile: str) -> Timers:
        service = Timers(
            profile, self.preferences, self.weeks, self.worker.submit_timer, self.root, now=self.time
        )
        self.addCleanup(service.shutdown)
        self.worker.timerCompleted.connect(service.completed)
        self.assertTrue(service.load())
        self.wait(service)
        return service

    def wait(self, service: Timers, error: str = ""):
        self.assertTrue(wait_until(service.saved, lambda: not service.busy))
        self.assertEqual(service.error, error)

    @property
    def plan(self) -> Plan:
        plan = self.service.plan
        assert plan
        return plan

    @property
    def sample(self):
        reading = self.service.parts.sample()
        assert reading
        return reading.timer

    def send(self, command: cmd.Command, *, error: str = "") -> None:
        self.assertTrue(self.service.execute(command))
        self.wait(self.service, error)

    def test_execution_survives_sleep_and_reopening_without_persisting_ticks(self):
        self.send(cmd.Run("start", self.first.id))
        clock = self.service.parts
        self.assertFalse(clock.scheduled)
        clock.set_demand("operator", True)
        clock.set_demand("speaker", True)
        revision = self.plan.revision
        self.time.now += 100
        clock.refresh()
        self.assertTrue(self.sample.overrun)
        self.assertEqual(self.sample.elapsed_seconds, 100)
        clock.set_demand("operator", False)
        self.assertTrue(clock.scheduled)
        clock.set_demand("speaker", False)
        self.assertFalse(clock.scheduled)
        self.service.close()
        self.time.now += 7
        self.service = self.open(self.a)
        self.assertEqual(self.plan.revision, revision)
        self.assertEqual(self.sample.elapsed_seconds, 107)
        self.send(cmd.Run("adjust", self.first.id, -10))
        self.send(cmd.Run("start", self.second.id))
        stopped = next(self.plan.parts())
        self.assertEqual(stopped.accumulated_seconds, 97)
        self.assertEqual(stopped.state, PartState.STOPPED)
        self.assertEqual(self.sample.active_part_id, self.second.id)
        self.send(cmd.Week("next"), error="blocked")
        self.assertEqual(self.sample.active_part_id, self.second.id)

    def test_frozen_result_keeps_its_deadline_and_never_clears_a_new_run(self):
        self.send(cmd.Run("start", self.first.id))
        self.time.now += 15
        self.send(cmd.Run("stop"))
        self.assertEqual(self.sample.display_seconds(), 15)
        self.time.now += 2
        self.send(cmd.SetVisible(False))
        self.assertTrue(self.sample.active)
        self.time.now += 1
        self.assertFalse(self.sample.active)
        self.send(cmd.Run("start", self.second.id))
        self.send(cmd.Run("stop"))
        self.send(cmd.Run("start", self.first.id))
        self.time.now += 8
        self.assertEqual(self.sample.elapsed_seconds, 8)
        self.assertTrue(self.sample.active)
        self.send(cmd.SetClock("freeze_seconds", 0))
        self.send(cmd.Run("stop"))
        self.assertFalse(self.sample.active)

    def test_preferences_and_custom_results_are_isolated_and_never_project_on_load(self):
        settings = CountdownSettings(MediaCountdownPresentation.YEARLY_TEXT, True, 900)
        self.send(cmd.SetCountdown(settings))
        self.send(cmd.SetPacing(PacingMode.AUTOMATIC))
        self.send(cmd.CreateSchedule("Assembly", "Opening", 120, select=True))
        part = next(self.plan.parts())
        self.send(cmd.Run("start", part.id))
        self.time.now += 40
        self.send(cmd.Run("stop"))
        custom = self.plan.custom
        assert custom
        self.send(cmd.CustomSchedule("duplicate", custom.id, custom.revision, "Copy"))
        self.service.close()
        self.service = self.open(self.b)
        self.assertFalse(self.plan.catalog)
        self.assertFalse(self.plan.countdown.enabled)
        self.service.close()
        self.service = self.open(self.a)
        self.assertEqual(self.plan.custom, custom)
        self.assertEqual(next(self.plan.parts()).accumulated_seconds, 40)
        self.assertEqual(self.plan.pacing.mode, PacingMode.AUTOMATIC)
        self.assertEqual(self.service.countdown.snapshot().settings, settings)
        self.assertEqual(self.service.countdown.snapshot().status, CountdownStatus.DETACHED)
        duplicate = next(row for row in self.plan.catalog if row.id != custom.id)
        self.send(cmd.CustomSchedule("select", duplicate.id, duplicate.revision))
        self.assertEqual(next(self.plan.parts()).state, PartState.IDLE)
        self.send(cmd.SelectMeeting(MeetingType.WEEKEND))
        self.assertIsNone(self.plan.custom)
        self.assertEqual(self.plan.meeting, MeetingType.WEEKEND)

    def test_rejects_reentry_stale_edits_and_a_retired_session(self):
        other = self.open(self.a)
        self.assertTrue(other.execute(cmd.EditPart(self.first.id, "Other")))
        self.assertFalse(other.execute(cmd.Run("start", self.first.id)))
        self.wait(other)
        self.send(cmd.Run("start", self.first.id), error="schedule_stale")
        self.assertFalse(self.sample.active)
        self.assertFalse(self.service.execute(cmd.SetVisible(False)))
        self.assertTrue(self.service.load())
        self.wait(self.service)
        self.assertEqual(next(self.plan.parts()).title, "Other")
        self.service.freeze(True)
        self.assertFalse(self.service.execute(cmd.Run("start", self.first.id)))
        self.service.freeze(False)
        self.service.close()
        self.assertFalse(self.service.load())

    def test_failed_write_rolls_back_the_entire_transition_and_allows_retry(self):
        self.send(cmd.Run("start", self.first.id))
        old = self.plan
        with closing(sqlite3.connect(self.path, isolation_level=None)) as db:
            db.execute("""CREATE TRIGGER reject_update BEFORE UPDATE OF revision ON timer_state
                          BEGIN SELECT RAISE(ABORT, 'test'); END""")
            with self.assertLogs("solin.features.profiles.worker", "ERROR"):
                self.send(cmd.Run("start", self.second.id), error="storage")
            db.execute("DROP TRIGGER reject_update")
        self.assertIs(self.plan, old)
        self.assertTrue(self.service.load())
        self.wait(self.service)
        self.assertEqual(self.sample.active_part_id, self.first.id)
        self.send(cmd.Run("start", self.second.id))
        self.assertEqual(self.sample.active_part_id, self.second.id)

    def test_workbook_demand_rejects_an_old_language_and_respects_manual_edits(self):
        parts = tuple(
            DetectedMeetingPart(Section(part.section_id), part.kind, part.planned_seconds, f"Detected {i}")
            for i, part in enumerate(self.plan.parts())
        )
        with patch.object(WorkbookLookup, "request") as request:
            self.service.request_workbook(True)
            lookup = self.service.findChild(WorkbookLookup)
            assert lookup
            old = request.call_args.args[0]
            self.preferences.setMediaLanguage("X")
            self.wait(self.service)
            current = request.call_args.args[0]
            self.assertNotEqual(old, current)
            lookup.completed.emit(old, parts)
            self.assertFalse(self.service.busy)
            lookup.completed.emit(current, parts)
            self.wait(self.service)
            self.assertEqual(next(self.plan.parts()).title, parts[0].title)
            self.send(cmd.EditPart(self.first.id, "Manual"))
            lookup.completed.emit(current, parts)
            self.assertFalse(self.service.busy)
            self.assertEqual(next(self.plan.parts()).title, "Manual")

    def test_both_clocks_resample_after_sleep_and_release_their_own_resources(self):
        class Output:
            current: CountdownRun | None = None

            def state(self):
                return DestinationState(has_window=True, current=self.current)

            def start(self, run: CountdownRun):
                self.current = run
                return True

            def stop(self, run: CountdownRun):
                assert self.current is run
                self.current = None

        output = Output()
        countdown = self.service.countdown
        countdown.bind(output)
        self.assertTrue(countdown.start_duration(60))
        self.send(cmd.Run("start", self.first.id))
        self.service.parts.set_demand("operator", True)
        self.time.now += 23
        self.service.refresh()
        frame = countdown.snapshot().frame
        assert frame
        self.assertEqual(frame.remaining, 37)
        self.assertEqual(self.sample.elapsed_seconds, 23)
        self.send(cmd.Run("stop"))
        self.assertIs(output.current, frame.run)
        self.service.close()
        self.assertIsNone(output.current)
        self.assertFalse(self.service.parts.scheduled)

    def test_clock_edits_reject_invalid_types_and_choices_without_changing_the_plan(self):
        self.send(cmd.SetClock("direction", "up"))
        before = self.plan
        for key, value in (("show_seconds", "false"), ("direction", "sideways"), ("text_scale_pct", True)):
            with self.subTest(key=key):
                self.send(cmd.SetClock(key, value), error="invalid")
                self.assertIs(self.plan, before)

    def test_editor_draft_is_captured_at_submission_and_does_not_overwrite_newer_edits(self):
        self.send(cmd.CreateSchedule("Assembly", "Opening", 120, select=True))
        custom = self.plan.custom
        assert custom
        values: dict[str, object] = {"title": "Next", "planned_seconds": 60}
        draft = cmd.EditSchedule(custom.id, custom.revision, "add_part", values)
        self.assertTrue(self.service.execute(draft))
        values["title"] = "Changed"
        self.wait(self.service)
        self.assertEqual([part.title for part in self.plan.parts()], ["Opening", "Next"])
        self.send(draft, error="schedule_stale")
        self.assertEqual(len(tuple(self.plan.parts())), 2)


class TimerProfileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def test_switch_drains_a_live_transition_and_never_starts_media(self):
        simulate_playback(self)
        self.enterContext(patch("solin.features.profiles.session.YearText.start"))
        database = Path(self.enterContext(TemporaryDirectory())) / "profiles.db"
        with closing(ProfileRepository(database)) as repo:
            first, second = repo.create("One"), repo.create("Two")
        controller = ProfileController(database, owned(self, QObject()))
        self.addCleanup(controller.shutdown)

        def activate(key: str) -> Timers:
            controller.activate(key)
            self.assertTrue(wait_until(controller.succeeded, lambda: controller.activeId == key))
            session = controller.session
            assert isinstance(session, ProfileSession)
            timers = session.timers
            self.assertIsNone(timers.plan)
            self.assertTrue(timers.load())
            self.assertTrue(wait_until(timers.saved, lambda: not timers.busy))
            self.assertFalse(session.player.hasSession)
            return timers

        timers = activate(first)
        assert timers.plan
        part = next(timers.plan.parts())
        self.assertTrue(timers.execute(cmd.Run("start", part.id)))
        # Change profile before the queued receipt can reach the session.
        other = activate(second).parts.sample()
        assert other
        self.assertFalse(other.timer.active)
        restored = activate(first).parts.sample()
        assert restored
        self.assertEqual(restored.timer.active_part_id, part.id)
