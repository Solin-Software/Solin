"""Own one receiving session and the items it leaves, independently of the page."""

from pathlib import Path
from shutil import rmtree
from threading import Event

from PySide6.QtCore import Property, QAbstractItemModel, QLocale, QObject, QTimer, Signal, Slot
from PySide6.QtGui import QGuiApplication

from solin.core import lan
from solin.core.color_scheme import web_theme
from solin.core.lan import LanInterface, resolve_selected_interface
from solin.core.languages import resolve_locale
from solin.core.media.assets.service import MediaAssetService
from solin.core.qr import qr_image
from solin.core.tasks import Tasks
from solin.platform.clipboard import copy_text

from ..ingest import pipeline
from ..ingest.controller import Ingest
from ..media_tree.domain import Node
from ..profiles.preferences import Preferences
from .page import render
from .rows import Received, ReceivedRows
from .server import Progress, UploadServer
from .uploads import ReceivedFile

INACTIVITY_MINUTES = 15
_NETWORK_INTERVAL = 15_000


def _networks() -> tuple[tuple[LanInterface, ...], str]:
    return lan.discover_lan_interfaces(), lan.default_address()


class Receive(QObject):
    changed = Signal()
    progressChanged = Signal()
    itemsChanged = Signal()
    presented = Signal(object)
    idle = Signal()
    _received = Signal(object)
    _progressed = Signal(object, object)

    def __init__(
        self,
        database: Path,
        settings: Preferences,
        ingest: Ingest,
        assets: MediaAssetService,
        parent: QObject,
    ):
        super().__init__(parent)
        self._folder = database.parent / "playlist_media"
        self._settings = settings
        self._ingest = ingest
        self._rows = ReceivedRows(assets, self)
        # Listener work is serialized, so a stop always follows the start it cancels.
        self._tasks = Tasks(self, concurrency=1)
        self._files = Tasks(self, concurrency=1)
        self._tasks.idle.connect(self.idle)
        self._files.idle.connect(self.idle)
        self._state = "idle"
        self._notice = ""
        self._server: UploadServer | None = None
        self._address = self._qr = ""
        self._networks: tuple[LanInterface, ...] = ()
        self._interface: LanInterface | None = None
        self._selected = ""
        self._progress = Progress()
        self._preparing: list[str] = []
        self._rejected: list[str] = []
        self._removed: tuple[int, Received] | None = None
        self._visible = self._unseen = self._closed = False
        self._received.connect(self._prepare)
        self._progressed.connect(self._advance)
        self._watch = QTimer(self, interval=_NETWORK_INTERVAL)
        self._watch.timeout.connect(self._refresh)
        self._inactivity = QTimer(self, singleShot=True, interval=INACTIVITY_MINUTES * 60_000)
        self._inactivity.timeout.connect(lambda: self._stop("inactive"))
        # Qt installs the new translation catalog after the preference changes.
        self._language = QTimer(self, singleShot=True)
        self._language.timeout.connect(self._render)
        settings.languageChanged.connect(self._language.start)
        QGuiApplication.styleHints().colorSchemeChanged.connect(self._render)
        self._page = ""

    @Slot()
    def _render(self) -> None:
        """Keep the page of an open session in the desktop language and theme."""
        if self._server:
            locale = resolve_locale(self._settings.data.options.language or QLocale.system().name())
            self._page = render(locale, web_theme())

    @Property(QAbstractItemModel, constant=True)
    def rows(self) -> ReceivedRows:
        return self._rows

    @Property(int, constant=True)
    def inactivityMinutes(self) -> int:
        return INACTIVITY_MINUTES

    @Property(str, notify=changed)
    def state(self) -> str:
        """One of idle, starting, receiving or stopping."""
        return self._state

    @Property(str, notify=changed)
    def notice(self) -> str:
        """Why receiving is off: inactive, network, offline, failed, or empty."""
        return self._notice

    @Property(str, notify=changed)
    def address(self) -> str:
        return self._address

    @Property(str, notify=changed)
    def qr(self) -> str:
        return self._qr

    @Property(list, notify=changed)
    def networks(self) -> list[dict]:
        return [
            dict(key=item.selection_key, name=item.display_name, address=str(item.ipv4_address))
            for item in self._networks
        ]

    @Property(str, notify=changed)
    def network(self) -> str:
        return self._interface.selection_key if self._interface else ""

    @Property(str, notify=changed)
    def networkName(self) -> str:
        return self._interface.display_name if self._interface else ""

    @Property(int, notify=progressChanged)
    def uploading(self) -> int:
        return self._progress.files

    @Property(str, notify=progressChanged)
    def fileName(self) -> str:
        return self._progress.name or (self._preparing[0] if self._preparing else "")

    @Property(float, notify=progressChanged)
    def fraction(self) -> float:
        return self._progress.received / self._progress.total if self._progress.total else 0.0

    @Property(bool, notify=progressChanged)
    def transferring(self) -> bool:
        """Includes files that arrived and still have to become items."""
        return bool(self._progress.files or self._preparing)

    @Property(list, notify=itemsChanged)
    def rejected(self) -> list[str]:
        return self._rejected

    @Property(int, notify=itemsChanged)
    def count(self) -> int:
        return len(self._rows.items)

    @Property(int, notify=itemsChanged)
    def addable(self) -> int:
        return sum(item.node is not None and not item.added for item in self._rows.items)

    @Property(str, notify=itemsChanged)
    def removedTitle(self) -> str:
        return self._removed[1].title if self._removed else ""

    @Property(bool, notify=itemsChanged)
    def unseen(self) -> bool:
        return self._unseen

    @property
    def running(self) -> bool:
        return self._server is not None or self._tasks.running or self._files.running

    @Slot(bool)
    def setVisible(self, visible: bool) -> None:
        if visible == self._visible or self._closed:
            return
        self._visible = visible
        if visible:
            self._refresh()
            if self._unseen:
                self._unseen = False
                self.itemsChanged.emit()
        self._schedule()

    def _schedule(self) -> None:
        """Watch the network while it matters. Count inactivity only when nobody is looking."""
        receiving = self._state == "receiving"
        if (receiving or self._visible) != self._watch.isActive():
            self._watch.stop() if self._watch.isActive() else self._watch.start()
        if receiving and not self._visible and not self.transferring:
            self._inactivity.start()
        else:
            self._inactivity.stop()

    def _choose(self, networks: tuple[LanInterface, ...], default: str) -> LanInterface | None:
        """The operator's choice first, then the remote-control network, then the default route."""
        remote = self._settings.remote.network_selection
        return (
            resolve_selected_interface(self._selected, networks)
            or resolve_selected_interface(remote.selection_key if remote else "", networks)
            or next((item for item in networks if str(item.ipv4_address) == default), None)
            or next(iter(networks), None)
        )

    @Slot()
    def _refresh(self) -> None:
        # A queued listener change will read the networks itself.
        if not self._closed and not self._tasks.running:
            self._tasks.start(lambda _: _networks(), self._refreshed)

    def _refreshed(self, found: tuple[tuple[LanInterface, ...], str] | None) -> None:
        if not found or self._closed:
            return
        networks, default = found
        if self._state == "receiving":
            # A saved QR code points at one address. Never move the session to another network.
            if self._interface not in networks:
                self._networks = networks
                self._stop("network")
                return
            if self._server and not self._server.is_running:
                self._stop("failed")
                return
            interface = self._interface
        elif self._state == "idle":
            interface = self._choose(networks, default)
        else:
            return
        if (networks, interface) != (self._networks, self._interface):
            self._networks, self._interface = networks, interface
            self.changed.emit()

    @Slot(str)
    def selectNetwork(self, key: str) -> None:
        if self._state == "idle" and (item := resolve_selected_interface(key, self._networks)):
            self._selected = key
            self._interface = item
            self.changed.emit()

    @Slot()
    def start(self) -> None:
        if self._state != "idle" or self._closed or self._settings.frozen:
            return
        server = self._server = UploadServer(
            self._folder,
            lambda: self._page,
            received=self._received.emit,
            progress=lambda value: self._progressed.emit(server, value),
            office=lambda: bool(self._ingest.office),
        )
        self._render()
        self._state = "starting"
        self._notice = ""

        def launch(_: Event) -> tuple[tuple[LanInterface, ...], LanInterface | None, str]:
            networks, default = _networks()
            interface = self._choose(networks, default)
            if not interface:
                return networks, None, ""
            server.start(str(interface.ipv4_address))
            return networks, interface, qr_image(server.url)

        def launched(result: tuple[tuple[LanInterface, ...], LanInterface | None, str] | None) -> None:
            if server is not self._server:
                return
            if result:
                self._networks, self._interface, self._qr = result
            if not result or not self._interface:
                self._stop("offline" if result else "failed")
                return
            self._address = server.url
            self._state = "receiving"
            self._schedule()
            self.changed.emit()

        self._tasks.start(launch, launched)
        self.changed.emit()

    @Slot()
    def stop(self) -> None:
        self._stop()

    def _stop(self, notice: str = "") -> None:
        server, self._server = self._server, None
        if not server:
            return
        self._state = "stopping"
        self._notice = notice
        self._address = self._qr = ""
        self._progress = Progress()

        def stopped(_: None) -> None:
            if not self._closed:
                self._state = "idle"
                self.changed.emit()

        self._tasks.start(lambda _: server.stop(), stopped)
        self._schedule()
        self.progressChanged.emit()
        self.changed.emit()

    @Slot(result=bool)
    def copyAddress(self) -> bool:
        return copy_text(self._address)

    @Slot()
    def dismissNotice(self) -> None:
        self._notice = ""
        self.changed.emit()

    @Slot()
    def dismissRejected(self) -> None:
        self._rejected = []
        self.itemsChanged.emit()

    @Slot(object, object)
    def _advance(self, server: UploadServer, progress: Progress) -> None:
        if server is self._server:
            self._progress = progress
            self._schedule()
            self.progressChanged.emit()

    @Slot(object)
    def _prepare(self, file: ReceivedFile) -> None:
        """The device was told the file arrived, so keep it even if the session has just ended."""
        if self._closed:
            return
        name = file.path.name
        if file.path.suffix == ".jwpub":
            self._append([Received(file.path.stem, publication=file.path)])
            return
        quality = self._settings.data.options.video_quality

        def prepare(stop: Event) -> pipeline.Batch:
            try:
                return pipeline.prepare((str(file.path),), {}, file.stage, quality, stop)
            finally:
                rmtree(file.stage, ignore_errors=True)

        def prepared(batch: pipeline.Batch | None) -> None:
            self._preparing.remove(name)
            items = _items(batch.nodes) if batch else []
            if items:
                self._append(items)
            else:
                self._rejected = [*self._rejected, name]
                self.itemsChanged.emit()
            self._schedule()
            self.progressChanged.emit()

        self._preparing.append(name)
        self._files.start(prepare, prepared)
        self._schedule()
        self.progressChanged.emit()

    def _append(self, items: list[Received]) -> None:
        self._rows.insert(len(self._rows.items), items)
        self._unseen = not self._visible
        self._schedule()
        self.itemsChanged.emit()

    @Slot(str)
    def open(self, key: str) -> None:
        """Project a media item, or choose the media of a publication."""
        if (row := self._rows.rowOf(key)) < 0:
            return
        item = self._rows.items[row]
        if item.node:
            self.presented.emit(item.node)
        elif publication := item.publication:

            def chosen(nodes: tuple[Node, ...]) -> None:
                # The selector is modal, so the item keeps its place until it is replaced.
                if (row := self._rows.rowOf(key)) >= 0:
                    self._rows.take(row)
                    self._rows.insert(row, _items(nodes))
                    self._files.start(
                        lambda _: rmtree(publication.parent, ignore_errors=True), lambda _: None
                    )
                    self.itemsChanged.emit()

            self._ingest.choose_publication(publication, chosen)

    @Slot(str)
    def add(self, key: str) -> None:
        self._offer([item for item in self._rows.items if item.key == key])

    @Slot()
    def addAll(self) -> None:
        self._offer([item for item in self._rows.items if not item.added])

    def _offer(self, items: list[Received]) -> None:
        nodes = {item.key: item.node for item in items if item.node}

        def delivered() -> None:
            self._rows.mark_added(frozenset(nodes))
            self.itemsChanged.emit()

        self._ingest.offer(tuple(nodes.values()), delivered=delivered)

    @Slot(str)
    def remove(self, key: str) -> None:
        if (row := self._rows.rowOf(key)) >= 0:
            # Files stay until the next startup, so undo and playback never race a deletion.
            self._removed = row, self._rows.take(row)
            self.itemsChanged.emit()

    @Slot(result=str)
    def undo(self) -> str:
        if not self._removed:
            return ""
        (row, item), self._removed = self._removed, None
        self._rows.insert(min(row, len(self._rows.items)), [item])
        self.itemsChanged.emit()
        return item.key

    @Slot()
    def dismissRemoved(self) -> None:
        self._removed = None
        self.itemsChanged.emit()

    def close(self) -> None:
        if self._closed:
            return
        self._stop()
        self._closed = True
        self._watch.stop()
        self._inactivity.stop()
        self._files.close()

    def shutdown(self) -> None:
        self.close()
        self._tasks.shutdown(cancel_pending=False)
        self._files.shutdown()


def _items(nodes: tuple[Node, ...]) -> list[Received]:
    return [Received(node.title, node) for node in nodes if node.kind == "media" and not node.unsupported]
