import unittest

from PySide6.QtCore import QDate, QDateTime, QTime
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QSignalSpy

from solin.features.meetings.weeks import MeetingWeeks
from tests.support.qt import owned


class Clock:
    """Keep the clock independent of the test case that owns the model."""

    def __init__(self) -> None:
        self.now = QDateTime(QDate(2027, 1, 3), QTime(23, 59))

    def __call__(self) -> QDateTime:
        return self.now


class MeetingWeeksTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self) -> None:
        self.clock = Clock()
        self.model = owned(self, MeetingWeeks(now=self.clock))

    def test_local_sunday_belongs_to_the_week_starting_last_year(self) -> None:
        weeks = self.model
        self.assertEqual(weeks.property("selectedIndex"), 2)
        monday = QDate(2026, 12, 28)
        self.assertEqual(
            [week.date() for week in weeks.property("mondays")],
            [monday.addDays(offset * 7) for offset in range(-2, 6)],
        )
        changes = QSignalSpy(weeks.selectionChanged)
        for index in (-1, 8, weeks.property("currentIndex")):
            weeks.select(index)
        self.assertEqual(changes.count(), 0)

        self.clock.now = self.clock.now.addSecs(60)
        weeks.refresh()
        self.assertEqual(weeks.property("mondays")[weeks.property("selectedIndex")].date(), QDate(2027, 1, 4))

    def test_midweek_midnight_updates_event_availability_without_changing_selection(self):
        self.clock.now = self.clock.now.addDays(2)
        self.model.refresh()
        self.model.select(3)
        changes = QSignalSpy(self.model.dayChanged)
        self.clock.now = self.clock.now.addDays(1)
        self.model.refresh()
        self.model.refresh()
        self.assertEqual(changes.count(), 1)
        self.assertEqual(self.model.property("selectedIndex"), 3)

    def test_rollover_keeps_a_browsed_week_until_it_expires(self) -> None:
        weeks = self.model
        weeks.select(1)
        selected = weeks.property("mondays")[weeks.property("selectedIndex")]
        self.clock.now = self.clock.now.addDays(1)
        weeks.refresh()
        self.assertEqual(weeks.property("mondays")[weeks.property("selectedIndex")], selected)
        self.clock.now = self.clock.now.addDays(7)
        weeks.refresh()
        self.assertEqual(weeks.property("selectedIndex"), weeks.property("currentIndex"))
