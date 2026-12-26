"""Keep reads ordered relative to refreshes without waiting on the network."""

from functools import partial
from pathlib import Path

from PySide6.QtCore import Property, QObject, QTimer, Signal, Slot

from solin.core.http_tasks import HttpRequest
from solin.core.tasks import Tasks

from . import notices, storage


class Inbox(QObject):
    changed = Signal()
    statusChanged = Signal()

    def __init__(self, path: Path, disk: Tasks, parent: QObject, *, automatic: bool):
        super().__init__(parent)
        self._path = path
        self._disk = disk
        self._network = Tasks(self, concurrency=1)
        self._request: HttpRequest | None = None
        self._delay = QTimer(self, singleShot=True, interval=1500)
        self._delay.timeout.connect(self.refresh)
        self._automatic = automatic
        self._generation = 0
        self._profile = self._language = self._installation = ""
        self._items: list[dict] = []
        self._busy = self._failed = False

    def bind(self, profile: str, language: str, installation: str) -> None:
        self._generation += 1
        if self._request:
            self._request.cancel()
            self._request = None
        self._delay.stop()
        self._profile, self._language, self._installation = profile, language, installation
        self._busy = self._failed = False
        self._items = []
        self.changed.emit()
        self.statusChanged.emit()
        if profile:
            self._sync()
            if self._automatic:
                self._delay.start()

    @Property(list, notify=changed)
    def items(self) -> list[dict]:
        return self._items

    @Property(int, notify=changed)
    def unread(self) -> int:
        return sum(not row["seen"] for row in self._items)

    @Property(bool, notify=statusChanged)
    def busy(self) -> bool:
        return self._busy

    @Property(bool, notify=statusChanged)
    def failed(self) -> bool:
        return self._failed

    @Slot(str)
    def markRead(self, key: str) -> None:
        if keys := tuple(
            row["key"] for row in self._items if not row["seen"] and (not key or row["key"] == key)
        ):
            self._sync(read=keys)

    def _sync(
        self, *, incoming: tuple[notices.Notice, ...] = (), read: tuple[str, ...] = (), fetched: bool = False
    ) -> None:
        profile, generation, path = self._profile, self._generation, self._path

        def done(rows: list[dict] | None) -> None:
            if generation != self._generation:
                return
            if rows is not None and self._items != rows:
                self._items = rows
                self.changed.emit()
            if fetched:
                self._busy = False
            if fetched or rows is None:
                self._failed = rows is None
                self.statusChanged.emit()

        self._disk.start(lambda _: storage.inbox(path, profile, incoming=incoming, read=read), done)

    @Slot()
    def refresh(self) -> None:
        if self._busy or not self._profile:
            return
        self._delay.stop()
        self._busy, self._failed = True, False
        self.statusChanged.emit()
        installation, language = self._installation, self._language

        def received(rows: tuple[notices.Notice, ...] | None) -> None:
            self._request = None
            if rows is None:
                self._busy, self._failed = False, True
                self.statusChanged.emit()
            else:
                self._sync(incoming=rows, fetched=True)

        self._request = HttpRequest(
            self._network, partial(notices.fetch, installation, language), received, timeout=8
        )

    def shutdown(self) -> None:
        self._delay.stop()
        if self._request:
            self._request.cancel()
        self._network.shutdown()
