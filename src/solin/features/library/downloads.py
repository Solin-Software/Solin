"""One managed inventory for Library, Settings and shared file invalidation."""

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event
from urllib.parse import unquote, urlsplit

from PySide6.QtCore import Property, QObject, QUrl, Signal, Slot

from solin.core.media import cache
from solin.core.media.catalog import MediaCatalog
from solin.core.media.deletion import FileIdentity
from solin.core.media.publication_assets import PublicationAssetStore
from solin.core.tasks import Tasks

from .matching import NameKey, name_key, search_key


@dataclass(frozen=True, slots=True)
class Download:
    key: str
    title: str
    kind: str
    filename: str
    identity: FileIdentity
    title_key: str = field(init=False, repr=False)
    filename_key: str = field(init=False, repr=False)
    order: tuple[NameKey, str] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        # Build the search index once, on the inventory worker.
        object.__setattr__(self, "title_key", search_key(self.title))
        object.__setattr__(self, "filename_key", search_key(self.filename))
        object.__setattr__(self, "order", (name_key(self.title_key), self.key))

    @property
    def path(self) -> str:
        return str(self.identity.path)

    @property
    def size(self) -> int:
        return self.identity.size

    @property
    def modified(self) -> int:
        return self.identity.modified

    @property
    def cached(self) -> cache.CachedMedia | None:
        return self.identity if isinstance(self.identity, cache.CachedMedia) else None

    @classmethod
    def from_cache(cls, item: cache.CachedMedia) -> "Download":
        name = Path(unquote(urlsplit(item.url).path)).name if item.url else item.path.name
        return cls(item.path.name, item.title, item.media_type, name, item)


type Inventory = dict[str, Download]
type Completion = Callable[[int, int], None]
_ERRORS = (OSError, sqlite3.Error, ValueError)


class SharedDownloads(QObject):
    changed = Signal()
    batchRemoved = Signal(object)
    reloaded = Signal(object)
    published = Signal(object)

    def __init__(self, database: Path, parent: QObject, *, include_images: bool = False):
        super().__init__(parent)
        self.tasks = Tasks(self, concurrency=1)
        self._catalog = MediaCatalog(database)
        self._images = PublicationAssetStore(database) if include_images else None
        self._items: Inventory = {}
        self._pending: set[Path] = set()
        self._busy = False
        self._reload_due = False
        self._failed = False
        self._closed = False
        self.tasks.idle.connect(self._publish_pending)

    @property
    def includes_images(self) -> bool:
        return self._images is not None

    @Property(list, notify=changed)
    def entries(self) -> list[dict]:
        # Only Settings requests the full list. Library reads roles on demand.
        return [
            dict(
                key=item.key,
                label=item.title,
                size=item.size,
                source=QUrl.fromLocalFile(item.path) if item.kind == "image" else QUrl(),
            )
            for item in sorted(self._items.values(), key=lambda item: item.order)
        ]

    @Property(bool, notify=changed)
    def busy(self) -> bool:
        return self._busy

    @Property(bool, notify=changed)
    def failed(self) -> bool:
        return self._failed

    @Slot()
    def reload(self) -> None:
        if self._busy:
            self._reload_due = True
        else:
            self._run(())

    @Slot(str)
    def remove(self, key: str) -> None:
        if item := self._items.get(key):
            self._run((item,))

    def remove_many(self, selected: tuple[Download, ...], done: Completion) -> None:
        if not selected or self._closed:
            return
        if self._busy or any(self._items.get(item.key) != item for item in selected):
            done(0, len(selected))
            return
        self._run(selected, done)

    def close(self) -> None:
        self._closed = True
        self._pending.clear()
        self.tasks.close()

    def ready(self, path: str) -> None:
        target = Path(path)
        if not self._closed and target.parent == self._catalog.downloads:
            self._pending.add(target)
            self._publish_pending()

    @Slot()
    def _publish_pending(self) -> None:
        if self._closed or not self._pending or self.tasks.running:
            return
        paths, self._pending = self._pending, set()

        def work(stop: Event) -> Inventory:
            updates = {}
            for path in paths:
                if stop.is_set():
                    break
                if item := cache.published_download(self._catalog, path):
                    updates[path.name] = Download.from_cache(item)
            return updates

        def done(result: Inventory | None) -> None:
            if result is None:
                self._failed = True
                self.changed.emit()
                return
            updates = {key: item for key, item in result.items() if self._items.get(key) != item}
            if updates:
                self._items.update(updates)
                self.published.emit(updates)
                self.changed.emit()

        self.tasks.start(work, done)

    def _scan(self, stop: Event) -> Inventory:
        items = [
            Download.from_cache(item) for item in cache.list_cached_media(self._catalog.database, stop.is_set)
        ]
        if self._images and not stop.is_set():
            for image in self._images.list_items():
                if stop.is_set():
                    break
                key = "image:" + self._images.asset_id(image.path)
                if image.identity:
                    items.append(Download(key, image.display_title, "image", image.filename, image.identity))
        return {item.key: item for item in items}

    def _delete(self, item: Download) -> bool:
        if item.cached:
            return cache.delete_cached_media(self._catalog.database, item.cached)
        return bool(self._images and self._images.remove(item.path, expected=item.identity))

    def _run(self, selected: tuple[Download, ...], complete: Completion | None = None) -> None:
        if self._closed or self._busy:
            return
        self._busy = True
        self._pending.clear()
        deleted: list[Download] = []

        def work(stop: Event) -> Inventory | None:
            for item in selected:
                if stop.is_set():
                    return None
                try:
                    if self._delete(item):
                        deleted.append(item)
                except _ERRORS:
                    # A protected file must not prevent removal of the other confirmed files.
                    continue
            return self._scan(stop)

        def done(result: Inventory | None) -> None:
            if result is not None:
                self._items = result
            else:
                for item in deleted:
                    self._items.pop(item.key, None)
            # Library gets per-batch feedback. Settings has one generic error state.
            self._failed = result is None or (complete is None and len(deleted) != len(selected))
            if result is not None or deleted:
                self.reloaded.emit(self._items)
            if deleted:
                self.batchRemoved.emit(frozenset(item.path for item in deleted))
            self._busy = False
            if self._reload_due:
                self._reload_due = False
                self.reload()
            if complete:
                complete(len(deleted), len(selected) - len(deleted))
            self.changed.emit()

        self.tasks.start(work, done)
        self.changed.emit()
