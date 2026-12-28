"""Project profile preferences onto connected displays and the independent preview window."""

from enum import StrEnum
from typing import TYPE_CHECKING

from PySide6.QtCore import Property, QObject, QSize, Signal, Slot
from PySide6.QtGui import QWindow

from .displays import DisplayTopology

if TYPE_CHECKING:
    from ..profiles.preferences import Preferences


class OutputStatus(StrEnum):
    HIDDEN = "hidden"
    READY = "ready"
    WAITING = "waiting"
    OFFLINE = "offline"
    FAILED = "failed"


class Monitors(QObject):
    changed = Signal()
    statusChanged = Signal()
    takeoverRequested = Signal(str, str)

    def __init__(self, settings: "Preferences", parent: QObject, topology: DisplayTopology | None = None):
        super().__init__(parent)
        self._settings = settings
        self._topology = topology or DisplayTopology(self)
        self._topology.changed.connect(self._refresh)
        self._displays = self._topology.secondary()
        self._status: dict[str, OutputStatus] = {}
        settings.monitorAllocationsChanged.connect(self._refresh)
        settings.windowedPreviewChanged.connect(self._refresh)

    @Slot()
    def _refresh(self) -> None:
        self._displays = self._topology.secondary()
        if retired := self._status.keys() - self.active_handles():
            for handle in retired:
                del self._status[handle]
            self.statusChanged.emit()
        self.changed.emit()

    def active_handles(self) -> list[str]:
        handles = self.handles_for("media")
        if self.windowed:
            handles.append("windowed")
        return handles

    def handles_for(self, owner: str) -> list[str]:
        return [d.handle for d in self._displays if self._settings.monitor_owner(d.key) == owner]

    def present_clock(self, handle: str, window: QWindow) -> bool:
        if handle == "floating":
            return self._topology.place_preview(window)
        return handle in self.handles_for("timer") and self._topology.place(handle, window)

    def output_size(self) -> QSize:
        for display in self._displays:
            if self._settings.monitor_owner(display.key) == "media":
                return QSize(display.width, display.height)
        return QSize()

    @Property(list, notify=changed)
    def screens(self) -> list[dict[str, object]]:
        return self.screen_rows()

    def screen_rows(self) -> list[dict[str, object]]:
        return [
            dict(
                handle=d.handle,
                name=d.name,
                width=d.width,
                height=d.height,
                owner=self._settings.monitor_owner(d.key),
            )
            for d in self._displays
        ]

    @Property(list, notify=changed)
    def outputs(self) -> list[str]:
        return self.active_handles()

    @Property(bool, notify=changed)
    def windowed(self) -> bool:
        return self._settings.data.options.windowed_preview

    @Slot(bool)
    def setWindowed(self, active: bool) -> None:
        self._settings.set_windowed_preview(active)

    @property
    def has_usable_output(self) -> bool:
        """Window demand survives the loss of a renderer's GPU connections."""
        return any(
            state in (OutputStatus.READY, OutputStatus.WAITING, OutputStatus.OFFLINE)
            for state in self._status.values()
        )

    @Property(list, notify=statusChanged)
    def failures(self) -> list[str]:
        return sorted(
            handle
            for handle, state in self._status.items()
            if state in (OutputStatus.FAILED, OutputStatus.OFFLINE)
        )

    @Property(list, notify=statusChanged)
    def waiting(self) -> list[str]:
        return sorted(handle for handle, state in self._status.items() if state == OutputStatus.WAITING)

    @Slot(str, str)
    def reportStatus(self, handle: str, status: str) -> None:
        if handle not in self.active_handles():
            return
        state = OutputStatus(status)
        if self._status.get(handle) != state:
            self._status[handle] = state
            self.statusChanged.emit()

    @Slot(str, QObject, result=bool)
    def present(self, handle: str, window: QObject) -> bool:
        if not isinstance(window, QWindow) or handle not in self.active_handles():
            return False
        if handle == "windowed":
            return self._topology.place_preview(window)
        return self._topology.place(handle, window)

    def assign(self, handle: str, owner: str, *, replace: str = "") -> bool:
        """Both consumers use the same conflict check, including deferred confirmations."""
        for display in self._displays:
            if display.handle != handle:
                continue
            current = self._settings.monitor_owner(display.key)
            if replace and replace != current:
                return False
            if current != "off" and owner != current and replace != current:
                return False
            return self._settings.set_monitor_owners((display.key,), owner)
        return False

    @Slot(str, bool)
    def setMedia(self, handle: str, active: bool) -> None:
        if active:
            for display in self._displays:
                if display.handle == handle and self._settings.monitor_owner(display.key) == "timer":
                    self.takeoverRequested.emit(handle, display.name)
                    return
            self.assign(handle, "media")
        else:
            self.assign(handle, "off", replace="media")

    @Slot(str)
    def confirmTakeover(self, handle: str) -> None:
        self.assign(handle, "media", replace="timer")

    @Slot(bool, result=bool)
    def setAll(self, active: bool) -> bool:
        keys = tuple(d.key for d in self._displays if self._settings.monitor_owner(d.key) != "timer")
        return self._settings.set_monitor_owners(keys, "media" if active else "off")

    def toggle_projection_screens(self) -> bool:
        return self.setAll(not self.handles_for("media"))
