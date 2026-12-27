"""Profile-scoped catalog with a serialized writer and lazily loaded trees."""

from collections.abc import Callable
from functools import partial
from threading import Event

from PySide6.QtCore import Property, QObject, QUrl, Signal, Slot

from solin.core.media.assets.service import MediaAssetService
from solin.core.media.catalog import MediaCatalog
from solin.core.media.downloads import DownloadService
from solin.core.tasks import Tasks

from ..library.matching import search_key
from ..media_tree.controller import MediaTree
from ..media_tree.domain import Node, Policy
from ..media_tree.transfers import REMOTE, CacheInspection, Transfer
from .repository import CatalogCommand, CatalogResult, Entry


class PlaylistCatalog(QObject):
    changed = Signal()
    opened = Signal(QObject)
    failed = Signal(str)
    saved = Signal(bool)
    importing = Signal(object)
    exporting = Signal(object, object)

    def __init__(
        self,
        profile: str,
        factory: Callable[[str, Policy], MediaTree],
        assets: MediaAssetService,
        downloads: DownloadService,
        catalog: MediaCatalog,
        parent: QObject,
    ):
        super().__init__(parent)
        self.profile = profile
        self._factory = factory
        self._assets = assets
        self._downloads = downloads
        self.tasks = Tasks(self, concurrency=1)
        self._media = catalog
        self._checks: dict[str, Event] = {}
        self._sources: dict[str, frozenset[tuple[str, str]]] = {}
        self._states: dict[str, Transfer] = {}
        downloads.changed.connect(self._transfer)
        self.items: dict[str, Entry] = {}
        self._trees: dict[str, MediaTree] = {}
        self._selected = ""
        self._query = ""
        self._pending: CatalogCommand | None = None
        self._dirty = False
        self.frozen = False

    def refresh(self, success: bool = True) -> None:
        raise NotImplementedError

    def invalidate(self, key: str) -> None:
        if tree := self._trees.pop(key, None):
            self._sources.pop(key, None)
            if check := self._checks.pop(key, None):
                check.set()
            tree.freeze(True, True)

    @Property(bool, notify=changed)
    def busy(self) -> bool:
        return self._pending is not None

    @Property(QObject, notify=changed)
    def current(self) -> MediaTree | None:
        return self._trees.get(self._selected)

    @Property(str, notify=changed)
    def title(self) -> str:
        return self.items[self._selected].name if self._selected in self.items else ""

    @Property(bool, notify=changed)
    def hasTemporary(self) -> bool:
        return any(item.temporary for item in self.items.values())

    @Property(bool, notify=changed)
    def temporary(self) -> bool:
        return self._selected in self.items and self.items[self._selected].temporary

    def _entry_details(self, key: str) -> dict[str, str]:
        return {}

    @Property(list, notify=changed)
    def entries(self) -> list[dict]:
        return self.matching(self._query)

    def matching(self, query: str) -> list[dict]:
        """Describe the entries whose name contains a normalized query."""
        values = []
        for entry in self.items.values():
            if query not in search_key(entry.name):
                continue
            cover = entry.cover
            url = (
                self._assets.url(cover.path, cover.media_type, artwork=cover.artwork).toString()
                if cover and not cover.pending
                else ""
            )
            values.append(
                dict(
                    context=entry.context,
                    name=entry.name,
                    count=entry.count,
                    temporary=entry.temporary,
                    kind=cover.media_type if cover else "",
                    thumbnail=url,
                    **self._entry_details(entry.context),
                )
            )
        return values

    @Slot(str)
    def search(self, value: str) -> None:
        self._query = search_key(value)
        self.changed.emit()

    def destination(self, key: str) -> MediaTree:
        if key not in self.items:
            raise ValueError("Unknown playlist")
        if key not in self._trees:
            store = self._factory(key, Policy(frozenset({"video"})))
            self._trees[key] = store
            store.saved.connect(self.refresh)
            store.stateChanged.connect(partial(self._inspect, key))
            store.downloadRequested.connect(partial(self._download, key))
        tree = self._trees[key]
        tree.load()
        return tree

    def _download(self, key: str, occurrence: str) -> None:
        node = self._trees[key].tree.by_id[occurrence]
        self._downloads.request(node.path, title=node.title, checksum=node.details.checksum)

    def _inspect(self, key: str) -> None:
        store = self._trees.get(key)
        if not store or not store.ready or self.frozen:
            return
        tree = store.tree
        sources = frozenset(
            (url, tree.by_id[occurrence].details.checksum.lower())
            for url, keys in tree.remote_keys.items()
            for occurrence in keys
        )
        if self._sources.get(key) == sources:
            return
        self._sources[key] = sources
        if old := self._checks.pop(key, None):
            old.set()
        for url in tree.remote_keys:
            if state := self._states.get(url):
                store.transfer(url, state)
        inspection = CacheInspection(self._states, sources)
        if not inspection.pending:
            return

        def available(results: dict[str, Transfer] | None) -> None:
            self._checks.pop(key, None)
            for url, hit in inspection.current(self._states, results or {}):
                self._publish(url, hit)

        catalog = self._media
        self._checks[key] = self.tasks.start(lambda _: inspection.lookup(catalog), available)

    @Slot(str, str, float, str, str)
    def _transfer(self, url: str, state: str, progress: float, path: str, checksum: str) -> None:
        status = self._states.get(url, REMOTE).advance(state, progress, path, checksum)
        self._publish(url, status)

    def _publish(self, url: str, status: Transfer) -> None:
        if status.state == "remote":
            self._states.pop(url, None)
        else:
            self._states[url] = status
        for store in self._trees.values():
            if url in store.tree.remote_keys:
                store.transfer(url, status)

    def removed(self, paths: frozenset[str]) -> None:
        for url, status in tuple(self._states.items()):
            if status.path in paths:
                self._transfer(url, "remote", 0.0, "", "")

    @Slot(str)
    def open(self, key: str) -> None:
        if self.frozen or key not in self.items or self._pending:
            return
        tree = self.destination(key)
        self._selected = key
        self.changed.emit()
        self.opened.emit(tree)

    @Slot("QList<QUrl>")
    def importFiles(self, urls: list[QUrl]) -> None:
        self.importing.emit(tuple(x.toLocalFile() for x in urls if x.isLocalFile()))

    @Slot(str, QUrl)
    def exportFile(self, key: str, url: QUrl) -> None:
        if url.isLocalFile() and key in self.items:
            self.exporting.emit(self.items[key], url.toLocalFile())


