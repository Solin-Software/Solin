from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest import TestCase

from PySide6.QtCore import QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QSignalSpy

from solin.features.meetings.model import Meeting, Schedule
from solin.features.timer.countdown import Countdown
from solin.features.timer.countdown_policy import (
    BlockingReason,
    CountdownRun,
    CountdownSettings,
    CountdownStatus,
    DestinationState,
)
from solin.features.timer.models import MediaCountdownPresentation
from tests.support.qt import owned
from tests.support.signals import wait_until

SCHEDULE = Schedule(Meeting(1, "19:30"))
ENABLED = CountdownSettings(enabled=True)


class Clock:
    def __init__(self):
        self.wall = datetime(2026, 6, 8, 19, 25, tzinfo=UTC)
        self.ns = 0

    def now(self):
        return self.wall

    def monotonic(self):
        return self.ns

    def advance(self, ms: int):
        self.wall += timedelta(milliseconds=ms)
        self.ns += ms * 1_000_000


class Destination:
    def __init__(self):
        self.value = DestinationState(has_window=True)
        self.attempts: list[CountdownRun] = []
        self.stops: list[CountdownRun] = []
        self.on_start: Callable[[], None] | None = None
        self.on_stop: Callable[[], None] | None = None

    def state(self):
        return self.value

    def start(self, run: CountdownRun) -> bool:
        self.attempts.append(run)
        self.value = replace(self.value, current=run, busy=False)
        callback, self.on_start = self.on_start, None
        if callback:
            callback()
        return self.value.current is run

    def stop(self, run: CountdownRun):
        assert self.value.current is run
        self.stops.append(run)
        self.value = replace(self.value, current=None)
        callback, self.on_stop = self.on_stop, None
        if callback:
            callback()


class CountdownTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        self.clock = Clock()
        self.destination = Destination()
        self.motor = self.create_motor()

    def create_motor(self):
        motor = owned(
            self, Countdown(ENABLED, SCHEDULE, now=self.clock.now, monotonic_ns=self.clock.monotonic)
        )
        self.addCleanup(motor.close)
        return motor

    def timers(self):
        return [timer for timer in self.motor.findChildren(QTimer) if timer.isActive()]

    def tick(self, milliseconds: int):
        (timer,) = self.timers()
        self.assertTrue(timer.isSingleShot())
        self.clock.advance(milliseconds)
        timer.timeout.emit()

    def frame(self):
        frame = self.motor.snapshot().frame
        assert frame
        return frame

    def external_change(self, state: DestinationState):
        self.destination.value = state
        self.motor.refresh()

    def test_detached_profile_and_closed_profile_have_no_deadlines(self):
        self.motor.refresh()
        self.assertFalse(self.motor.start_duration(60))
        self.assertFalse(self.timers())
        self.motor.bind(self.destination)
        old = self.timers()
        self.motor.bind(None)
        self.assertFalse(self.timers())
        self.assertIsNone(self.destination.value.current)
        self.motor.bind(self.destination)
        self.motor.close()
        self.motor.close()
        self.motor.bind(self.destination)
        self.motor.refresh()
        self.assertFalse(self.motor.start_to_time(19, 30))
        for timer in old:
            timer.timeout.emit()
        self.assertFalse(self.timers())
        self.assertIsNone(self.motor.snapshot().frame)

    def test_resume_recomputes_frame_from_clock_without_waiting_for_old_deadline(self):
        self.motor.bind(self.destination)
        self.clock.advance(310_000)
        self.motor.refresh()
        self.assertEqual(self.frame().remaining, 0)
        self.clock.advance(5000)
        self.motor.refresh()
        self.assertIsNone(self.motor.snapshot().frame)

    def test_cancel_during_admission_cannot_publish_the_cancelled_run(self):
        self.destination.on_start = self.motor.stop
        self.motor.bind(self.destination)
        self.assertIsNone(self.motor.snapshot().frame)
        self.assertIsNone(self.destination.value.current)
        self.assertEqual(self.motor.snapshot().status, CountdownStatus.SUPPRESSED)

    def test_close_during_admission_releases_ownership_and_stops_all_deadlines(self):
        self.destination.on_start = self.motor.close
        self.motor.bind(self.destination)
        self.assertIsNone(self.destination.value.current)
        self.assertFalse(self.timers())

    def test_real_qt_timeout_advances_the_clock(self):
        self.clock.wall = self.clock.wall.replace(minute=29, second=59, microsecond=999000)
        self.motor.bind(self.destination)
        self.assertEqual(self.frame().remaining, 1)
        self.clock.advance(1)
        self.assertTrue(wait_until(self.motor.changed, lambda: self.frame().remaining == 0))

    def test_manual_protection_and_no_window(self):
        self.destination.value = DestinationState(False, allow_manual=False)
        self.motor.bind(self.destination)
        self.assertEqual(self.motor.snapshot().blocking_reason, BlockingReason.NO_WINDOW)
        self.assertFalse(self.motor.start_duration(10))
        self.assertFalse(self.destination.attempts)
        self.external_change(DestinationState(False))
        self.assertFalse(self.motor.start_to_time(24, 0))
        self.assertTrue(self.motor.start_duration(1))
        self.assertEqual(self.frame().remaining, 10)
        self.assertEqual(self.frame().run.total, 10)
        self.assertIsNone(self.frame().run.occurrence)
        self.assertTrue(self.motor.start_duration(100000))
        self.assertEqual(self.frame().remaining, 86399)

    def test_second_boundaries_clock_changes_and_full_final_phase_after_suspend(self):
        self.motor.set_settings(CountdownSettings())
        self.motor.bind(self.destination)
        self.clock.advance(3)
        self.assertTrue(self.motor.start_to_time(19, 26))
        changes = QSignalSpy(self.motor.changed)
        self.assertEqual(self.frame().remaining, 60)
        self.assertEqual(self.timers()[0].interval(), 997)
        self.tick(996)
        self.assertEqual(changes.count(), 0)
        self.assertEqual(self.timers()[0].interval(), 1)
        self.tick(1)
        self.assertEqual(self.frame().remaining, 59)
        self.tick(3501)
        self.assertEqual(self.frame().remaining, 56)
        self.assertEqual(self.timers()[0].interval(), 499)
        self.clock.wall -= timedelta(seconds=2)
        self.tick(0)
        self.assertEqual(self.frame().remaining, 58)
        self.tick(57498)
        self.assertEqual(self.frame().remaining, 1)
        self.assertEqual(self.timers()[0].interval(), 1)
        self.tick(60_000)
        self.assertEqual(self.frame().remaining, 0)
        self.assertFalse(self.frame().blink_on)
        self.clock.wall -= timedelta(hours=1)
        for i in range(12):
            self.assertEqual(self.timers()[0].interval(), 400)
            self.tick(400)
            self.assertEqual(self.frame().blink_on, i % 2 == 0)
        self.assertEqual(self.timers()[0].interval(), 200)
        self.tick(199)
        self.assertFalse(self.destination.stops)
        self.tick(1)
        self.assertEqual(len(self.destination.stops), 1)
        self.assertFalse(self.timers())

    def test_active_session_clock_jump_is_detected_before_the_old_window(self):
        self.clock.wall -= timedelta(hours=2)
        self.motor.bind(self.destination)
        self.assertEqual(self.motor.snapshot().status, CountdownStatus.READY)
        (timer,) = self.timers()
        self.assertTrue(timer.isSingleShot())
        self.assertEqual(timer.interval(), 30_000)
        self.clock.wall += timedelta(hours=2)
        self.tick(30_000)
        self.assertEqual(self.frame().remaining, 270)

    def test_no_wall_clock_checks_when_disabled_detached_or_unscheduled(self):
        self.clock.wall -= timedelta(hours=2)
        self.motor.bind(self.destination)
        self.assertTrue(self.timers())
        self.motor.set_settings(CountdownSettings())
        self.assertFalse(self.timers())
        self.motor.set_schedule(None)
        self.motor.set_settings(ENABLED)
        self.assertFalse(self.timers())
        self.motor.bind(None)
        self.motor.set_schedule(SCHEDULE)
        self.assertFalse(self.timers())

    def test_window_open_and_presentation_changes_apply_only_to_future_runs(self):
        self.clock.wall -= timedelta(minutes=5, seconds=12)
        self.motor.bind(self.destination)
        self.assertEqual(self.motor.snapshot().status, CountdownStatus.READY)
        self.assertEqual(self.timers()[0].interval(), 12_000)
        self.tick(12_000)
        original = self.frame().run
        self.assertEqual(self.frame().remaining, 600)
        assert original.occurrence
        self.assertEqual(original.occurrence.slot_id, "midweek:2026-06-08:19:30")
        self.motor.set_settings(CountdownSettings(MediaCountdownPresentation.YEARLY_TEXT))
        self.assertEqual(self.motor.snapshot().status, CountdownStatus.DISABLED)
        self.assertIs(self.frame().run, original)
        self.assertEqual(original.presentation, MediaCountdownPresentation.CIRCULAR)
        self.assertTrue(self.motor.start_duration(90))
        self.assertEqual(self.frame().run.presentation, MediaCountdownPresentation.YEARLY_TEXT)

    def test_displacement_can_resume_once_idle_but_close_suppresses_until_restart(self):
        starts = QSignalSpy(self.motor.automatic_started)
        self.motor.bind(self.destination)
        self.external_change(DestinationState(True, busy=True))
        self.assertIsNone(self.motor.snapshot().frame)
        self.assertEqual(self.motor.snapshot().blocking_reason, BlockingReason.IN_USE)
        self.motor.refresh()
        self.assertEqual(len(self.destination.attempts), 1)
        self.external_change(DestinationState(True))
        self.assertEqual(len(self.destination.attempts), 2)
        self.assertEqual(starts.count(), 1)
        self.external_change(DestinationState(True))
        self.motor.refresh()
        self.assertEqual(self.motor.snapshot().status, CountdownStatus.SUPPRESSED)
        self.assertEqual(len(self.destination.attempts), 2)
        restarted = self.create_motor()
        restarted.bind(self.destination)
        self.assertEqual(restarted.snapshot().status, CountdownStatus.ACTIVE)

    def test_late_admission_and_repeated_displacement_use_the_scheduled_window(self):
        self.destination.value = DestinationState(True, busy=True)
        self.motor.bind(self.destination)
        self.clock.advance(60_000)
        self.external_change(DestinationState(True))
        first = self.frame().run
        self.assertEqual(first.total, ENABLED.lead_seconds)
        self.assertEqual(self.frame().fraction, 0.4)

        for remaining in (180, 120):
            previous = self.frame().run
            self.external_change(DestinationState(True, busy=True))
            self.clock.advance(60_000)
            self.external_change(DestinationState(True))
            frame = self.frame()
            self.assertIsNot(frame.run, previous)
            self.assertEqual(frame.run.target, first.target)
            self.assertEqual(frame.remaining, remaining)
            self.assertEqual(frame.fraction, remaining / ENABLED.lead_seconds)

    def test_restarting_the_app_mid_window_reconstructs_progress_from_settings(self):
        self.motor.bind(self.destination)
        self.motor.close()
        self.clock.advance(150_000)
        self.motor = self.create_motor()
        self.motor.bind(self.destination)
        self.assertEqual(self.frame().remaining, 150)
        self.assertEqual(self.frame().fraction, 0.25)

    def test_lead_change_only_applies_to_future_runs(self):
        self.motor.bind(self.destination)
        self.motor.set_settings(replace(ENABLED, lead_seconds=400))
        self.assertEqual(self.frame().fraction, 0.5)
        self.external_change(DestinationState(True, busy=True))
        self.clock.advance(100_000)
        self.external_change(DestinationState(True))
        self.assertEqual(self.frame().remaining, 200)
        self.assertEqual(self.frame().fraction, 0.5)

    def test_manual_target_uses_actual_start_even_when_matching_meeting(self):
        self.motor.bind(self.destination)
        self.assertTrue(self.motor.start_to_time(19, 30))
        self.assertEqual(self.frame().run.total, 300)
        self.assertEqual(self.frame().fraction, 1.0)

    def test_wall_clock_correction_never_overfills_the_dial(self):
        self.clock.wall -= timedelta(minutes=5)
        self.motor.bind(self.destination)
        self.clock.wall -= timedelta(seconds=15)
        self.motor.refresh()
        self.assertEqual(self.frame().remaining, 615)
        self.assertEqual(self.frame().fraction, 1.0)

    def test_manual_restart_matches_meeting_within_one_second_and_survives_removal(self):
        self.motor.bind(self.destination)
        self.motor.stop()
        self.assertEqual(self.motor.snapshot().status, CountdownStatus.SUPPRESSED)
        self.assertTrue(self.motor.start_duration(301))
        self.assertEqual(self.motor.snapshot().status, CountdownStatus.ACTIVE)
        self.assertIsNone(self.frame().run.occurrence)
        self.motor.set_schedule(None)
        self.assertEqual(self.motor.snapshot().status, CountdownStatus.SCHEDULE_REQUIRED)
        self.assertEqual(self.frame().remaining, 301)
        self.motor.set_schedule(SCHEDULE)
        self.motor.stop()
        self.assertEqual(self.motor.snapshot().status, CountdownStatus.SUPPRESSED)

    def test_schedule_change_while_displaced_never_takes_over_media(self):
        self.motor.bind(self.destination)
        self.external_change(DestinationState(True, busy=True))
        self.motor.set_schedule(Schedule(Meeting(1, "19:35")))
        self.assertEqual(len(self.destination.attempts), 1)
        self.external_change(DestinationState(True))
        self.assertEqual(self.frame().remaining, 600)
        self.assertEqual(self.frame().run.total, 600)
        self.motor.set_schedule(None)
        self.assertEqual(self.motor.snapshot().status, CountdownStatus.SCHEDULE_REQUIRED)
        self.assertEqual(self.destination.stops, self.destination.attempts[-1:])
        self.assertFalse(self.timers())

    def test_missed_reasons_and_expiry_without_late_takeover(self):
        for state, reason in (
            (DestinationState(False), BlockingReason.NO_WINDOW),
            (DestinationState(True, busy=True, allow_automatic=False), BlockingReason.IN_USE),
            (DestinationState(True, allow_automatic=False), BlockingReason.AUTOMATION_UNAVAILABLE),
        ):
            with self.subTest(reason=reason):
                self.clock.wall = self.clock.wall.replace(hour=19, minute=25)
                self.motor = self.create_motor()
                warnings = QSignalSpy(self.motor.missed)
                self.destination.value = state
                self.motor.bind(self.destination)
                self.assertEqual(self.motor.snapshot().blocking_reason, reason)
                self.tick(300_000)
                self.external_change(DestinationState(True))
                self.assertFalse(self.destination.attempts)
                self.assertEqual(self.motor.snapshot().status, CountdownStatus.MISSED)
                self.assertEqual(warnings.count(), 1)
                self.assertEqual(warnings.at(0)[1], reason)
                self.tick(60_000)
                self.assertEqual(self.motor.snapshot().status, CountdownStatus.READY)
                self.motor.close()

    def test_accepted_during_zero_does_not_also_report_missed(self):
        self.destination.on_start = lambda: self.tick(300_000)
        self.motor.bind(self.destination)
        self.assertEqual(self.frame().remaining, 0)
        self.tick(5000)
        self.assertEqual(self.motor.snapshot().status, CountdownStatus.READY)

    def test_run_that_finished_during_admission_is_never_published(self):
        starts = QSignalSpy(self.motor.automatic_started)

        def finish():
            self.tick(300_000)
            self.tick(5000)

        self.destination.on_start = finish
        self.motor.bind(self.destination)
        self.assertEqual(starts.count(), 0)
        self.assertIsNone(self.motor.snapshot().frame)
        self.assertIsNone(self.destination.state().current)

    def test_displaced_run_is_not_restored_at_meeting_start(self):
        self.motor.bind(self.destination)
        self.external_change(DestinationState(True, busy=True))
        self.clock.advance(300_000)
        self.external_change(DestinationState(True))
        self.assertEqual(self.motor.snapshot().status, CountdownStatus.MISSED)
        self.assertEqual(len(self.destination.attempts), 1)

    def test_pre_start_policy_change_does_not_lose_the_retry_deadline(self):
        class LockedDestination(Destination):
            def state(self):
                state = self.value
                self.value = replace(state, allow_automatic=False)
                return state

        destination = LockedDestination()
        self.motor.bind(destination)
        self.assertFalse(destination.attempts)
        self.assertEqual(self.motor.snapshot().blocking_reason, BlockingReason.AUTOMATION_UNAVAILABLE)
        self.assertTrue(self.timers())

    def test_failed_admission_cannot_recurse_on_synchronous_idle(self):
        self.destination.on_start = lambda: self.external_change(DestinationState(True))
        starts = QSignalSpy(self.motor.automatic_started)
        self.motor.bind(self.destination)
        self.assertEqual(len(self.destination.attempts), 1)
        self.assertEqual(starts.count(), 0)
        self.assertEqual(self.motor.snapshot().blocking_reason, BlockingReason.AUTOMATION_UNAVAILABLE)
        self.tick(1000)
        self.assertEqual(starts.count(), 1)
        self.assertEqual(self.frame().remaining, 299)

    def test_failed_admission_cannot_undo_replacement(self):
        def replace_and_fail():
            self.external_change(DestinationState(True, busy=True))
            raise RuntimeError("retired")

        self.destination.on_start = replace_and_fail
        with self.assertLogs("solin.features.timer.countdown", level="ERROR"):
            self.motor.bind(self.destination)
        self.assertTrue(self.destination.value.busy)
        self.assertFalse(self.destination.stops)
        self.assertEqual(self.motor.snapshot().blocking_reason, BlockingReason.IN_USE)

    def test_automatic_admission_rechecks_window_and_catches_up_after_nested_tick(self):
        self.destination.on_start = lambda: self.external_change(
            replace(self.destination.value, has_window=False)
        )
        self.motor.bind(self.destination)
        self.assertIsNone(self.motor.snapshot().frame)
        self.destination.on_start = lambda: self.tick(1000)
        self.external_change(DestinationState(True))
        self.assertEqual(self.frame().remaining, 299)
        self.assertEqual(self.frame().run.total, ENABLED.lead_seconds)

    def test_reentrant_identical_start_and_retired_timeout(self):
        self.motor.set_settings(CountdownSettings())
        self.motor.bind(self.destination)
        retired: list[QTimer] = []

        def restart():
            retired.extend(self.timers())
            self.assertTrue(self.motor.start_duration(60))

        self.destination.on_start = restart
        self.assertFalse(self.motor.start_duration(60))
        self.clock.advance(1000)
        for timer in retired:
            timer.timeout.emit()
        self.assertEqual(self.frame().remaining, 60)
        self.assertIs(self.frame().run, self.destination.attempts[-1])
        self.tick(0)
        self.assertEqual(self.frame().remaining, 59)

    def test_displacement_during_zero_cancels_final_stop(self):
        self.motor.bind(self.destination)
        self.tick(300_000)
        self.assertEqual(self.frame().remaining, 0)
        retired = self.timers()
        self.external_change(DestinationState(True, busy=True))
        self.clock.advance(5000)
        for timer in retired:
            timer.timeout.emit()
        self.assertFalse(self.destination.stops)
        self.assertTrue(self.destination.value.busy)
        self.assertIsNone(self.motor.snapshot().frame)

    def test_natural_stop_can_synchronously_install_new_countdown(self):
        self.motor.bind(self.destination)
        self.tick(300_000)

        def restart():
            self.motor.start_duration(42)

        self.destination.on_stop = restart
        self.tick(5000)
        self.assertEqual(self.frame().remaining, 42)
        self.assertEqual(len(self.destination.stops), 1)
