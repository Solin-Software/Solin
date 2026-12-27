"""Session-scoped requests. Only the requested book and chapter may publish results."""

from collections.abc import Callable
from pathlib import Path
from threading import Event

from PySide6.QtCore import QObject

from solin.core.tasks import Tasks

from . import catalog, epub
from .domain import Book, Chapter


class BibleLibrary:
    def __init__(self, database: Path, parent: QObject):
        self.tasks = Tasks(parent, concurrency=3)
        self._db = database
        self._root = database.parent / "bible"
        self._catalog: Event | None = None
        self._preview: Event | None = None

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

    def check_text(self, language: str, publish: Callable[[str | None], None]) -> None:
        root = self._root

        def check(stop: Event) -> str:
            if epub.installed(root, language):
                return "ready"
            try:
                if not stop.is_set() and catalog.epub_available(language):
                    return "available"
            except (OSError, ValueError):
                # An optional availability probe must not report a failed user download.
                return "unavailable"
            return "unavailable"

        self.tasks.start(check, publish)

    def install(self, language: str, publish: Callable[[str | None], None]) -> None:
        root = self._root

        def download(stop: Event) -> str:
            try:
                epub.install(root, language, stop.is_set)
            except (OSError, ValueError):
                return "error"
            return "ready"

        self.tasks.start(download, publish)

    def preview(
        self, language: str, chapter: Chapter, publish: Callable[[dict[int, str] | None], None]
    ) -> None:
        self.cancel_preview()
        root = self._root

        def read(_: Event) -> dict[int, str] | None:
            try:
                return epub.read_chapter(root, language, chapter.book, chapter.number)
            except epub.MissingChapter:
                return {}
            except (OSError, ValueError):
                return None

        self._preview = self.tasks.start(read, publish, priority=1)
