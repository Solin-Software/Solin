"""Operator selection, schedule navigation and presentation of committed timer results."""

from collections.abc import Callable
from datetime import date
from math import floor

from PySide6.QtCore import Property, QObject, Signal, Slot

from . import commands as cmd
from .clock_face import display_seconds
from .models import Direction, MeetingType, Section
from .rows import PartRows, describe
from .service import Timers
from .snapshots import Plan, Reading
from .titles import meeting_title


class TimerPresenter(QObject):
    changed = Signal()
    planChanged = Signal()
    catalogChanged = Signal()
    selectionChanged = Signal()
    tick = Signal()
    failed = Signal(str)

    def __init__(self, timers: Timers, current_week: Callable[[], date], parent: QObject):
        super().__init__(parent)
        self._timers = timers
        self._current_week = current_week
        self._rows = PartRows(self)
        self._plan: Plan | None = None
        self._last_schedule = ""
        self._summary: dict = {}
        self._live: dict = {}
        self._selected = ""
        self._index: dict[str, int] = {}
        self._idle: list[str] = []
        self._running = ""
        self._pending = False
        self._observers = 0
        self._editing = False
        timers.changed.connect(self.changed)
        timers.saved.connect(self._saved)
        timers.parts.tick.connect(self._sample)

    @Property(QObject, constant=True)
    def rows(self) -> PartRows:
        return self._rows

    @Property(bool, notify=changed)
    def busy(self) -> bool:
        return self._timers.busy

    @Property(str, notify=changed)
    def error(self) -> str:
        return self._timers.error

    @Property(dict, notify=planChanged)
    def summary(self) -> dict:
        return self._summary

    @Property(list, notify=catalogChanged)
    def catalog(self) -> list[dict]:
        return [dict(code=item.id, label=item.title) for item in self._plan.catalog] if self._plan else []

    @Property(dict, notify=tick)
    def live(self) -> dict:
        return self._live

    @Property(dict, notify=selectionChanged)
    def selected(self) -> dict:
        return self._part(self._selected)

    @Property(int, notify=selectionChanged)
    def selectedIndex(self) -> int:
        return self._index.get(self._selected, -1)

    @Property(dict, notify=selectionChanged)
    def previous(self) -> dict:
        return self._neighbor(-1)

    @Property(dict, notify=selectionChanged)
    def following(self) -> dict:
        """The part listed after the selection, in any state. Upcoming is the next one left to time."""
        return self._neighbor(1)

    def _neighbor(self, step: int) -> dict:
        keys = list(self._index)
        if self._selected not in self._index:
            return {}
        position = keys.index(self._selected) + step
        return self._part(keys[position]) if 0 <= position < len(keys) else {}

    @Property(dict, notify=selectionChanged)
    def upcoming(self) -> dict:
        if not self._idle:
            return {}
        index = self._index.get(self._selected, -1)
        key = next((k for k in self._idle if self._index[k] > index), self._idle[0])
        return self._part(key) if key != self._selected else {}

    def _part(self, key: str) -> dict:
        if key not in self._index:
            return {}
        return self._rows.entries[self._index[key]]

    @Slot()
    def load(self) -> None:
        self._timers.load()

    @Slot(bool)
    def observe(self, visible: bool) -> None:
        """Count visible views. Each one releases its own demand, so views can replace each other."""
        self._observers = max(0, self._observers + (1 if visible else -1))
        self._timers.parts.set_demand("operator", bool(self._observers))
        self._request_workbook()

    @Slot(bool)
    def editing(self, active: bool) -> None:
        self._editing = active
        self._request_workbook()

    def _request_workbook(self) -> None:
        self._timers.request_workbook(bool(self._observers) and not self._editing)

    @Slot()
    def translate(self) -> None:
        if self._timers.plan:
            self._update(self._timers.plan, describe(self._timers.plan))

    @Slot(bool)
    def _saved(self, success: bool) -> None:
        local, self._pending = self._pending, False
        if success and self._timers.plan:
            self._publish(self._timers.plan)
        elif local:
            self.failed.emit(self._timers.error)

    def _publish(self, plan: Plan) -> None:
        previous = self._plan
        self._plan = plan
        if plan.custom:
            self._last_schedule = plan.custom.id
        if not previous or previous.catalog != plan.catalog:
            self.catalogChanged.emit()
        rows = describe(plan) if not previous or previous.entries != plan.entries else self._rows.entries
        self._update(plan, rows)

    def _update(self, plan: Plan, rows: list[dict]) -> None:
        parts = [r for r in rows if not r["heading"]]
        self._index = {r["key"]: i for i, r in enumerate(rows) if not r["heading"]}
        self._idle = [r["key"] for r in parts if r["state"] == "idle"]
        self._running = next((r["key"] for r in parts if r["state"] == "running"), "")
        if self._running:
            self._selected = self._running
        elif self._selected not in self._index:
            self._selected = self._idle[0] if self._idle else (parts[0]["key"] if parts else "")
        self._summary = dict(
            revision=plan.revision,
            week=plan.week.isoformat(),
            weekIndex=plan.week.toordinal() // 7,
            currentWeek=plan.week == self._current_week(),
            custom=bool(plan.custom),
            schedule=dict(key=plan.custom.id, title=plan.custom.title, revision=plan.custom.revision)
            if plan.custom
            else {},
            meeting=plan.meeting.value,
            meetings=[dict(key=k.value, title=meeting_title(k)) for k in MeetingType],
            count=len(parts),
            completed=sum(r["state"] == "stopped" for r in parts),
            total=sum(r["planned"] for r in parts),
            running=bool(self._running),
            countdown=plan.clock.direction is Direction.DOWN,
            pacing=plan.pacing.mode.value,
            availability=plan.pacing.availability.value,
        )
        self._rows.publish(rows)
        self.planChanged.emit()
        self.selectionChanged.emit()

    @Slot(object)
    def _sample(self, reading: Reading) -> None:
        if not self._observers:
            return
        timer = reading.timer
        projection = reading.pacing.projection
        value = dict(
            elapsed=floor(timer.elapsed_seconds),
            display=display_seconds(timer),
            overrun=timer.overrun,
            limit=timer.max_added_elapsed_seconds,
            opening=projection.start_epoch * 1000 if projection else 0,
            closing=projection.end_epoch * 1000 if projection else 0,
            end=round(projection.projected_end_epoch * 1000) if projection else 0,
            deviation=round(projection.deviation_seconds) if projection else 0,
            status=projection.status.value if projection else "",
        )
        if value != self._live:
            self._live = value
            self.tick.emit()

    @Slot(str)
    def select(self, key: str) -> None:
        if not self._running and key in self._index and key != self._selected:
            self._selected = key
            self.selectionChanged.emit()

    def _execute(self, command: cmd.Command) -> None:
        if self._timers.busy:
            return
        self._pending = True
        if not self._timers.execute(command):
            self._pending = False
            self.failed.emit(self._timers.error or "blocked")

    @Slot(int)
    def shift(self, step: int) -> None:
        self._execute(cmd.Week("next" if step > 0 else "previous" if step < 0 else "current"))

    @Slot(str)
    def chooseMeeting(self, key: str) -> None:
        if key in MeetingType:
            self._execute(cmd.SelectMeeting(MeetingType(key)))

    @Slot()
    def restoreSchedule(self) -> None:
        plan = self._plan
        if plan and not plan.custom and plan.catalog:
            key = self._last_schedule
            self.chooseSchedule(key if any(item.id == key for item in plan.catalog) else plan.catalog[0].id)

    @Slot(str)
    def chooseSchedule(self, key: str) -> None:
        plan = self._plan
        if not plan or self._running or (plan.custom and plan.custom.id == key):
            return
        for item in plan.catalog:
            if item.id == key:
                self._execute(cmd.CustomSchedule("select", key, item.revision))
                return

    @Slot(str, int, int)
    def resizeSection(self, key: str, count: int, revision: int) -> None:
        if self._matches(revision) and key in Section:
            self._execute(cmd.ResizeSection(Section(key), count))

    @Slot(str)
    def start(self, key: str) -> None:
        if self._part(key).get("state") == "idle":
            self._execute(cmd.Run("start", key))

    @Slot()
    def stop(self) -> None:
        if self._running:
            self._execute(cmd.Run("stop", self._running))

    @Slot(int)
    def adjust(self, delta: int) -> None:
        if self._running:
            self._execute(cmd.Run("adjust", self._running, delta))

    def _matches(self, revision: int) -> bool:
        if self._plan and self._plan.revision == revision:
            return True
        self.failed.emit("schedule_stale")
        return False

    @Slot(str, str, int)
    def confirm(self, action: str, key: str, revision: int) -> None:
        if not self._matches(revision):
            return
        if action == "reset_all" and not self._running:
            self._execute(cmd.Run("reset_all"))
        elif self._part(key).get("state") == "stopped":
            if action == "restart":
                self._execute(cmd.Run("start", key))
            elif action == "reset":
                self._execute(cmd.Run("reset", key))

    @Slot(str, str, int, bool, int)
    def editPart(self, key: str, title: str, seconds: int, restore: bool, revision: int) -> None:
        if self._matches(revision) and (row := self._part(key)):
            self._execute(
                cmd.EditPart(
                    key,
                    title if title != row["title"] and not restore else None,
                    seconds if seconds != row["planned"] else None,
                    restore_title=restore,
                )
            )
