"""MeetingRowsModel keeps rows (and their QML delegates) across snapshots."""

from __future__ import annotations

from typing import Any, cast

from PySide6.QtCore import QObject, Qt, Signal

from solin.ui.qml.meeting_console_bridge import MeetingConsoleBridge, MeetingRowsModel


def rows(*devices: str, **changed) -> list[dict]:
    return [{"device": d, "name": d.upper(), "hand": changed.get(d, False)} for d in devices]


def names(model: MeetingRowsModel) -> list[str]:
    role = next(r for r, n in model.roleNames().items() if bytes(n.data()) == b"device")
    return [model.data(model.index(i), role) for i in range(model.rowCount())]


def record(model: MeetingRowsModel) -> list[tuple]:
    events: list[tuple] = []
    model.rowsInserted.connect(lambda _p, first, last: events.append(("insert", first, last)))
    model.rowsRemoved.connect(lambda _p, first, last: events.append(("remove", first, last)))
    model.rowsMoved.connect(lambda *_a: events.append(("move",)))
    model.modelReset.connect(lambda: events.append(("reset",)))
    model.dataChanged.connect(lambda top, _b, roles: events.append(("changed", top.row(), tuple(roles))))
    return events


def test_identical_snapshot_changes_nothing():
    model = MeetingRowsModel()
    model.replace(rows("a", "b"))
    events = record(model)
    model.replace(rows("a", "b"))
    assert events == []


def test_field_change_notifies_only_that_row_and_role():
    model = MeetingRowsModel()
    model.replace(rows("a", "b"))
    events = record(model)
    model.replace(rows("a", "b", b=True))
    hand = next(r for r, n in model.roleNames().items() if bytes(n.data()) == b"hand")
    assert events == [("changed", 1, (hand,))]


def test_inserts_removes_and_moves_without_reset():
    model = MeetingRowsModel()
    model.replace(rows("a", "b", "c"))
    events = record(model)
    model.replace(rows("c", "a", "d"))
    assert names(model) == ["c", "a", "d"]
    assert ("reset",) not in events
    assert ("remove", 1, 1) in events and ("insert", 2, 2) in events and ("move",) in events
    assert model.property("count") == 3


def test_rows_without_a_device_are_ignored():
    model = MeetingRowsModel()
    model.replace([{"name": "x"}, *rows("a")])
    assert names(model) == ["a"]
    assert model.data(model.index(5), Qt.ItemDataRole.UserRole) is None


class _Session(QObject):
    ready = Signal(bytes)
    failed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.started: list[str] = []
        self.cancelled = 0

    def start(self, value: str) -> bool:
        self.started.append(value)
        return bool(value)

    def cancel(self) -> None:
        self.cancelled += 1


class _Factory:
    def __init__(self) -> None:
        self.session = _Session()

    def create(self, *, parent=None) -> _Session:
        return self.session


class _Service(QObject):
    info_changed = Signal(object)
    snapshot_changed = Signal(object)
    info: dict = {"state": "idle"}
    snapshot: dict = {}

    @staticmethod
    def available() -> bool:
        return True


def _bridge() -> tuple[MeetingConsoleBridge, _Session]:
    factory = _Factory()
    return MeetingConsoleBridge(cast(Any, _Service()), qr_factory=cast(Any, factory)), factory.session


def test_show_qr_is_busy_until_the_image_is_ready():
    bridge, session = _bridge()
    bridge.showQr("http://192.168.18.9:8780/nbrqzd/s")
    assert session.started == ["http://192.168.18.9:8780/nbrqzd/s"]
    assert bridge.qrBusy and bridge.qrImage == "" and not bridge.qrFailed
    session.ready.emit(b"\x89PNG")
    assert not bridge.qrBusy and bridge.qrImage == "data:image/png;base64,iVBORw=="


def test_show_qr_reports_a_failure():
    bridge, session = _bridge()
    bridge.showQr("http://x/")
    session.failed.emit()
    assert bridge.qrFailed and not bridge.qrBusy and bridge.qrImage == ""


def test_clear_qr_cancels_and_forgets_the_image():
    bridge, session = _bridge()
    bridge.showQr("http://x/")
    session.ready.emit(b"png")
    changes: list[int] = []
    bridge.qrChanged.connect(lambda: changes.append(1))
    bridge.clearQr()
    assert session.cancelled == 1 and bridge.qrImage == "" and changes == [1]
    bridge.clearQr()
    assert changes == [1]  # nothing changed, no signal


def test_show_qr_without_text_fails_without_starting():
    bridge, session = _bridge()
    bridge.showQr("")
    assert session.started == []
    assert bridge.qrFailed and not bridge.qrBusy
