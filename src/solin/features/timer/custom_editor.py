"""QML command boundary for the custom schedule manager and its two draft types."""

from PySide6.QtCore import Property, QObject, Signal, Slot

from . import commands as cmd
from .custom_editor_draft import DraftRows, Structure, duration
from .models import (
    CUSTOM_SECTION_COLOR_PRESETS,
    CUSTOM_SECTION_ICON_CATALOG,
    MAX_ADJUSTMENT_WEIGHT,
    MAX_TIMER_TITLE_LENGTH,
    MIN_PLANNED_PART_SECONDS,
    PartState,
    normalize_timer_title,
)
from .pacing_models import PacingWindow
from .service import Timers
from .snapshots import ScheduleInfo


def _optional(seconds: int | None) -> str:
    return "" if seconds is None else str(seconds)


class CustomEditor(QObject):
    changed = Signal()
    draftChanged = Signal()
    completed = Signal()
    invalidEstimate = Signal(int)

    def __init__(self, timers: Timers, parent: QObject):
        super().__init__(parent)
        self._timers = timers
        self._pending = ""
        self._error = ""
        self._draft: ScheduleInfo | None = None
        self._timing: dict = {}
        self._rows = DraftRows(self)
        self._total = 0
        self._rows.edited.connect(self._edited)
        timers.changed.connect(self.changed)
        timers.saved.connect(self._saved)

    @Property(bool, notify=changed)
    def busy(self) -> bool:
        return self._timers.busy or bool(self._pending)

    def _running(self) -> bool:
        reading = self._timers.parts.sample()
        return bool(reading and reading.timer.state is PartState.RUNNING)

    running = Property(bool, _running, notify=changed)

    @Property(bool, notify=changed)
    def needsReload(self) -> bool:
        return self._timers.plan is None or self._timers.error == "schedule_stale"

    @Property(str, notify=changed)
    def error(self) -> str:
        plan = self._timers.plan
        if self._draft and (not plan or plan.custom != self._draft):
            return "schedule_stale"
        return "schedule_stale" if self._timers.error == "schedule_stale" else self._error

    @Slot()
    def clearError(self) -> None:
        self._fail("")

    def _fail(self, error: str) -> None:
        self._error = error
        self.changed.emit()

    def _send(self, action: str, command: cmd.Command) -> None:
        if self._pending or self._timers.busy:
            return
        self._error = ""
        self._pending = action
        if not self._timers.execute(command):
            self._pending = ""
            self._fail("schedule_stale" if self._timers.error == "schedule_stale" else "unavailable")

    @Slot(bool)
    def _saved(self, success: bool) -> None:
        if not self._pending:
            return
        action, self._pending = self._pending, ""
        if not success:
            self._fail(self._timers.error)
            return
        self._error = ""
        if action == "save":
            # The committed revision supersedes the draft while the dialog exits.
            self._draft = self._timers.plan.custom if self._timers.plan else None
        self.completed.emit()

    @Property(int, constant=True)
    def titleLimit(self) -> int:
        return MAX_TIMER_TITLE_LENGTH

    @Property(int, constant=True)
    def weightLimit(self) -> int:
        return MAX_ADJUSTMENT_WEIGHT

    @Property(list, constant=True)
    def icons(self) -> list[str]:
        return ["default", "none", *(icon.value for icon in CUSTOM_SECTION_ICON_CATALOG)]

    @Property(list, constant=True)
    def colors(self) -> list[str]:
        return ["", *(value for _, value in CUSTOM_SECTION_COLOR_PRESETS)]

    @Slot(str, result=bool)
    def validTitle(self, text: str) -> bool:
        try:
            normalize_timer_title(text)
        except ValueError:
            return False
        return True

    @Slot(str, result=int)
    def partSeconds(self, text: str) -> int:
        return duration(text)

    @Slot(str, str, str)
    def create(self, title: str, first: str, length: str) -> None:
        self._send(
            "create",
            cmd.CreateSchedule(
                title, first.strip() or None, duration(length) if first.strip() else 0, select=True
            ),
        )

    @Slot(str, str, int, str)
    def manage(self, action: str, key: str, revision: int, title: str) -> None:
        match action:
            case "duplicate":
                command = cmd.CustomSchedule("duplicate", key, revision, title, select_copy=True)
            case "delete":
                plan = self._timers.plan
                command = cmd.CustomSchedule(
                    "delete",
                    key,
                    revision,
                    replace_active=bool(plan and plan.custom and plan.custom.id == key),
                )
            case "rename":
                command = cmd.EditSchedule(key, revision, "rename_schedule", {"title": title})
            case _:
                self._fail("invalid")
                return
        self._send(action, command)

    def _edit_section(self, key: str, revision: int, action: str, **values: object) -> None:
        plan = self._timers.plan
        if not plan or not plan.custom or (plan.custom.id, plan.custom.revision) != (key, revision):
            self._fail("schedule_stale")
            return
        if self._draft or self._running():
            self._fail("blocked")
            return
        self._send(action, cmd.EditSchedule(key, revision, action, values))

    @Slot(str, int, str, str, str, str)
    def updateSection(self, key: str, revision: int, section: str, title: str, icon: str, color: str) -> None:
        self._edit_section(
            key, revision, "update_section", section_id=section, title=title, icon=icon, color=color
        )

    @Slot(str, int, str, str, str)
    def addSectionPart(self, key: str, revision: int, section: str, title: str, length: str) -> None:
        self._edit_section(
            key, revision, "add_part", section_id=section, title=title, planned_seconds=duration(length)
        )

    @Slot(str, int, str)
    def deleteSection(self, key: str, revision: int, section: str) -> None:
        self._edit_section(key, revision, "delete_section", section_id=section)

    @Property(QObject, constant=True)
    def rows(self) -> DraftRows:
        return self._rows

    @Property(dict, notify=draftChanged)
    def window(self) -> dict:
        return self._timing

    @Property(str, notify=draftChanged)
    def title(self) -> str:
        return self._draft.title if self._draft else ""

    @Property(int, notify=draftChanged)
    def total(self) -> int:
        return self._total

    @Slot(int)
    def _edited(self, seconds: int) -> None:
        self._total = seconds
        self.clearError()
        self.draftChanged.emit()

    @Slot(bool, result=bool)
    def begin(self, timing: bool) -> bool:
        plan = self._timers.plan
        if (
            self._draft
            or self._timers.busy
            or self._running()
            or not plan
            or not plan.custom
            or self._timers.error == "schedule_stale"
        ):
            return False
        self._draft = plan.custom
        if timing:
            window = plan.window
            self._timing = dict(
                configured=bool(window),
                start=window.start_time if window else "19:00",
                end=window.end_time if window else "20:00",
                outside=_optional(window.untracked_seconds) if window else "",
                closing=_optional(window.transitions.closing_seconds) if window else "",
                frozen=bool(plan.run),
            )
            before = dict(window.transitions.before_part_seconds) if window else {}
            self._rows.load(
                None,
                [
                    dict(
                        key=p.id,
                        title=p.title,
                        seconds=p.planned_seconds,
                        eligible=p.planned_seconds >= MIN_PLANNED_PART_SECONDS,
                        weight=p.adjustment_weight,
                        before=_optional(before.get(p.id)),
                    )
                    for p in plan.parts()
                ],
            )
        else:
            structure = Structure(plan)
            self._rows.load(structure, list(structure.rows()))
        self._edited(sum(p.planned_seconds for p in plan.parts()))
        return True

    @Slot()
    def discard(self) -> None:
        self._draft = None
        self._timing = {}
        self._rows.load(None, [])
        self._edited(0)

    @Slot(str, str, str, str, result=bool)
    def putPart(self, key: str, title: str, length: str, parent: str) -> bool:
        structure = self._rows.structure
        if not structure:
            return False
        try:
            selected = structure.put_part(key, title, duration(length), parent)
        except ValueError:
            return False
        self._rows.refresh(selected)
        return True

    @Slot(str, str, str, str, result=bool)
    def putSection(self, key: str, title: str, icon: str, color: str) -> bool:
        structure = self._rows.structure
        if not structure:
            return False
        try:
            selected = structure.put_section(key, title, icon, color)
        except ValueError:
            return False
        self._rows.refresh(selected)
        return True

    def _current(self) -> bool:
        plan = self._timers.plan
        return bool(self._draft and plan and plan.custom == self._draft and not self._timers.busy)

    @Slot()
    def save(self) -> None:
        if self._current() and self._rows.structure:
            self._send("save", self._rows.structure.command())

    @Slot(int, int, str)
    def setAdjustment(self, index: int, weight: int, before: str) -> None:
        if not self._timing or not 0 <= index < len(self._rows.items):
            return
        row = self._rows.items[index]
        if 0 <= weight <= MAX_ADJUSTMENT_WEIGHT and (
            not weight or row["eligible"] or row["weight"] == weight
        ):
            row.update(weight=weight, before=before)
            idx = self._rows.index(index)
            self._rows.dataChanged.emit(idx, idx)
            self.clearError()

    @Slot(str, str, result=int)
    def windowSeconds(self, start: str, end: str) -> int:
        try:
            return PacingWindow(start, end).duration_seconds
        except ValueError:
            return 0

    @Slot(str, str, str, str)
    def saveTiming(self, start: str, end: str, outside: str, closing: str) -> None:
        if not self._current() or not self._timing or not self._draft:
            return
        rows = self._rows.items
        estimates: dict[str, int | None] = {}
        reserve = final = None
        if start or end:
            limit = self.windowSeconds(start, end)
            if not limit:
                self._fail("window")
                return
            for i, text in enumerate([outside, closing, *(row["before"] for row in rows)], -2):
                value = duration(text, estimate=True) if text.strip() else None
                if value is not None and not 0 <= value <= limit:
                    self._fail("estimate")
                    self.invalidEstimate.emit(i)
                    return
                if i == -2:
                    reserve = value
                elif i == -1:
                    final = value
                else:
                    estimates[rows[i]["key"]] = value
        self._send(
            "save",
            cmd.SetTiming(
                self._draft.id,
                self._draft.revision,
                start or None,
                end or None,
                untracked_seconds=reserve,
                update_untracked=True,
                closing_seconds=final,
                update_closing=True,
                weights={row["key"]: row["weight"] for row in rows},
                before_parts=estimates,
            ),
        )
