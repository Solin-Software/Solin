"""Stable participant rows keyed by the device, independent of list position."""

from typing import Any

from PySide6.QtCore import (
    Property,
    QAbstractListModel,
    QByteArray,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    Qt,
    Signal,
)

_ROW_ROLES = (
    "device",
    "name",
    "state",
    "count",
    "connected",
    "live",
    "canCall",
    "partHolder",
    "nextSlot",
    "onStage",
    "hand",
)


class MeetingRowsModel(QAbstractListModel):
    """One snapshot list (lobby, hands, attendees), updated in place by device.

    Replacing a QML list model rebuilds every delegate: a button being pressed, or an
    open ⋯ menu, was destroyed whenever the hall sent a new snapshot. Here unchanged
    rows keep their delegates; only changed fields notify.
    """

    countChanged = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._rows: list[dict[str, Any]] = []
        self._roles = {Qt.ItemDataRole.UserRole + i: name for i, name in enumerate(_ROW_ROLES)}

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> int:  # noqa: B008, N802
        return 0 if parent.isValid() else len(self._rows)

    def data(
        self, index: QModelIndex | QPersistentModelIndex, role: int = Qt.ItemDataRole.DisplayRole
    ) -> Any:
        if not index.isValid() or not 0 <= index.row() < len(self._rows):
            return None
        name = self._roles.get(role)
        return self._rows[index.row()].get(name) if name is not None else None

    def roleNames(self) -> dict[int, QByteArray]:  # noqa: N802 - Qt API
        return {role: QByteArray(name.encode()) for role, name in self._roles.items()}

    @Property(int, notify=countChanged)
    def count(self) -> int:
        return len(self._rows)

    def replace(self, rows: list[dict[str, Any]]) -> None:
        rows = [dict(row) for row in rows if isinstance(row, dict) and row.get("device")]
        before = len(self._rows)
        wanted = {row["device"] for row in rows}
        # Drop rows that left, from the end so indexes stay valid.
        for i in range(len(self._rows) - 1, -1, -1):
            if self._rows[i]["device"] not in wanted:
                self.beginRemoveRows(QModelIndex(), i, i)
                del self._rows[i]
                self.endRemoveRows()
        for target, row in enumerate(rows):
            if target < len(self._rows) and self._rows[target]["device"] == row["device"]:
                current = target
            else:
                current = next(
                    (
                        i
                        for i in range(target + 1, len(self._rows))
                        if self._rows[i]["device"] == row["device"]
                    ),
                    None,
                )
            if current is None:
                self.beginInsertRows(QModelIndex(), target, target)
                self._rows.insert(target, row)
                self.endInsertRows()
                continue
            if current != target:
                self.beginMoveRows(QModelIndex(), current, current, QModelIndex(), target)
                self._rows.insert(target, self._rows.pop(current))
                self.endMoveRows()
            if self._rows[target] != row:
                changed = [
                    role
                    for role, name in self._roles.items()
                    if self._rows[target].get(name) != row.get(name)
                ]
                self._rows[target] = row
                index = self.index(target)
                self.dataChanged.emit(index, index, changed)
        if len(self._rows) != before:
            self.countChanged.emit()
