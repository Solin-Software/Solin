"""Profile-scoped catalog with a serialized writer and lazily loaded trees."""

from collections.abc import Callable
from functools import partial
from threading import Event

from PySide6.QtCore import Property, QObject, QUrl, Signal, Slot

from solin.core.media.assets.service import MediaAssetService
from solin.core.media.catalog import MediaCatalog
from solin.core.media.downloads import DownloadService
from solin.core.tasks import Tasks

from ..ingest.resolve import cached_media
from ..library.matching import search_key
from ..media_tree.controller import MediaTree
from ..media_tree.domain import Node, Policy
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
        self._sources: dict[str, frozenset[str]] = {}
        self._states: dict[str, tuple[str, float, str]] = {}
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

    def _download(self, key: str, url: str) -> None:
        tree = self._trees[key].tree
        if node := tree.remote_source(url):
            self._downloads.request(url, title=node.title, checksum=node.details.checksum)

    def _inspect(self, key: str) -> None:
        store = self._trees.get(key)
        if not store or not store.ready or self.frozen:
            return
        urls = frozenset(store.tree.remote_keys)
        if self._sources.get(key) == urls:
            return
        self._sources[key] = urls
        if old := self._checks.pop(key, None):
            old.set()
        for url in urls:
            if state := self._states.get(url):
                store.transfer(url, *state)
        pending = urls - self._states.keys()
        if not pending:
            return

        def available(paths: dict[str, str] | None) -> None:
            self._checks.pop(key, None)
            for url, path in (paths or {}).items():
                if url not in self._states:
                    self._transfer(url, "ready", 1.0, path)

        catalog = self._media
        tree = store.tree
        self._checks[key] = self.tasks.start(
            lambda _: cached_media(
                catalog,
                ((url, node.details.checksum) for url in pending if (node := tree.remote_source(url))),
            ),
            available,
        )

    def _transfer(self, url: str, state: str, progress: float, path: str) -> None:
        if state == "remote":
            self._states.pop(url, None)
        else:
            self._states[url] = (state, progress, path)
        for store in self._trees.values():
            if url in store.tree.remote_keys:
                store.transfer(url, state, progress, path)

    def removed(self, paths: frozenset[str]) -> None:
        for url, (_, _, local) in tuple(self._states.items()):
            if local in paths:
                self._transfer(url, "remote", 0.0, "")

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
