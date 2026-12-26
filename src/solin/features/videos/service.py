"""Session-owned video catalog. Network and database operations run on workers."""

from dataclasses import replace
from functools import partial
from pathlib import Path
from time import time

from PySide6.QtCore import QObject, Signal, Slot

from solin.core.jw.videos import VideoSection
from solin.core.tasks import Tasks

from ..profiles.preferences import Preferences
from . import catalog, renewal, storage
from .catalog import Edition, Entry
from .renewal import Renewal

_CONCURRENCY = 4


class VideoLibrary(QObject):
    """Nothing loads before the first open. Saved sections appear first and remain after failures."""

    changed = Signal()

    def __init__(self, database: Path, preferences: Preferences, parent: QObject):
        super().__init__(parent)
        self.tasks = Tasks(self, concurrency=_CONCURRENCY)
        self._db = database
        self._preferences = preferences
        self._active = False
        self._closed = False
        self._reading = False
        self._forced = False
        self._waiting = 0
        self._latest: tuple[Entry, ...] = ()
        self._editions: dict[str, Edition] = {}
        self.language = ""
        self.error = ""
        self.completed = 0
        self.total = 0
        preferences.mediaLanguageChanged.connect(self._select)
        preferences.languageChanged.connect(self._select)

    @property
    def refreshing(self) -> bool:
        return self._reading or self._waiting > 0

    @property
    def sections(self) -> tuple[VideoSection, ...]:
        return tuple(edition.section for edition in self._editions.values())

    def entries(self, section: str = "") -> tuple[Entry, ...]:
        """One section, or every distinct video when none is named."""
        if section:
            edition = self._editions.get(section)
            return edition.entries if edition else ()
        return catalog.merge(self._editions.values(), self._latest)

    def loaded(self, section: str) -> bool:
        edition = self._editions.get(section)
        return bool(edition and edition.fetched_at)

    def open(self) -> None:
        """Load the current language, or only the sections that are missing or out of date."""
        if self._closed:
            return
        self._active = True
        if self.language != self._preferences.media_code:
            self._select()
        elif not self.refreshing and self._stale():
            self._renew(force=False)

    def release(self) -> None:
        """Let current downloads finish. A later language change waits for the next open."""
        self._active = False

    def refresh(self) -> None:
        if self._closed or not self.language or self._waiting:
            return
        if self._reading:
            self._forced = True
        else:
            self._renew(force=True)

    @Slot()
    def _select(self) -> None:
        language = self._preferences.media_code
        if self._closed or language == self.language or not (self._active or self.language):
            return
        self.tasks.close()
        self._editions = {}
        self._latest = ()
        self._waiting = self.completed = self.total = 0
        self._forced = False
        self.error = ""
        self._reading = self._active
        self.language = language if self._active else ""
        if self._active:
            db = self._db
            self.tasks.start(lambda stop: storage.read(db, language, stop), self._restored)
        self.changed.emit()

    def _restored(self, editions: tuple[Edition, ...] | None) -> None:
        self._reading = False
        self._editions = {edition.section.key: edition for edition in editions or ()}
        forced, self._forced = self._forced, False
        if forced or self._stale():
            self._renew(forced)
        else:
            self.changed.emit()

    def _stale(self) -> bool:
        now = time()
        return not self._editions or any(not edition.fresh(now) for edition in self._editions.values())

    def _renew(self, force: bool) -> None:
        self.error = ""
        self.completed = self.total = 0
        self._waiting = 2
        db, language = self._db, self.language
        # The newest videos fill the first page while whole sections are still on the way.
        self.tasks.start(lambda _: renewal.renew_latest(language), self._latest_ready, priority=2)
        self.tasks.start(
            lambda stop: renewal.renew_index(db, language, stop), partial(self._indexed, force), priority=1
        )
        self.changed.emit()

    def _latest_ready(self, result: Renewal[tuple[Entry, ...]] | None) -> None:
        # Optional: the sections contain the same videos and report their own failures.
        if result and result.value:
            self._latest = result.value
        self._settle()

    def _indexed(self, force: bool, result: Renewal[tuple[VideoSection, ...]] | None) -> None:
        self._report(result)
        if result and result.value:
            now = time()
            previous, self._editions = self._editions, {}
            for section in result.value:
                saved = previous.get(section.key)
                edition = replace(saved, section=section) if saved else Edition(section, (), 0)
                self._editions[section.key] = edition
                if force or not edition.fresh(now):
                    self._request(edition)
        self._settle()

    def _request(self, edition: Edition) -> None:
        self.total += 1
        self._waiting += 1
        db, language, section, retained = self._db, self.language, edition.section, bool(edition.entries)
        self.tasks.start(
            lambda stop: renewal.renew_section(db, language, section, retained, stop), self._section_ready
        )

    def _section_ready(self, result: Renewal[Edition] | None) -> None:
        self._report(result)
        self.completed += 1
        if result and result.value:
            self._editions[result.value.section.key] = result.value
        self._settle()

    def _report(self, result: Renewal | None) -> None:
        self.error = self.error or (result.error if result else "unavailable")

    def _settle(self) -> None:
        self._waiting -= 1
        self.changed.emit()

    def close(self) -> None:
        self._closed = True
        self.tasks.close()
