"""Shared asynchronous JW language catalog for profile setup and active sessions."""

from pathlib import Path

from PySide6.QtCore import Property, QObject, Signal, Slot

from solin.core.languages import LANGUAGES
from solin.core.tasks import Tasks

from . import languages as source


class LanguageCatalog(QObject):
    languagesChanged = Signal()
    loaded = Signal()

    def __init__(self, cache: Path, parent: QObject):
        super().__init__(parent)
        self.tasks = Tasks(self, concurrency=1)
        self._cache = cache
        self._status = "idle"
        self._catalog = source.Catalog([], frozenset())
        self._closed = False

    @Property(list, notify=languagesChanged)
    def languages(self) -> list[dict]:
        if self._catalog.entries:
            return self._catalog.entries
        # The first profile can be created before the first successful catalog fetch.
        return [
            dict(
                code=lang.media_code,
                vernacular=lang.label,
                name=lang.aliases,
                locale=code,
                isSignLanguage=False,
            )
            for code, lang in LANGUAGES.items()
        ]

    @Property(str, notify=languagesChanged)
    def languageStatus(self) -> str:
        return self._status

    @property
    def loading(self) -> bool:
        return self._status == "loading"

    def sign_language(self, code: str) -> bool | None:
        if self._catalog.entries:
            return code in self._catalog.signs
        # Selecting a shipped interface language explicitly must also work offline.
        if any(code == language.media_code for language in LANGUAGES.values()):
            return False
        return None

    @Slot()
    def loadLanguages(self) -> None:
        if self._status == "idle":
            self._load(False)

    @Slot()
    def retryLanguages(self) -> None:
        self._load(True)

    def _load(self, force: bool) -> None:
        if self._closed or self.loading:
            return
        self._status = "loading"
        cache = self._cache
        self.tasks.start(lambda _: source.load(cache, force), self._ready)
        self.languagesChanged.emit()

    def _ready(self, catalog: source.Catalog | None) -> None:
        if catalog:
            self._catalog = catalog
        self._status = "ready" if catalog and not catalog.stale else "error"
        self.languagesChanged.emit()
        self.loaded.emit()

    def close(self) -> None:
        self._closed = True
        self.tasks.close()
