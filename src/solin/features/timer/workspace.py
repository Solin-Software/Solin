"""Compose timer controls and output lifetimes at the active profile boundary."""

from PySide6.QtCore import Property, QObject, Signal, Slot

from ..meetings.weeks import MeetingWeeks
from ..monitors.presenter import Monitors
from ..playback.presenter import Playback
from ..profiles.preferences import Preferences
from ..yeartext.presenter import YearText
from .clock_output import ClockOutput
from .countdown_presenter import CountdownPresenter
from .custom_editor import CustomEditor
from .presenter import TimerPresenter
from .report import ReportExporter
from .service import Timers


class TimerWorkspace(QObject):
    activityChanged = Signal()

    def __init__(
        self,
        timers: Timers,
        weeks: MeetingWeeks,
        monitors: Monitors,
        preferences: Preferences,
        player: Playback,
        annual: YearText,
        parent: QObject,
    ):
        super().__init__(parent)
        self._monitors = monitors
        self._timers = timers
        self._parts = TimerPresenter(timers, lambda: weeks.current, self)
        self._clock = ClockOutput(timers, monitors, preferences, self)
        self._countdown = CountdownPresenter(timers, player, monitors, annual, self)
        self._editor = CustomEditor(timers, self)
        self._report = ReportExporter(timers, preferences, self)
        self._countdown.activityChanged.connect(self.activityChanged)
        self._report.idle.connect(self.activityChanged)
        monitors.statusChanged.connect(self._load_for_projection)

    @Slot()
    def _load_for_projection(self) -> None:
        # A restored automatic countdown must work even if the operator never visits Timer.
        if self._monitors.has_usable_output and self._timers.plan is None and not self._timers.busy:
            self._timers.load()

    @Property(QObject, constant=True)
    def parts(self) -> TimerPresenter:
        return self._parts

    @Property(QObject, constant=True)
    def clock(self) -> ClockOutput:
        return self._clock

    @Property(QObject, constant=True)
    def countdown(self) -> CountdownPresenter:
        return self._countdown

    @Property(QObject, constant=True)
    def editor(self) -> CustomEditor:
        return self._editor

    @Property(QObject, constant=True)
    def report(self) -> ReportExporter:
        return self._report

    @property
    def running(self) -> bool:
        return self._report.running or self._countdown.running

    def freeze(self, frozen: bool) -> None:
        self._countdown.freeze(frozen)

    def close(self) -> None:
        self._clock.close()
        self._countdown.close()
        self._report.close()

    def shutdown(self) -> None:
        self._countdown.shutdown()
        self._report.shutdown()
