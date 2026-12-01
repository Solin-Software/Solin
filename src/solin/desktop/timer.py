"""Qt Quick presentation adapter for the profile-owned Timer operations."""

from __future__ import annotations

from collections.abc import Callable
import logging

from PySide6.QtCore import QCoreApplication, QObject, Property, Signal, Slot

from solin.controllers.timer_operations import TimerOperations
from solin.core.foundation.runtime_paths import ProfilePaths
from solin.core.i18n.date import week_label
from solin.core.i18n.timer_schedule_view import format_mmss, parts_model_for_schedule
from solin.core.profiles.settings import ProfileSettings
from solin.core.timer.application import TimerSession
from solin.core.timer.custom_schedule import TimerDurationBudgetError, TimerOperationError
from solin.core.timer.infrastructure import create_profile_timer_session
from solin.core.timer.models import CustomTimerSchedule, MeetingType, PartState

log = logging.getLogger(__name__)
_ADJUST_SECONDS = 60


def create_timer_page_model(
    settings: ProfileSettings,
    paths: ProfilePaths,
    *,
    parent: QObject,
    time_format: Callable[[], str],
) -> TimerPageModel:
    session = create_profile_timer_session(settings, paths)
    return TimerPageModel(session, parent=parent, time_format=time_format)


class TimerPageModel(QObject):
    scheduleChanged = Signal()
    partsChanged = Signal()
    selectionChanged = Signal()
    clockChanged = Signal()
    feedbackChanged = Signal()

    def __init__(
        self, session: TimerSession, *, parent: QObject, time_format: Callable[[], str],
    ) -> None:
        super().__init__(parent)
        self._session = session
        self._operations = TimerOperations.for_session(
            session, parent=self, time_format=time_format,
        )
        self._rows: list[dict] = []
        self._selected_id = ""
        self._selected: dict = {}
        self._clock_label = ""
        self._overrun = False
        self._feedback = ""
        self._operations.changed.connect(self._refresh_schedule)
        self._operations.context_changed.connect(self._clear_selection)
        self._operations.engine.tick.connect(self._refresh_clock)
        self._operations.custom_save_durability_warning.connect(self._report_durability_warning)
        self._refresh_schedule()

    @Property("QVariantList", notify=partsChanged)
    def parts(self) -> list[dict]:
        return self._rows

    @Property(str, notify=scheduleChanged)
    def scheduleLabel(self) -> str:
        schedule = self._session.schedule
        if isinstance(schedule, CustomTimerSchedule):
            return schedule.title
        return week_label(self._session.week_monday)

    @Property(str, notify=scheduleChanged)
    def meetingType(self) -> str:
        return "" if isinstance(self._session.schedule, CustomTimerSchedule) else self._session.meeting_type.value

    @Property(bool, notify=scheduleChanged)
    def currentWeek(self) -> bool:
        return self._session.is_current_week

    @Property("QVariantMap", notify=selectionChanged)
    def selectedPart(self) -> dict:
        return self._selected

    @Property(str, notify=clockChanged)
    def clockLabel(self) -> str:
        return self._clock_label

    @Property(bool, notify=clockChanged)
    def overrun(self) -> bool:
        return self._overrun

    @Property(str, notify=feedbackChanged)
    def feedback(self) -> str:
        return self._feedback

    @Slot()
    def retranslate(self) -> None:
        self._set_feedback("")
        self._refresh_schedule()

    @Slot(str)
    def selectPart(self, part_id: str) -> None:
        if part_id == self._selected_id or self._session.schedule.part_by_id(part_id) is None:
            return
        self._set_feedback("")
        self._select(part_id)

    @Slot()
    def toggleSelectedPart(self) -> None:
        state = self._selected.get("state")
        if state is None:
            return
        command = self._operations.stop_part if state == PartState.RUNNING else self._operations.start_part
        self._apply(command, self._selected_id)

    @Slot(int)
    def adjustSelectedPart(self, direction: int) -> None:
        if direction not in (-1, 1) or not self._selected:
            return
        if self._selected["state"] == PartState.RUNNING or self._selected["durationEditable"]:
            self._apply(self._operations.adjust_part, self._selected_id, direction * _ADJUST_SECONDS)

    @Slot(str)
    def navigateWeek(self, target: str) -> None:
        if self.meetingType:
            self._apply(self._operations.navigate_week, target)

    @Slot(str)
    def selectMeetingType(self, meeting_type: str) -> None:
        if self.meetingType and meeting_type in (MeetingType.MIDWEEK, MeetingType.WEEKEND):
            self._apply(self._operations.set_meeting_type, MeetingType(meeting_type))

    @Slot(int)
    def _clear_selection(self, _direction: int) -> None:
        self._selected_id = ""

    @Slot()
    def _refresh_schedule(self) -> None:
        schedule = self._session.schedule
        rows = parts_model_for_schedule(schedule, self._operations.time_format)
        selected_id = self._selected_id
        if not rows:
            selected_id = ""
        elif schedule.part_by_id(selected_id) is None:
            running = next((part for part in schedule.iter_parts() if part.state is PartState.RUNNING), None)
            completed = max(
                (part for part in schedule.iter_parts() if part.state is PartState.STOPPED),
                key=lambda part: part.actual_stopped_epoch or part.first_started_epoch or 0,
                default=None,
            )
            preferred = running or completed
            selected_id = preferred.id if preferred else rows[0]["id"]
        parts_changed = rows != self._rows
        self._rows = rows
        self._select(selected_id)
        if parts_changed:
            self.partsChanged.emit()
        self.scheduleChanged.emit()

    def _select(self, part_id: str) -> None:
        self._selected_id = part_id
        selected = next((row for row in self._rows if row["id"] == part_id), {})
        if selected != self._selected:
            self._selected = selected
            self.selectionChanged.emit()
        self._refresh_clock(self._operations.engine.snapshot().to_dict())

    @Slot(dict)
    def _refresh_clock(self, snapshot: dict) -> None:
        active = self._selected_id == snapshot["active_part_id"] and snapshot["active"]
        label = (
            format_mmss(snapshot["display_seconds"]) if active
            else self._selected.get("resultLabel") or self._selected.get("plannedLabel", "")
        )
        overrun = bool(snapshot["overrun"]) if active else self._selected.get("overTarget", False)
        if (label, overrun) != (self._clock_label, self._overrun):
            self._clock_label, self._overrun = label, overrun
            self.clockChanged.emit()

    def _apply(self, command: Callable, *args) -> None:
        self._set_feedback("")
        try:
            command(*args)
        except TimerDurationBudgetError as error:
            message = QCoreApplication.translate(
                "TimerBridge", "Total duration ({requested}) exceeds the schedule window ({available}).",
            ).format(
                requested=format_mmss(error.requested_seconds),
                available=format_mmss(error.available_seconds),
            )
            self._set_feedback(message)
        except TimerOperationError as error:
            if error.code == "schedule_stale":
                message = QCoreApplication.translate(
                    "TimerBridge", "This schedule was updated elsewhere. Reload it before making changes.",
                )
            elif error.code == "not_found":
                message = QCoreApplication.translate("TimerBridge", "The selected item no longer exists.")
            elif error.code == "blocked" and self._session.schedule.has_running_part():
                message = QCoreApplication.translate("TimerBridge", "Stop the running timer before making this change.")
            else:
                message = QCoreApplication.translate("TimerBridge", "This action is currently unavailable.")
            self._set_feedback(message)
        except (OSError, RuntimeError):
            log.warning("Could not apply timer command", exc_info=True)
            self._set_feedback(QCoreApplication.translate("TimerBridge", "Could not save changes. Try again."))

    @Slot()
    def _report_durability_warning(self) -> None:
        self._set_feedback(QCoreApplication.translate(
            "TimerBridge", "The schedule was updated, but the storage system could not confirm the save.",
        ))

    def _set_feedback(self, message: str) -> None:
        if message != self._feedback:
            self._feedback = message
            self.feedbackChanged.emit()
