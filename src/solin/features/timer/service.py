"""Session-thread command boundary for timed parts and meeting countdowns."""

import time
from collections.abc import Callable
from copy import deepcopy
from datetime import date, datetime
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Signal, Slot
from PySide6.QtGui import QGuiApplication

from ..meetings.weeks import MeetingWeeks
from .application import DEFAULT_ASSIGNMENT_AUTOFILL_SCOPE, AssignmentAutofillScope, DetectedMeetingPart
from .clock import PartClock
from .commands import ApplyWorkbook, Command, EditSchedule, ReplaceEntries, Run, SetTiming
from .countdown import Countdown
from .countdown_policy import CountdownSettings
from .models import PartState
from .operations import TimerRequest, TimerResult
from .pacing import DEFAULT_ALLOW_PACING_EXTENSION
from .snapshots import Anchor, Plan
from .workbook import WorkbookLookup

if TYPE_CHECKING:
    from ..profiles.preferences import Preferences


class Timers(QObject):
    """Only committed state is observable. The active profile owns both independent clocks."""

    changed = Signal()
    saved = Signal(bool)
    received = Signal(object)
    idle = Signal()

    def __init__(
        self,
        profile_id: str,
        preferences: "Preferences",
        weeks: MeetingWeeks,
        submit: Callable[[TimerRequest], None],
        parent: QObject,
        *,
        now: Callable[[], float] = time.time,
        scope: AssignmentAutofillScope = DEFAULT_ASSIGNMENT_AUTOFILL_SCOPE,
        allow_extension: bool = DEFAULT_ALLOW_PACING_EXTENSION,
    ):
        super().__init__(parent)
        self._profile_id = profile_id
        self._preferences = preferences
        self._weeks = weeks
        self._submit = submit
        self._now = now
        self._scope = scope
        self._allow_extension = allow_extension
        self._pending: TimerRequest | None = None
        self._anchor: Anchor | None = None
        self._plan: Plan | None = None
        self._closed = False
        self._frozen = False
        self._refresh_due = False
        self._lookup: WorkbookLookup | None = None
        self._generation = 0
        self._target: tuple[date, str] | None = None
        self._requested = False
        self.error = ""
        self.parts = PartClock(self, now=now)
        self.countdown = Countdown(
            CountdownSettings(), preferences.data.schedule, self, now=lambda: datetime.fromtimestamp(now())
        )
        preferences.scheduleChanged.connect(self._context_changed)
        preferences.mediaLanguageChanged.connect(self._context_changed)
        preferences.languageChanged.connect(self._context_changed)
        weeks.weeksChanged.connect(self._context_changed)
        weeks.dayChanged.connect(self._context_changed)
        app = QGuiApplication.instance()
        if isinstance(app, QGuiApplication):
            app.applicationStateChanged.connect(self.refresh)

    @Slot()
    def refresh(self) -> None:
        """Reconcile both clocks on wake without replaying missed ticks."""
        if self._closed:
            return
        if self._plan or self.busy:
            self._weeks.refresh()
            self.parts.refresh()
        self.countdown.refresh()

    @property
    def plan(self) -> Plan | None:
        return self._plan

    @property
    def busy(self) -> bool:
        return self._pending is not None

    @property
    def running(self) -> bool:
        return self._lookup is not None and self._lookup.running

    def load(self) -> bool:
        """Opening a view or a remote session requests the initial plan, or retries a failed read."""
        return self._send(None)

    def execute(self, command: Command) -> bool:
        """True means admitted. Completion is reported separately through saved."""
        if self._plan is None or self.error == "schedule_stale":
            return False
        return self._send(command)

    def start_next(self) -> bool:
        """Start the first idle part after the furthest part reached in the committed plan."""
        if self._plan is None:
            return False
        target = None
        for part in self._plan.parts():
            if part.state is not PartState.IDLE:
                target = None
            elif target is None:
                target = part.id
        return target is not None and self.execute(Run("start", target))

    def stop_current(self) -> bool:
        timer = self._anchor.timer if self._anchor else None
        return bool(
            timer
            and timer.state is PartState.RUNNING
            and timer.active_part_id
            and self.execute(Run("stop", timer.active_part_id))
        )

    def _send(self, command: Command | ApplyWorkbook | None) -> bool:
        if self._closed or self._frozen or self.busy:
            return False
        self._invalidate_lookup()
        plan = self._plan
        self._pending = TimerRequest(
            self._profile_id,
            plan.week if plan else self._weeks.current,
            self._weeks.current,
            self._preferences.data.schedule,
            self._preferences.media_code,
            self._now(),
            # Only editor drafts contain mutable containers.
            deepcopy(command) if isinstance(command, (EditSchedule, ReplaceEntries, SetTiming)) else command,
            plan.revision if plan and command is not None else None,
            self._anchor,
            self._allow_extension,
        )
        self._refresh_due = False
        self._submit(self._pending)
        self.changed.emit()
        return True

    @Slot(object)
    def completed(self, result: TimerResult) -> None:
        # Identity also excludes late receipts from an earlier activation of the same profile.
        if self._closed or result.request is not self._pending:
            return
        self.error = result.error
        if result.plan and result.anchor:
            self._plan, self._anchor = result.plan, result.anchor
            self.countdown.set_settings(result.plan.countdown)
            self.parts.bind(result.anchor, result.plan.pacing, result.plan.clock.part_timer_display)
        self._pending = None
        self.received.emit(result)
        self.saved.emit(not result.error)
        self.changed.emit()
        if self._refresh_due:
            self.load()
        elif not result.error and not isinstance(result.request.command, ApplyWorkbook):
            self._refresh_lookup()

    @Slot()
    def _context_changed(self) -> None:
        if self._closed:
            return
        self.countdown.set_schedule(self._preferences.data.schedule)
        if self.busy or self._plan:
            self._refresh_due = True
            self._invalidate_lookup()
            self.load()

    def request_workbook(self, active: bool) -> None:
        """The editor releases demand when hidden or while holding an unsaved draft."""
        self._requested = active
        if not active:
            self._invalidate_lookup()
        else:
            self._refresh_lookup()

    def _invalidate_lookup(self) -> None:
        self._target = None
        self._generation += 1
        if self._lookup:
            self._lookup.invalidate()

    def _refresh_lookup(self) -> None:
        plan = self._plan
        if (
            not self._requested
            or self._scope is AssignmentAutofillScope.OFF
            or self._closed
            or self._frozen
            or self.busy
            or not plan
            or not plan.workbook_language
            or plan.week < self._weeks.current
            or plan.workbook_language != self._preferences.media_code
        ):
            return
        target = plan.week, plan.workbook_language
        if target == self._target:
            return
        if self._lookup is None:
            self._lookup = WorkbookLookup(self)
            self._lookup.completed.connect(self._detected)
            self._lookup.idle.connect(self.idle)
        self._target = target
        self._lookup.request(self._generation, *target)

    @Slot(int, object)
    def _detected(self, generation: int, parts: tuple[DetectedMeetingPart, ...]) -> None:
        if (
            generation == self._generation
            and self._plan
            and self._requested
            and self._target == (self._plan.week, self._preferences.media_code)
        ):
            self._send(ApplyWorkbook(parts, self._scope))

    def freeze(self, frozen: bool) -> None:
        self._frozen = frozen
        if frozen:
            self._invalidate_lookup()
        elif self._refresh_due:
            self.load()
        else:
            self._refresh_lookup()

    def close(self) -> None:
        self._closed = True
        self._pending = None
        self.parts.close()
        self.countdown.close()
        if self._lookup:
            self._lookup.close()

    def shutdown(self) -> None:
        self.close()
        if self._lookup:
            self._lookup.shutdown()
