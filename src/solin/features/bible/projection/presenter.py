"""Session-local Bible projection. Playback and import own their submitted snapshots."""

from dataclasses import replace
from threading import Event

from PySide6.QtCore import Property, QObject, QUrl, Signal, Slot
from PySide6.QtGui import QImage

from solin.core.media.pages import SingleImage
from solin.core.projection import ProjectionGeometry
from solin.core.tasks import Tasks

from ...profiles.model import BIBLE_DEFAULT_REFERENCE, BIBLE_SCALE_DEFAULT, BIBLE_SCALE_MAX, BIBLE_SCALE_MIN
from ...profiles.preferences import Preferences
from .. import epub
from ..epub_text import Verse
from ..passage import Passage
from ..selection import VerseSelection, range_label
from ..service import BibleLibrary
from .editor import ThemeEditor
from .library import ThemeLibrary
from .preview import Preview, sample
from .themes import THEMES, Theme


class BibleProjection(Passage[VerseSelection]):
    changed = Signal()
    booksChanged = Signal()
    chaptersChanged = Signal()
    themesChanged = Signal()
    styleChanged = Signal()
    geometryChanged = Signal()
    projectRequested = Signal(object, int)
    imagesOffered = Signal(object)

    def __init__(
        self,
        library: BibleLibrary,
        themes: ThemeLibrary,
        preferences: Preferences,
        geometry: ProjectionGeometry,
        parent: QObject,
    ):
        super().__init__(parent)
        self.tasks = Tasks(self, concurrency=2)
        self.frames = Preview(self.tasks, self.changed.emit)
        self._library = library
        self._themes = themes
        self.theme_editor = ThemeEditor(themes, self.frames, self)
        self._sample_jobs: dict[str, Event] = {}
        self._designs: dict[str, Theme] = {}
        themes.changed.connect(self._themes_changed)
        self._preferences = preferences
        self._geometry = geometry
        self._size = geometry.frame_size()
        self._active = self._closed = False
        self._samples: dict[str, QImage] = {}
        self._urls: dict[str, QUrl] = {}
        self._state = "checking"
        self._books: dict[int, epub.TextBook] = {}
        self._book = self._chapter = 0
        self._verses: tuple[Verse, ...] = ()
        self._catalog: Event | None = None
        self._load: Event | None = None
        library.languageChanged.connect(self._check)
        library.textChanged.connect(self._edition)
        preferences.bibleStyleChanged.connect(self._style_changed)

    @Slot()
    def open(self) -> None:
        if self._closed or self._active:
            return
        self._active = True
        self._themes.open()
        self._themes_changed()
        self._check()

    @Slot()
    def _themes_changed(self) -> None:
        if not self._active:
            return
        designs = THEMES | {t.key: t.design for t in self._themes.personal}
        for key in self._designs.keys() - designs.keys():
            if pending := self._sample_jobs.pop(key, None):
                pending.set()
            self._samples.pop(key, None)
            self._urls.pop(key, None)
        for key, design in designs.items():
            if design != self._designs.get(key):
                self._request_sample(key)
        active = self._preferences.bible_style.theme
        refresh = not self._designs or self._designs.get(active) != designs.get(active)
        self._designs = designs
        self.themesChanged.emit()
        if refresh:
            self._compose()

    def _request_sample(self, key: str) -> None:
        if pending := self._sample_jobs.pop(key, None):
            pending.set()
        style = replace(self._themes.style(key, "1"), scale=250, family="", reference="selection")

        def completed(image: QImage | None) -> None:
            self._sample_jobs.pop(key, None)
            if image is not None and self.frames.publish:
                self._samples[key] = image
                self._urls[key] = self.frames.publish(image)
            # Publish the gallery once per batch, including when the last image failed.
            if not self._sample_jobs:
                self.themesChanged.emit()

        self._sample_jobs[key] = self.tasks.start(lambda stop: sample(style, stop), completed, priority=-1)

    def close(self) -> None:
        self._active = False
        self._closed = True
        self.tasks.close()
        self._selection = None
        self._verses = ()
        self.frames.clear()
        self.theme_editor.close()
        self._samples.clear()

    @Slot()
    def _check(self) -> None:
        if self._active:
            if not self._library.state:
                self._library.check_text()
            elif self._library.state != self._state:
                self._edition()

    @Slot()
    def _edition(self) -> None:
        if not self._active:
            return
        if self._catalog:
            self._catalog.set()
            self._catalog = None
        self._books.clear()
        self._book = 0
        self._state = self._library.state
        if self._state == "ready":
            self._state = "checking"
            root, language = self._library.root, self._library.language
            self._catalog = self.tasks.start(lambda _: epub.books(root, language), self._books_ready)
        self._reset_chapter(0)
        self.booksChanged.emit()
        self.chaptersChanged.emit()

    def _books_ready(self, books: tuple[epub.TextBook, ...] | None) -> None:
        self._catalog = None
        self._books = {book.number: book for book in books or ()}
        self._state = "ready" if books else "error"
        self.booksChanged.emit()
        self.changed.emit()

    @Slot()
    def downloadText(self) -> None:
        if self._active and self._state in ("available", "error"):
            self._library.install()

    @Slot()
    def refresh(self) -> None:
        if not self._active:
            return
        if self._state in ("network", "unavailable"):
            self._library.check_text(refresh=True)
        elif self._chapter and not self._load:
            if self._selection:
                self._compose()
            else:
                self._reset_chapter(self._chapter)

    @Slot(int)
    def selectBook(self, number: int) -> None:
        if self._active and self._book != number and (not number or number in self._books):
            self._book = number
            self._reset_chapter(0)
            self.chaptersChanged.emit()

    @Slot(int)
    def selectChapter(self, number: int) -> None:
        if not self._active or self._chapter == number:
            return
        book = self._books.get(self._book)
        if book and (not number or number in book.chapters):
            self._reset_chapter(number)

    def _reset_chapter(self, number: int) -> None:
        if self._load:
            self._load.set()
            self._load = None
        self._chapter = number
        self._selection = None
        self._verses = ()
        if number:
            root, language, book = self._library.root, self._library.language, self._book
            self._load = self.tasks.start(
                lambda _: epub.read_verses(root, language, book, number), self._chapter_ready
            )
        self._update(verses=True)

    def _chapter_ready(self, verses: tuple[Verse, ...] | None) -> None:
        self._load = None
        self._verses = tuple(v for v in verses or () if not v.editorial)
        if self._verses and all(any(p.strip() for p in v.paragraphs) for v in self._verses):
            self._selection = VerseSelection(verses=tuple(v.number for v in self._verses))
        self._update(verses=True)

    def _update(self, *, verses: bool = False) -> None:
        super()._update(verses=verses)
        self._compose(preserve=False)

    def _compose(self, *, preserve: bool = True) -> None:
        selected = set(self._selection.selected) if self._selection else set()
        passage = tuple(v for v in self._verses if v.number in selected)
        prefs = self._preferences.bible_style
        chapter = self._chapter_label() if self._selection else ""
        reference = self._reference()
        self.theme_editor.prepare(prefs.theme, passage, reference, chapter, self._size, prefs.separate)
        if not self._themes.design(prefs.theme):
            self.frames.clear()
            self.changed.emit()
            return
        style = self._themes.style(prefs.theme, chapter)
        if not preserve:
            self.frames.anchor = 0
        self.frames.compose(passage, reference, style, self._size)

    def _chapter_label(self) -> str:
        return f"{self._books[self._book].title} {self._chapter}"

    def _reference(self) -> str:
        if not self._selection:
            return ""
        title = self._chapter_label()
        if self._selection.whole:
            return title
        ranges = ", ".join(range_label(*pair) for pair in self._selection.intervals)
        return f"{title}:{ranges}" if ranges else ""

    @Slot()
    def refreshSize(self) -> None:
        size = self._geometry.frame_size()
        if size != self._size:
            self._size = size
            self.geometryChanged.emit()
            if self._active:
                self._compose()

    @Slot()
    def _style_changed(self) -> None:
        self.styleChanged.emit()
        if self._active:
            self._compose()

    @Slot(str)
    def setTheme(self, key: str) -> None:
        if self._themes.design(key):
            self._preferences.set_bible_style(theme=key)

    @Slot(str)
    def setReference(self, mode: str) -> None:
        self._preferences.set_bible_style(reference=mode)

    @Slot()
    def resetStyle(self) -> None:
        self._preferences.set_bible_style(
            family="", scale=BIBLE_SCALE_DEFAULT, reference=BIBLE_DEFAULT_REFERENCE
        )

    @Slot(str)
    def setFamily(self, family: str) -> None:
        self._preferences.set_bible_style(family=family)

    @Slot(int)
    def setScale(self, percent: int) -> None:
        self._preferences.set_bible_style(scale=percent)

    @Slot(bool)
    def setSeparate(self, separate: bool) -> None:
        self._preferences.set_bible_style(separate=separate)

    @Slot(int)
    def setPage(self, number: int) -> None:
        self.frames.turn(number - 1)

    @Slot()
    def project(self) -> None:
        if self.frames.ready:
            self.projectRequested.emit(self.frames.document, self.frames.index)

    @Slot(bool)
    def add(self, currentOnly: bool) -> None:
        document = self.frames.document
        if self.frames.ready and document:
            self.imagesOffered.emit(
                SingleImage(self.frames.image, document.title(self.frames.index)) if currentOnly else document
            )

    @Property(list, notify=themesChanged)
    def themes(self) -> list[dict]:
        return [
            dict(key=key, label=label, preview=self._urls.get(key, QUrl()), personal=key not in THEMES)
            for key, label in self._themes.names().items()
        ]

    @Property(list, notify=booksChanged)
    def books(self) -> list[dict]:
        return [dict(number=b.number, title=b.title) for b in self._books.values()]

    @Property(list, notify=chaptersChanged)
    def chapters(self) -> list[int]:
        book = self._books.get(self._book)
        return list(book.chapters) if book else []

    @Property(str, notify=changed)
    def error(self) -> str:
        if self._chapter and not self._load and not self._selection:
            return "chapter"
        return "render" if self.frames.failed else ""

    editor = Property(QObject, lambda self: self.theme_editor, constant=True)
    reference = Property(str, lambda self: self._preferences.bible_style.reference, notify=styleChanged)
    aspectRatio = Property(
        float, lambda self: self._size.width() / self._size.height(), notify=geometryChanged
    )
    minimumScale = Property(int, lambda _: BIBLE_SCALE_MIN, constant=True)
    maximumScale = Property(int, lambda _: BIBLE_SCALE_MAX, constant=True)
    theme = Property(str, lambda self: self._preferences.bible_style.theme, notify=styleChanged)
    family = Property(str, lambda self: self._preferences.bible_style.family, notify=styleChanged)
    scale = Property(int, lambda self: self._preferences.bible_style.scale, notify=styleChanged)
    separate = Property(bool, lambda self: self._preferences.bible_style.separate, notify=styleChanged)
    book = Property(int, lambda self: self._book, notify=changed)
    chapter = Property(int, lambda self: self._chapter, notify=changed)
    coverage = Property(str, _reference, notify=changed)
    loading = Property(bool, lambda self: self._load is not None, notify=changed)
    textState = Property(str, lambda self: self._state, notify=changed)
    busy = Property(bool, lambda self: self.frames.pending is not None, notify=changed)
    preview = Property(QUrl, lambda self: self.frames.url, notify=changed)
    ready = Property(bool, lambda self: self.frames.ready, notify=changed)
    page = Property(int, lambda self: self.frames.index + 1 if self.frames.document else 0, notify=changed)
    pageCount = Property(
        int, lambda self: self.frames.document.count if self.frames.document else 0, notify=changed
    )
