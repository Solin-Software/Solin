"""Music catalog policy and worker operations. Each edition belongs to its actual language."""

import sqlite3
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from threading import Event
from time import time

from solin.core.jw import music
from solin.core.jw.music import MusicCollection, MusicKey, MusicTrack
from solin.core.jw.quality import choose_height
from solin.core.media.downloads import DownloadItem

from . import storage
from .storage import Edition

LIFETIME = 30 * 86400


class Section(StrEnum):
    VIDEO = "video"
    AUDIO = "audio"
    CLIPS = "clips"

    def key(self, language: str, signing: bool) -> MusicKey:
        if self == Section.CLIPS:
            return MusicKey(language, "clips", signing, signing)
        return MusicKey(language, "songs", self == Section.VIDEO, signing)


@dataclass(frozen=True, slots=True)
class Snapshot:
    requested: MusicKey
    edition: Edition | None
    refreshing: bool = False
    error: str = ""

    @property
    def collection(self) -> MusicCollection | None:
        return self.edition.collection if self.edition else None

    @property
    def fallback(self) -> bool:
        return self.collection is not None and self.collection.key.language != self.requested.language


def download_item(track: MusicTrack, preferred: int) -> DownloadItem:
    height = choose_height((v.height for v in track.variants), preferred)
    variant = next(v for v in track.variants if v.height == height)
    title = music.numbered_title(track.number, track.title)
    return DownloadItem(variant.url, title, variant.checksum)


def fresh(edition: Edition, now: float) -> bool:
    return 0 <= now - edition.fetched_at < LIFETIME


def cached(database: Path, key: MusicKey) -> Snapshot:
    return Snapshot(key, storage.read(database, key))


def renew(database: Path, current: Snapshot, fallback: MusicKey, stop: Event) -> Snapshot:
    """Never advance a primary timestamp with a fallback or overwrite a good edition on failure."""
    key = current.requested
    try:
        collection = music.fetch_music(key)
    except (OSError, ValueError) as exc:
        reason = "network" if isinstance(exc, OSError) else "unavailable"
        if stop.is_set() or key == fallback or (current.edition and not current.fallback):
            return Snapshot(key, current.edition, error=reason)
        saved = storage.read(database, fallback) or current.edition
        if saved and fresh(saved, time()):
            return Snapshot(key, saved, error=reason)
        alternative = renew(database, Snapshot(fallback, saved), fallback, stop)
        return Snapshot(key, alternative.edition, error=reason)
    if stop.is_set():
        return current
    edition = Edition(collection, time())
    try:
        storage.save(database, edition, stop)
    except (sqlite3.Error, OSError, ValueError):
        return Snapshot(key, current.edition, error="storage")
    return Snapshot(key, edition)
