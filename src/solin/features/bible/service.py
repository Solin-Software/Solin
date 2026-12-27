"""Session-scoped requests. Only the requested book and chapter may publish results."""

from collections.abc import Callable
from pathlib import Path
from threading import Event

from PySide6.QtCore import QObject, Signal, Slot

from solin.core.tasks import Tasks

from ..profiles.preferences import Preferences
from . import catalog, epub
from .domain import Book, Chapter


class BibleLibrary(QObject):
    """A single installation per session, shared by independent text and audio views."""

    languageChanged = Signal()
    textChanged = Signal()

    def __init__(self, database: Path, preferences: Preferences, parent: QObject):
        super().__init__(parent)
        self.tasks = Tasks(self, concurrency=3)
        self._preferences = preferences
        self.language = preferences.media_code
        self.state = ""
        preferences.languageChanged.connect(self._change_language)
        preferences.mediaLanguageChanged.connect(self._change_language)
        self._db = database
        self.root = database.parent / "bible"
        self._catalog: Event | None = None
        self._preview: Event | None = None

    @Slot()
    def _change_language(self) -> None:
        if self.language == self._preferences.media_code:
            return
        self.tasks.close()
        self.language = self._preferences.media_code
        self.state = ""
        self.languageChanged.emit()

    def cancel_preview(self) -> None:
        if self._preview:
            self._preview.set()
            self._preview = None

    def release(self) -> None:
        """An explicit publication download can finish after the dialog closes."""
        self.cancel_preview()
        if self._catalog:
            self._catalog.set()
            self._catalog = None

    def _load[T](
        self,
        cached: Callable[[], tuple[tuple[T, ...], bool]],
        fetch: Callable[[Event], tuple[T, ...]],
        publish: Callable[[tuple[T, ...] | None], None],
        refresh: bool,
    ) -> None:
        self.release()

        def request(stop: Event) -> tuple[T, ...] | None:
            try:
                return fetch(stop)
            except (OSError, ValueError):
                return None

        def restored(state: tuple[tuple[T, ...], bool] | None) -> None:
            items, fresh = state or ((), False)
            if refresh or not fresh:
                self._catalog = self.tasks.start(request, publish)
            if items:
                publish(items)

        self._catalog = self.tasks.start(lambda _: cached(), restored)

    def books(self, language: str, refresh: bool, publish: Callable[[tuple[Book, ...] | None], None]) -> None:
        database = self._db
        self._load(
            lambda: catalog.cached_books_state(database, language),
            lambda stop: catalog.books(database, language, stop.is_set, refresh=refresh),
            publish,
            refresh,
        )

    def chapters(
        self, language: str, book: Book, refresh: bool, publish: Callable[[tuple[Chapter, ...] | None], None]
    ) -> None:
        database = self._db
        self._load(
            lambda: catalog.cached_chapters_state(database, language, book),
            lambda stop: catalog.chapters(database, language, book, stop.is_set, refresh=refresh),
            publish,
            refresh,
        )

    def _publish(self, state: str | None) -> None:
        self.state = state or "error"
        self.textChanged.emit()

    def check_text(self, *, refresh: bool = False) -> None:
        if self.state in ("downloading", "checking") or (self.state and not refresh):
            return
        root, language = self.root, self.language

        def check(stop: Event) -> str:
            if epub.installed(root, language):
                return "ready"
            try:
                if not stop.is_set() and catalog.epub_available(language):
                    return "available"
            except (OSError, ValueError):
                return "network"
            return "unavailable"

        self.tasks.start(check, self._publish)
        self._publish("checking")

    def install(self) -> None:
        if self.state not in ("available", "error", "ready"):
            return
        root, language = self.root, self.language

        def download(stop: Event) -> str:
            try:
                epub.install(root, language, stop.is_set)
            except (OSError, ValueError):
                return "error"
            return "ready"

        self.tasks.start(download, self._publish)
        self._publish("downloading")

    def preview(
        self, language: str, chapter: Chapter, publish: Callable[[dict[int, str] | None], None]
    ) -> None:
        self.cancel_preview()
        root = self.root

        def read(_: Event) -> dict[int, str] | None:
            try:
                return epub.read_chapter(root, language, chapter.book, chapter.number)
            except epub.MissingChapter:
                return {}
            except (OSError, ValueError):
                return None

        self._preview = self.tasks.start(read, publish, priority=1)
