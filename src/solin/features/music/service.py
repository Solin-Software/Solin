"""Session-owned music catalogs. File, network and database operations run on workers."""

from dataclasses import replace
from functools import partial
from pathlib import Path
from time import time

from PySide6.QtCore import QObject, QTimer, Signal, Slot
from PySide6.QtGui import QGuiApplication

from solin.core.jw.language_catalog import LanguageCatalog
from solin.core.media.downloads import DownloadService
from solin.core.tasks import Tasks

from ..profiles.preferences import Preferences
from . import catalog, storage
from .catalog import Section, Snapshot

_RETRY_SECONDS = 30 * 60
# QTimer accepts a signed 32-bit millisecond interval. Re-arm for longer deadlines.
_MAX_INTERVAL_MS = 2_147_483_647


class MusicLibrary(QObject):
    changed = Signal(object, object)  # Section, Snapshot or None on invalidation

    def __init__(
        self,
        database: Path,
        preferences: Preferences,
        languages: LanguageCatalog,
        downloads: DownloadService,
        parent: QObject,
    ):
        super().__init__(parent)
        self.tasks = Tasks(self, concurrency=3)
        self._db = database
        self._preferences = preferences
        self._languages = languages
        self._downloads = downloads
        self._started = False
        self._language_failed = False
        self._closed = False
        self._selection: tuple[str, str, bool | None] | None = None
        self._snapshots: dict[Section, Snapshot] = {}
        self._reading: set[Section] = set()
        self._forced: set[Section] = set()
        self._due: dict[Section, float] = {}
        self._timer = QTimer(self, singleShot=True)
        self._timer.timeout.connect(self._check_due)
        preferences.mediaLanguageChanged.connect(self._select)
        preferences.languageChanged.connect(self._select)
        languages.loaded.connect(self._select)
        app = QGuiApplication.instance()
        if isinstance(app, QGuiApplication):
            app.applicationStateChanged.connect(self._check_due)

    def start(self) -> None:
        self._started = True
        self._select()

    @Slot()
    def _select(self) -> None:
        if not self._started or self._closed:
            return
        language = self._preferences.media_code
        fallback = self._preferences.interface_media_code
        signing = self._languages.sign_language(language)
        if signing is None:
            self._languages.loadLanguages()
        selection = language, fallback, signing
        if self._selection == selection and (self._snapshots or self._languages.loading):
            return
        if not self._selection or self._selection[:2] != selection[:2]:
            self._forced.clear()
        self._selection = selection
        self._language_failed = False
        self.tasks.close()
        self._timer.stop()
        self._due.clear()
        self._reading.clear()
        previous, self._snapshots = self._snapshots, {}
        for section in previous:
            self.changed.emit(section, None)
        if signing is None:
            if not self._languages.loading:
                db = self._db
                self.tasks.start(lambda _: storage.known_signing(db, language), self._load)
            return
        self._load(signing)

    def _load(self, signing: bool | None) -> None:
        if self._closed or self._selection is None:
            return
        language, _, _ = self._selection
        if signing is None:
            # Never classify an unknown language as spoken after a failed language lookup.
            self._language_failed = True
            self._timer.start(_RETRY_SECONDS * 1000)
            return
        db = self._db
        for section in Section:
            if signing and section == Section.AUDIO:
                self._forced.discard(section)
                continue
            key = section.key(language, signing)
            self._snapshots[section] = Snapshot(key, None, refreshing=True)
            self._reading.add(section)
            self.tasks.start(
                lambda _, k=key: catalog.cached(db, k),
                partial(self._loaded, section),
            )

    @property
    def language_unavailable(self) -> bool:
        """Only a completed, unsuccessful language lookup is a failure."""
        return self._language_failed and not self._languages.loading

    @property
    def available_sections(self) -> tuple[Section, ...] | None:
        """Supported modalities, or None until the requested language can be classified."""
        return tuple(self._snapshots) if self._snapshots else None

    def snapshot(self, section: Section) -> Snapshot | None:
        return self._snapshots.get(section)

    def refresh(self, section: Section | None = None) -> None:
        """Force one section or all available sections, coalescing work already on the network."""
        if self._closed or not self._started:
            return
        if not self._snapshots:
            self._forced.update((section,) if section is not None else Section)
            if not self.tasks.running:
                self._languages.retryLanguages()
            return
        for target in (section,) if section is not None else tuple(self._snapshots):
            if target in self._reading:
                self._forced.add(target)
            elif (current := self.snapshot(target)) and not current.refreshing:
                self._request(target, current)

    def _loaded(self, section: Section, result: Snapshot | None) -> None:
        self._reading.remove(section)
        forced = section in self._forced
        self._forced.discard(section)
        current = result or self._snapshots[section]
        if forced or current.fallback or not current.edition or not catalog.fresh(current.edition, time()):
            self._request(section, current)
        else:
            self._complete(section, current)

    def _request(self, section: Section, current: Snapshot) -> None:
        self._due.pop(section, None)
        self._snapshots[section] = replace(current, refreshing=True, error="")
        db = self._db
        fallback = section.key(self._preferences.interface_media_code, False)
        self.tasks.start(
            lambda stop: catalog.renew(db, current, fallback, stop), partial(self._complete, section)
        )
        self.changed.emit(section, self._snapshots[section])

    def _complete(self, section: Section, result: Snapshot | None) -> None:
        if result is None:
            result = replace(self._snapshots[section], refreshing=False, error="unavailable")
        self._snapshots[section] = result
        self._due[section] = (
            result.edition.fetched_at + catalog.LIFETIME
            if result.edition and not result.error
            else time() + _RETRY_SECONDS
        )
        self._schedule()
        self.changed.emit(section, result)

    def _schedule(self) -> None:
        if self._due:
            delay = min(self._due.values()) - time()
            self._timer.start(min(_MAX_INTERVAL_MS, max(1, int(delay * 1000))))

    @Slot()
    def _check_due(self) -> None:
        if self._closed or not self._started:
            return
        if not self._snapshots and not self.tasks.running and not self._languages.loading:
            self._languages.retryLanguages()
            return
        now = time()
        for section, deadline in tuple(self._due.items()):
            if deadline <= now or deadline > now + catalog.LIFETIME:
                self.refresh(section)
        self._schedule()

    def download(self, section: Section, track_key: str, *, owner: str) -> bool:
        current = self.snapshot(section)
        if not current or not current.collection:
            return False
        for track in current.collection.tracks:
            if track.key == track_key:
                file = catalog.download_item(track, self._preferences.data.options.video_quality)
                self._downloads.request(file.url, owner=owner, title=file.title, checksum=file.checksum)
                return True
        return False

    def download_all(self, section: Section, *, owner: str) -> bool:
        current = self.snapshot(section)
        if not current or not current.collection:
            return False
        preferred = self._preferences.data.options.video_quality
        items = tuple(catalog.download_item(track, preferred) for track in current.collection.tracks)
        self._downloads.request_batch(owner, items)
        return True

    def close(self) -> None:
        self._closed = True
        self._timer.stop()
        self._snapshots.clear()
        self.tasks.close()
