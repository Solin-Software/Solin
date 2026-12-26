"""Detached operator draft. Results and execution anchors stay on the worker."""

from collections.abc import Iterator
from dataclasses import dataclass

from PySide6.QtCore import (
    QAbstractListModel,
    QByteArray,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    Qt,
    Signal,
    Slot,
)

from . import commands as cmd
from .custom_schedule import edit_custom_schedule
from .models import (
    MAX_PLANNED_PART_SECONDS,
    MIN_CUSTOM_PART_SECONDS,
    CustomTimerSchedule,
    PartState,
    TimerPart,
    TimerSection,
    normalize_timer_title,
)
from .snapshots import Group, Part, Plan

type Index = QModelIndex | QPersistentModelIndex
_ROOT = QModelIndex()
_ENTRY = Qt.ItemDataRole.UserRole.value + 1


def duration(text: str, *, estimate: bool = False) -> int:
    """Bare part lengths use minutes. Bare transition estimates use seconds."""
    fields = text.strip().split(":")
    if len(fields) > 3 or any(not field.isdecimal() or len(field) > 5 for field in fields):
        return -1
    value = int(fields[0])
    if len(fields) == 1 and not estimate:
        value *= 60
    for field in fields[1:]:
        if int(field) >= 60 or len(field) > 2:
            return -1
        value = value * 60 + int(field)
    minimum = 0 if estimate else MIN_CUSTOM_PART_SECONDS
    return value if minimum <= value <= MAX_PLANNED_PART_SECONDS else -1


def _part(part: Part) -> TimerPart:
    return TimerPart(
        part.id,
        part.section_id,
        part.canonical_title,
        part.planned_seconds,
        state=part.state,
        exclude_from_numbering=not part.numbered,
    )


def _payload(part: TimerPart) -> dict[str, object]:
    return dict(type="part", id=part.id, title=part.title, plannedSeconds=part.planned_seconds)


@dataclass(frozen=True, slots=True)
class Position:
    parent: str = ""
    before: str = ""


class Structure:
    def __init__(self, plan: Plan):
        assert plan.custom
        self.schedule = CustomTimerSchedule(plan.custom.id, plan.custom.title, revision=plan.custom.revision)
        for entry in plan.entries:
            self.schedule.entries.append(
                TimerSection(entry.id, entry.title, list(map(_part, entry.parts)), entry.icon, entry.color)
                if isinstance(entry, Group)
                else _part(entry)
            )

    def command(self) -> cmd.ReplaceEntries:
        entries: list[dict[str, object]] = [
            dict(
                type="section",
                id=item.id,
                title=item.title,
                icon=item.icon.value,
                color=item.color,
                parts=list(map(_payload, item.parts)),
            )
            if isinstance(item, TimerSection)
            else _payload(item)
            for item in self.schedule.entries
        ]
        return cmd.ReplaceEntries(self.schedule.id, self.schedule.revision, entries)

    def rows(self) -> Iterator[dict]:
        number = 0
        for item in self.schedule.entries:
            if isinstance(item, TimerSection):
                yield dict(
                    key=item.id,
                    title=item.title,
                    group=True,
                    parentKey="",
                    icon=item.icon.value,
                    color=item.color or "",
                    count=len(item.parts),
                    seconds=sum(p.planned_seconds for p in item.parts),
                )
                parts = item.parts
            else:
                parts = [item]
            for offset, part in enumerate(parts, 1):
                number += int(part.numbering_eligible)
                yield dict(
                    key=part.id,
                    title=part.title,
                    group=False,
                    parentKey=part.section_id or "",
                    offset=offset if part.section_id else 0,
                    last=offset == len(parts),
                    color=item.color if isinstance(item, TimerSection) else "",
                    seconds=part.planned_seconds,
                    locked=part.state is not PartState.IDLE,
                    number=number if part.numbering_eligible else 0,
                )

    def put_part(self, key: str, title: str, seconds: int, parent: str) -> str:
        title = normalize_timer_title(title)
        part = self.schedule.part_by_id(key) if key else None
        if not key:
            edit_custom_schedule(
                self.schedule, "add_part", title=title, planned_seconds=seconds, section_id=parent or None
            )
            group = self.schedule.section_by_id(parent)
            return (group.parts if group else self.schedule.entries)[-1].id
        if not part or (part.section_id or "") != parent:
            raise ValueError
        if seconds != part.planned_seconds:
            edit_custom_schedule(self.schedule, "set_part_seconds", part_id=key, planned_seconds=seconds)
        part.title = title
        return key

    def put_section(self, key: str, title: str, icon: str, color: str) -> str:
        title = normalize_timer_title(title)
        if not key:
            edit_custom_schedule(self.schedule, "add_section", title=title, icon=icon, color=color)
            return self.schedule.entries[-1].id
        edit_custom_schedule(
            self.schedule, "update_section", section_id=key, title=title, icon=icon, color=color
        )
        return key


