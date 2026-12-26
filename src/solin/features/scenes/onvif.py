"""Transient camera search and stream or control selection for one editor dialog."""

from collections.abc import Callable
from threading import Event
from typing import Literal

from PySide6.QtCore import Property, QObject, Signal, Slot

from solin.core.cameras import onvif_discovery
from solin.core.cameras.ptz.engine import PtzCancellation, PtzCancelledError
from solin.core.tasks import Tasks

type _Rows = list[dict[str, str]]


class OnvifDiscovery(QObject):
    changed = Signal()

    def __init__(self, parent: QObject, tasks: Tasks):
        super().__init__(parent)
        self._tasks = tasks
        self._pending: tuple[PtzCancellation, Event] | None = None
        self._devices: _Rows = []
        self._streams: _Rows = []
        self._controls: _Rows = []
        self._error = ""
        self._closed = False
        parent.destroyed.connect(self.close)

    @Property(bool, notify=changed)
    def busy(self) -> bool:
        return self._pending is not None

    @Property(str, notify=changed)
    def error(self) -> str:
        return self._error

    @Property(list, notify=changed)
    def devices(self) -> _Rows:
        return [row.copy() for row in self._devices]

    @Property(list, notify=changed)
    def streams(self) -> _Rows:
        return [row.copy() for row in self._streams]

    @Property(list, notify=changed)
    def controls(self) -> _Rows:
        return [row.copy() for row in self._controls]

    @Slot(str, result=str)
    def streamHost(self, uri: str) -> str:
        return onvif_discovery.stream_host(uri)

    @Slot(str)
    def search(self, target: str) -> None:
        self._start("devices", lambda cancel: onvif_discovery.search(target, cancel))

    @Slot(str, str, str)
    def connectDevice(self, endpoint: str, username: str, password: str) -> None:
        self._start("streams", lambda cancel: onvif_discovery.streams(endpoint, username, password, cancel))

    @Slot(str, str, str)
    def loadControls(self, endpoint: str, username: str, password: str) -> None:
        self._start(
            "controls", lambda cancel: onvif_discovery.ptz_profiles(endpoint, username, password, cancel)
        )

    def _start(
        self, target: Literal["devices", "streams", "controls"], request: Callable[[PtzCancellation], _Rows]
    ) -> None:
        if self._closed:
            return
        searching = target == "devices"
        self._clear(devices=searching)
        cancel = PtzCancellation()

        def run(_: Event) -> tuple[_Rows, str]:
            # Keep exceptions (and any credentials in their context) out of Tasks' logs.
            try:
                return request(cancel), ""
            except PtzCancelledError:
                return [], ""
            except onvif_discovery.DiscoveryError as exc:
                return [], exc.code
            except Exception:  # noqa: BLE001 - sanitize unexpected transport failures
                return [], "onvif_discovery_unavailable" if searching else "onvif_query_failed"

        def done(result: tuple[_Rows, str]) -> None:
            self._pending = None
            rows, self._error = result
            if searching:
                self._devices = rows
            elif target == "controls":
                self._controls = rows
            else:
                self._streams = rows
            self.changed.emit()

        self._pending = cancel, self._tasks.start(run, done)
        self.changed.emit()

    def _clear(self, *, devices: bool) -> None:
        if self._pending:
            cancel, stop = self._pending
            self._pending = None
            stop.set()  # Tasks also discards completions already queued for GUI delivery.
            cancel.cancel()
        if devices:
            self._devices = []
        self._streams = []
        self._controls = []
        self._error = ""

    @Slot()
    def reset(self) -> None:
        if self._pending or self._devices or self._streams or self._controls or self._error:
            self._clear(devices=True)
            self.changed.emit()

    @Slot()
    def close(self) -> None:
        self._closed = True
        self.reset()
