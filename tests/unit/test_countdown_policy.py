from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest import TestCase

from solin.features.meetings.model import Meeting, Schedule
from solin.features.meetings.occurrences import next_occurrence
from solin.features.timer.countdown_policy import (
    CountdownSettings,
    clock_target,
    duration_target,
    suggested_manual_target,
)
from solin.features.timer.models import MediaCountdownPresentation

NOW = datetime(2026, 6, 7, 23, 59, 59, 999000, tzinfo=timezone(timedelta(hours=-3)))


class CountdownPolicyTests(TestCase):
    def test_normalization_preserves_presentation_and_bounds_lead_time(self):
        defaults = CountdownSettings()
        self.assertFalse(defaults.enabled)
        self.assertEqual(defaults.lead_seconds, 600)
        self.assertEqual(defaults.presentation, MediaCountdownPresentation.CIRCULAR)
        for lead, expected in ((1, 10), (7201, 7200), (37, 37)):
            settings = CountdownSettings(MediaCountdownPresentation.YEARLY_TEXT, True, lead)
            self.assertEqual(settings.normalized(), replace(settings, lead_seconds=expected))
        row: dict[str, Any] = {"presentation": "unknown", "lead_seconds": "invalid"}
        corrupt = CountdownSettings(**row)
        self.assertEqual(corrupt.normalized(), defaults)

    def test_manual_duration_uses_elapsed_seconds_and_clock_time_uses_next_local_minute(self):
        self.assertEqual(duration_target(NOW, 1), NOW + timedelta(seconds=10))
        self.assertEqual(duration_target(NOW, 100_000), NOW + timedelta(seconds=86399))
        midnight = NOW + timedelta(milliseconds=1)
        self.assertEqual(clock_target(NOW, 0, 0), midnight)
        self.assertEqual(clock_target(midnight, 0, 0), midnight + timedelta(days=1))

    def test_sunday_zero_partial_schedule_and_strictly_future_occurrences(self):
        schedule = Schedule(weekend=Meeting(0, "23:59"))
        occurrence = next_occurrence(schedule, NOW)
        assert occurrence is not None
        self.assertEqual(occurrence.slot_id, "weekend:2026-06-14:23:59")
        following = next_occurrence(schedule, occurrence.starts_at)
        assert following is not None
        self.assertEqual(
            following.starts_at,
            occurrence.starts_at + timedelta(days=7),
        )
        self.assertIsNone(next_occurrence(None, NOW))

    def test_suggestion_prefers_earliest_remaining_meeting_today_only(self):
        schedule = Schedule(Meeting(1, "19:30"), Meeting(1, "08:00"))
        self.assertEqual(suggested_manual_target(schedule, NOW), (0, 0, False))
        monday = NOW + timedelta(milliseconds=1)
        self.assertEqual(suggested_manual_target(schedule, monday), (8, 0, True))
        self.assertEqual(suggested_manual_target(schedule, monday.replace(hour=8)), (19, 30, True))
        self.assertEqual(suggested_manual_target(None, monday.replace(hour=10)), (11, 0, False))
