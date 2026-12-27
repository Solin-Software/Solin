"""Qt boundary for selecting passages and inspecting the proposed playback intervals."""

from PySide6.QtCore import Property, QObject, Signal, Slot

from ..media_tree.domain import Node
from .domain import Book, Chapter
from .media import occurrences
from .passage import Passage
from .selection import Selection, reference
from .service import BibleLibrary


class BiblePicker(Passage[Selection]):
    changed = Signal()
    booksChanged = Signal()
    chaptersChanged = Signal()

    def __init__(self, library: BibleLibrary, parent: QObject):
        super().__init__(parent)
        self._library = library
        self.tasks = self._library.tasks
        self._active = self._closed = self._loading = False
        self._books: dict[int, Book] = {}
        self._chapters: dict[int, Chapter] = {}
        self._book = 0
        self._revision = 0
        self._error = ""
        self._preview_error = False
        library.languageChanged.connect(self._language_changed)
        library.textChanged.connect(self._text_ready)

    @Slot()
    def open(self) -> None:
        if not self._closed:
            self._active = True
            self._load_books()

    @Slot()
    def _language_changed(self) -> None:
        if self._active:
            self._load_books()

    @property
    def _text_state(self) -> str:
        if self._preview_error and self._library.state == "ready":
            return "error"
        return "unavailable" if self._library.state == "network" else self._library.state

    def _load_books(self, *, refresh: bool = False) -> None:
        self._loading = True
        self._error = ""
        self._book = 0
        self._books.clear()
        self._chapters.clear()
        self._selection = None
        self._preview_error = False
        self._library.check_text(
            refresh=self._text_state == "error" or (refresh and self._text_state == "unavailable")
        )
        self._library.books(self._library.language, refresh, self._books_ready)
        self.booksChanged.emit()
        self.chaptersChanged.emit()
        self._update(verses=True)

    def _books_ready(self, books: tuple[Book, ...] | None) -> None:
        self._loading = False
        if books:
            updated = {b.number: b for b in books}
            if updated != self._books:
                self._books = updated
                self.booksChanged.emit()
        self._error = "" if self._books else "network" if books is None else "unavailable"
        self.changed.emit()

    @Slot()
    def refresh(self) -> None:
        if not self._active or self._loading:
            return
        if self._book in self._books:
            self._load_book(self._books[self._book], refresh=True)
        else:
            self._load_books(refresh=True)

    @Slot(int)
    def selectBook(self, number: int) -> None:
        if not self._active or number == self._book:
            return
        if not number:
            self._library.release()
            self._loading = False
            self._error = ""
            self._book = 0
            self._chapters.clear()
            self._selection = None
            self.chaptersChanged.emit()
            self._update(verses=True)
        elif book := self._books.get(number):
            self._load_book(book, refresh=False)

    def _load_book(self, book: Book, *, refresh: bool) -> None:
        self._book = book.number
        self._selection = None
        self._loading = True
        self._error = ""
        self._chapters.clear()
        self._library.chapters(self._library.language, book, refresh, self._chapters_ready)
        self.chaptersChanged.emit()
        self._update(verses=True)

    def _chapters_ready(self, chapters: tuple[Chapter, ...] | None) -> None:
        self._loading = False
        if chapters:
            # Selection owns the displayed proposal. A refresh affects the next selection.
            updated = {c.number: c for c in chapters}
            if updated != self._chapters:
                self._chapters = updated
                self.chaptersChanged.emit()
        self._error = "" if self._chapters else "network" if chapters is None else "unavailable"
        self.changed.emit()

    @Slot(int)
    def selectChapter(self, number: int) -> None:
        if self._selection and not number:
            self._library.cancel_preview()
            self._selection = None
            self._update(verses=True)
            return
        if not self._active or not (chapter := self._chapters.get(number)):
            return
        if self._selection and self._selection.chapter == chapter:
            return
        self._preview_error = False
        self._selection = Selection(chapter)
        if self._text_state == "ready":
            self._library.preview(self._library.language, chapter, self._preview_ready)
        self._update(verses=True)

    @Slot()
    def downloadText(self) -> None:
        if self._active and self._text_state in ("available", "error"):
            self._library.install()

    @Slot()
    def _text_ready(self) -> None:
        self._preview_error = False
        if self._library.state == "ready" and self._selection:
            self._library.preview(self._library.language, self._selection.chapter, self._preview_ready)
        self.changed.emit()

    def _preview_ready(self, text: dict[int, str] | None) -> None:
        if not self._selection:
            return
        if text is None:
            self._preview_error = True
            self.changed.emit()
            return
        previous = self._selection.verses
        self._selection.supply_text(text)
        self._update(verses=previous != self._selection.verses)

    def _update(self, *, verses: bool = False) -> None:
        self._revision += 1
        super()._update(verses=verses)
        self.changed.emit()

    @Slot()
    def release(self) -> None:
        self._active = False
        self._library.release()
        self._selection = None
        self._chapters.clear()
        self._books.clear()
        self._book = 0
        self._loading = False
        self._error = ""
        self.booksChanged.emit()
        self.chaptersChanged.emit()
        self._update(verses=True)

    def close(self) -> None:
        self._closed = True
        self.release()

    def nodes(self, key: str) -> tuple[Node, ...]:
        selection = self._selection
        if not selection or not self._active or key != str(self._revision):
            return ()
        return occurrences(self._library.language, selection.chapter, selection.clips)

    @Property(list, notify=booksChanged)
    def books(self) -> list[dict]:
        return [dict(number=b.number, title=b.title) for b in self._books.values()]

    @Property(list, notify=chaptersChanged)
    def chapters(self) -> list[int]:
        return list(self._chapters)

    @Property(list, notify=changed)
    def extra(self) -> list[int]:
        return self._selection.extra if self._selection else []

    @Property(str, notify=changed)
    def coverage(self) -> str:
        selection = self._selection
        return reference(selection.chapter, selection.clips) if selection and selection.clips else ""

    book = Property(int, lambda self: self._book, notify=changed)
    chapter = Property(
        int, lambda self: self._selection.chapter.number if self._selection else 0, notify=changed
    )
    loading = Property(bool, lambda self: self._loading, notify=changed)
    error = Property(str, lambda self: self._error, notify=changed)
    epubState = Property(str, lambda self: self._text_state, notify=changed)
    previewPending = Property(
        bool,
        lambda self: (
            self._text_state == "ready" and self._selection is not None and self._selection.text is None
        ),
        notify=changed,
    )
    selectionKey = Property(str, lambda self: str(self._revision), notify=changed)
    canAdd = Property(bool, lambda self: bool(self._selection and self._selection.clips), notify=changed)
    warning = Property(str, lambda self: self._selection.warning if self._selection else "", notify=changed)
    preview = Property(str, lambda self: self._selection.preview if self._selection else "", notify=changed)
