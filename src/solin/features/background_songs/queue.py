"""Shuffled cycles with a temporary preference for downloaded songs after failure."""

from random import shuffle

from solin.core.jw.music import MusicCollection
from solin.core.media.downloads import DownloadItem

from ..music.catalog import download_item


class SongQueue:
    def __init__(self) -> None:
        self._items: dict[str, DownloadItem] = {}
        self._pending: list[str] = []
        self._last = ""

    @property
    def urls(self) -> tuple[str, ...]:
        return tuple(item.url for item in self._items.values())

    def __bool__(self) -> bool:
        return bool(self._items)

    def replace(self, collection: MusicCollection | None) -> None:
        # Keep the remaining keys on metadata refresh, including URL changes.
        items = {track.key: download_item(track, 0) for track in collection.tracks} if collection else {}
        if self._pending:
            self._pending = [key for key in self._pending if key in items]
            additions = [key for key in items if key not in self._items]
            if additions:
                self._pending.extend(additions)
                shuffle(self._pending)
        self._items = items

    def take(self, prefer: frozenset[str] = frozenset()) -> DownloadItem:
        if not self._pending:
            self._pending = list(self._items)
            shuffle(self._pending)
            if len(self._pending) > 1 and self._pending[-1] == self._last:
                self._pending[0], self._pending[-1] = self._pending[-1], self._pending[0]
        if prefer:
            for i, key in enumerate(self._pending):
                if self._items[key].url in prefer:
                    self._pending[i], self._pending[-1] = self._pending[-1], key
                    break
        self._last = self._pending.pop()
        return self._items[self._last]