class DraftRows(QAbstractListModel):
    """Fixed visual slots keep focus and grabs stable while their occupants move."""

    selected = Signal(int)
    edited = Signal(int)

    def __init__(self, parent: QObject):
        super().__init__(parent)
        self.structure: Structure | None = None
        self.items: list[dict] = []

    def roleNames(self) -> dict[int, QByteArray]:
        return {_ENTRY: QByteArray(b"entry")}

    def rowCount(self, parent: Index = _ROOT) -> int:
        return 0 if parent.isValid() else len(self.items)

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        if not index.isValid() or not 0 <= index.row() < len(self.items):
            return None
        row = self.items[index.row()]
        if role == _ENTRY:
            return row
        return row["title"] if role == Qt.ItemDataRole.DisplayRole else None

    def load(self, structure: Structure | None, items: list[dict]) -> None:
        self.beginResetModel()
        self.structure = structure
        self.items = items
        self.endResetModel()

    def refresh(self, key: str, fallback: int = 0) -> None:
        if not self.structure:
            return
        updated = list(self.structure.rows())
        previous = self.items
        old, new = len(previous), len(updated)
        if new > old:
            self.beginInsertRows(_ROOT, old, new - 1)
        elif new < old:
            self.beginRemoveRows(_ROOT, new, old - 1)
        self.items = updated
        if new > old:
            self.endInsertRows()
        elif new < old:
            self.endRemoveRows()
        common = min(new, old)
        first = 0
        while first < common and previous[first] == updated[first]:
            first += 1
        while common > first and previous[common - 1] == updated[common - 1]:
            common -= 1
        if first < common:
            self.dataChanged.emit(self.index(first), self.index(common - 1))
        self.edited.emit(sum(row["seconds"] for row in updated if not row["group"]))
        self.selected.emit(
            next((i for i, row in enumerate(updated) if row["key"] == key), min(fallback, new - 1))
        )

    @Slot(str, str, result=list)
    def choices(self, parent: str, exclude: str) -> list[dict]:
        return [
            dict(key=row["key"], title=row["title"])
            for row in self.items
            if row["parentKey"] == parent and row["key"] != exclude
        ]

    @Slot(result=list)
    def sections(self) -> list[dict]:
        return [dict(key=row["key"], title=row["title"]) for row in self.items if row["group"]]

    @Slot(str, result=bool)
    def remove(self, key: str) -> bool:
        if not self.structure:
            return False
        for i, row in enumerate(self.items):
            if row["key"] == key:
                if row["group"] and row["count"]:
                    return False
                if row["group"]:
                    edit_custom_schedule(self.structure.schedule, "delete_section", section_id=key)
                else:
                    edit_custom_schedule(self.structure.schedule, "delete_part", part_id=key)
                self.refresh("", i)
                return True
        return False

    @Slot(str, str, str, result=bool)
    def move(self, key: str, parent: str, before: str) -> bool:
        if not self.structure:
            return False
        schedule = self.structure.schedule
        try:
            if schedule.section_by_id(key):
                if parent:
                    return False
                edit_custom_schedule(schedule, "move_section", section_id=key, before_id=before or None)
            else:
                edit_custom_schedule(
                    schedule, "move_part", part_id=key, section_id=parent or None, before_id=before or None
                )
        except ValueError:
            return False
        self.refresh(key)
        return True

    def _after(self, index: int, parent: str = "") -> Position:
        for row in self.items[index + 1 :]:
            if row["parentKey"] == parent:
                return Position(parent, row["key"])
            if parent:
                break
        return Position(parent)

    @Slot(int, float, result=dict)
    def destination(self, source: int, position: float) -> dict:
        """Resolve a pointer in stable row coordinates to a gap and its owning section."""
        if not self.structure or not 0 <= source < len(self.items):
            return {}
        moving = self.items[source]
        index = max(0, min(int(position), len(self.items) - 1))
        hit = self.items[index]
        fraction = position - index
        parent = ""
        if moving["group"]:
            first = index - hit.get("offset", 0)
            size = 1 + self.items[first].get("count", 0)
            gap = first if position < first + size / 2 else first + size
        elif hit["group"]:
            gap = index + int(fraction >= 0.5)
            if fraction >= 0.5 and (hit["count"] or fraction < 0.75):
                parent = hit["key"]
        else:
            gap = index + int(fraction >= 0.5)
            # The lower edge is an independent root gap, even at the end of the list.
            if not hit["last"] or fraction < 0.75:
                parent = hit["parentKey"]

        span = 1 + moving.get("count", 0)
        landing = gap - span if gap >= source + span else gap
        if gap == source:
            gap += span
        before = self.items[gap] if gap < len(self.items) else None
        return dict(
            key=moving["key"],
            index=landing,
            parentKey=parent,
            color=hit["color"] if parent else "",
            before=before["key"] if before and before["parentKey"] == parent else "",
            changed=landing != source or moving["parentKey"] != parent,
        )

    def _step_to(self, source: int, target: int) -> None:
        if not 0 <= source < len(self.items) or not 0 <= target < len(self.items) or source == target:
            return
        row, neighbor = self.items[source], self.items[target]
        key, parent = neighbor["key"], neighbor["parentKey"]
        if row["group"]:
            # A whole group can only land between root siblings.
            if parent == row["key"]:
                return
            pos = Position(before=parent or key) if target < source else self._after(target)
        elif target < source:
            pos = Position(parent, key)
        elif neighbor["group"]:
            pos = self._after(target, key)
        else:
            pos = self._after(target, parent)
        self.move(row["key"], pos.parent, pos.before)

    @Slot(int, int)
    def step(self, source: int, delta: int) -> None:
        if not 0 <= source < len(self.items) or delta not in (-1, 1):
            return
        row = self.items[source]
        target = source + delta
        parent = row["parentKey"]
        if row["group"] and delta > 0:
            target += row["count"]
        if parent and delta > 0 and (target == len(self.items) or not self.items[target]["parentKey"]):
            self.move(row["key"], "", self._after(source).before)
        elif not parent and not row["group"] and delta < 0 and source > 0:
            previous = self.items[target]
            self.move(
                row["key"],
                previous["parentKey"] or (previous["key"] if previous["group"] else ""),
                "" if previous["group"] or previous["parentKey"] else previous["key"],
            )
        else:
            self._step_to(source, target)
