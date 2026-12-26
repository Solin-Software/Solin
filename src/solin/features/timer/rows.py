"""Stable schedule rows. Live readings never rebuild the list."""

from collections import Counter
from itertools import groupby

from PySide6.QtCore import QAbstractListModel, QByteArray, QModelIndex, QPersistentModelIndex, Qt

from ..meetings.section_meta import SECTION_META
from .models import (
    CONFIGURABLE_PART_SECTIONS,
    MAX_SECTION_PART_COUNT,
    MIN_SECTION_PART_COUNT,
    PartKind,
    Section,
)
from .snapshots import Group, Plan
from .titles import part_title, section_title

_ROOT = QModelIndex()
_ENTRY = Qt.ItemDataRole.UserRole.value + 1
type Index = QModelIndex | QPersistentModelIndex
_HUES = {
    Section.TREASURES: "tgw",
    Section.MINISTRY: "ayfm",
    Section.LIVING: "lac",
    Section.WATCHTOWER: "wt",
    Section.PUBLIC_TALK: "public_talk",
}


def _groups(plan: Plan):
    if plan.custom:
        for entry in plan.entries:
            if isinstance(entry, Group):
                yield (
                    dict(
                        key=entry.id,
                        title=entry.title,
                        icon=entry.icon.value,
                        color=entry.color or "",
                        hue=-1,
                        childCount=len(entry.parts),
                    ),
                    entry.parts,
                )
            else:
                yield None, (entry,)
        return
    for section, parts in groupby(plan.parts(), key=lambda part: part.section_id):
        group = tuple(parts)
        header = None
        if section is not None and section in _HUES:
            key = Section(section)
            header = dict(
                key=section,
                title=section_title(section),
                icon=section,
                color="",
                hue=SECTION_META[_HUES[key]][1],
            )
            if key in CONFIGURABLE_PART_SECTIONS:
                assignments = [item for item in group if item.kind is PartKind.STANDARD]
                count = len(assignments)
                header.update(
                    count=count,
                    minimum=MIN_SECTION_PART_COUNT,
                    maximum=MAX_SECTION_PART_COUNT,
                    confirmRemoval=bool(assignments and not assignments[-1].default_assignment),
                    lastTitle=part_title(assignments[-1], count) if assignments else "",
                )
        yield header, group


def describe(plan: Plan) -> list[dict]:
    rows: list[dict] = []
    indices: Counter[str | None] = Counter()
    number = 0
    for header, parts in _groups(plan):
        if header:
            rows.append(dict(header, heading=True))
        for part in parts:
            indices[part.section_id] += 1
            number += int(part.numbered)
            rows.append(
                dict(
                    key=part.id,
                    heading=False,
                    inSection=header is not None,
                    title=part_title(part, indices[part.section_id]),
                    number=number if part.numbered else 0,
                    customized=part.customized,
                    state=part.state.value,
                    planned=part.planned_seconds,
                    target=part.target_seconds,
                    result=round(part.accumulated_seconds),
                )
            )
    return rows


class PartRows(QAbstractListModel):
    def __init__(self, parent):
        super().__init__(parent)
        self.entries: list[dict] = []

    def publish(self, rows: list[dict]) -> None:
        if abs(len(self.entries) - len(rows)) == 1:
            self._apply_step(rows)
        old = self.entries
        if len(old) != len(rows) or any(a["key"] != b["key"] for a, b in zip(old, rows, strict=True)):
            self.beginResetModel()
            self.entries = rows
            self.endResetModel()
            return
        self.entries = rows
        for i, row in enumerate(rows):
            if row != old[i]:
                index = self.index(i, 0)
                self.dataChanged.emit(index, index, [_ENTRY])

    def _apply_step(self, rows: list[dict]) -> None:
        """Preserve the viewport and focused header on a single insertion or removal."""
        adding = len(rows) > len(self.entries)
        short, long = (self.entries, rows) if adding else (rows, self.entries)
        index = 0
        while index < len(short) and short[index]["key"] == long[index]["key"]:
            index += 1
        if any(short[i]["key"] != long[i + 1]["key"] for i in range(index, len(short))):
            return
        if adding:
            self.beginInsertRows(_ROOT, index, index)
            self.entries.insert(index, rows[index])
            self.endInsertRows()
        else:
            self.beginRemoveRows(_ROOT, index, index)
            self.entries.pop(index)
            self.endRemoveRows()

    def roleNames(self) -> dict[int, QByteArray]:
        return {_ENTRY: QByteArray(b"entry")}

    def rowCount(self, parent: Index = _ROOT) -> int:
        return 0 if parent.isValid() else len(self.entries)

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        if index.isValid() and 0 <= index.row() < len(self.entries):
            row = self.entries[index.row()]
            if role == _ENTRY:
                return row
            if role == Qt.ItemDataRole.DisplayRole:
                return row["title"]
        return None