class Playlists(PlaylistCatalog):
    def __init__(
        self,
        profile: str,
        submit: Callable[[CatalogCommand], None],
        factory: Callable[[str, Policy], MediaTree],
        assets: MediaAssetService,
        downloads: DownloadService,
        catalog: MediaCatalog,
        parent: QObject,
    ):
        super().__init__(profile, factory, assets, downloads, catalog, parent)
        self._submit = submit
        self.folders: PlaylistCatalog | None = None

    @Property(QObject, constant=True)
    def linked(self) -> PlaylistCatalog | None:
        return self.folders

    def start(self) -> None:
        self._submit(CatalogCommand(self.profile, "start"))

    def refresh(self, success: bool = True) -> None:
        if self._pending:
            self._dirty = True
        elif success and not self.frozen:
            self._submit(CatalogCommand(self.profile))

    @Slot(str, str, str)
    def change(self, action: str, key: str, name: str) -> None:
        if action == "save" and not key:
            key = self._selected
        if action == "create":
            self.create(name, ())
        elif key in self.items and action in {"rename", "remove", "save"}:
            self._write(CatalogCommand(self.profile, action, key, name, revision=self.items[key].revision))

    def create(self, name: str, nodes: tuple[Node, ...], temporary: bool = False) -> bool:
        return self._write(
            CatalogCommand(self.profile, "create", name=name, nodes=nodes, temporary=temporary)
        )

    def import_lists(self, records: tuple[tuple[str, tuple[Node, ...]], ...]) -> None:
        self._write(CatalogCommand(self.profile, "import", imports=records))

    def _write(self, command: CatalogCommand) -> bool:
        if self.frozen or self._pending:
            self.failed.emit("busy")
            return False
        self._pending = command
        self.changed.emit()
        self._submit(command)
        return True

    @Slot(object)
    def completed(self, result: CatalogResult) -> None:
        command = result.command
        if command.profile != self.profile:
            return
        editing = command is self._pending
        if editing:
            self._pending = None
        if result.error:
            self.failed.emit(result.error)
        else:
            self.items = {entry.context: entry for entry in result.entries}
            if command.action == "remove":
                self.invalidate(result.context)
        self.changed.emit()
        if editing:
            if not result.error and (
                command.action == "create" or (command.action == "import" and len(command.imports) == 1)
            ):
                self.open(result.context)
            if self._dirty or result.error == "conflict":
                self._dirty = False
                self.refresh()
            self.saved.emit(not result.error)
