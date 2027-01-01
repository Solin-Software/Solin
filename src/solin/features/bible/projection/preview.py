"""A single replaceable preview frame. Jobs only capture immutable inputs."""

from collections.abc import Callable
from functools import lru_cache
from threading import Event

from PySide6.QtCore import QCoreApplication, QSize, QUrl
from PySide6.QtGui import QImage

from solin.core.media.managed_images import load_image
from solin.core.tasks import Tasks

from ..epub_text import Verse
from .layout import Document, Style, paginate

type Frame = tuple[Document, int, QImage]


def labels() -> dict[str, str]:
    return {
        "reading": QCoreApplication.translate("BiblePage", "Reading"),
        "night": QCoreApplication.translate("BiblePage", "Night"),
        "blue": QCoreApplication.translate("BiblePage", "Blue"),
        "paper": QCoreApplication.translate("BiblePage", "Paper"),
        "graphite": QCoreApplication.translate("BiblePage", "Graphite"),
        "margin": QCoreApplication.translate("BiblePage", "Margin"),
    }


def sample(style: Style, stop: Event) -> QImage:
    return paginate((Verse(1, ("Aa",)),), "1:1", style, QSize(320, 180), stop.is_set).render(0)


class Preview:
    def __init__(self, tasks: Tasks, changed: Callable[[], None], *, cache_photo: bool = False):
        # Reuse one decoded source across interactive framing and typography edits.
        self._load = lru_cache(maxsize=1)(load_image) if cache_photo else None
        self._tasks = tasks
        self._changed = changed
        self.publish: Callable[[QImage], QUrl] | None = None
        self.pending: Event | None = None
        self.document: Document | None = None
        self.index = 0
        self.anchor = 0
        self.image = QImage()
        self.url = QUrl()
        self.failed = False

    @property
    def ready(self) -> bool:
        return self.pending is None and self.document is not None and not self.failed

    def clear(self) -> None:
        if self._load is not None:
            # Detach even if an in-flight decode completes after cancellation.
            self._load = lru_cache(maxsize=1)(load_image)
        if self.pending:
            self.pending.set()
        self.pending = None
        self.failed = False
        self.document = None
        self.index = 0
        self.anchor = 0
        self.image = QImage()
        self.url = QUrl()

    def compose(self, verses: tuple[Verse, ...], reference: str, style: Style, size: QSize) -> None:
        if not verses:
            self.clear()
            self._changed()
            return
        anchor = self.anchor

        load = self._load

        def prepare(stop: Event) -> Frame | None:
            photo = None
            if load and style.design and style.design.image and style.assets:
                photo = load(style.assets, style.design.image)
            document = paginate(verses, reference, style, size, stop.is_set, photo=photo)
            index = 0
            while (
                index + 1 < document.count
                and document.first_verse(index) < anchor
                and document.first_verse(index + 1) <= anchor
            ):
                index += 1
            return None if stop.is_set() else (document, index, document.render(index))

        self._request(prepare)

    def turn(self, index: int) -> None:
        document = self.document
        if document and self.ready and 0 <= index < document.count and index != self.index:
            self._request(lambda _: (document, index, document.render(index)))

    def _request(self, prepare: Callable[[Event], Frame | None]) -> None:
        if self.pending:
            self.pending.set()
        self.failed = False
        self.pending = self._tasks.start(prepare, self._complete, priority=1)
        self._changed()

    def _complete(self, frame: Frame | None) -> None:
        self.pending = None
        if not frame or frame[2].isNull():
            self.clear()
            self.failed = True
        else:
            self.document, self.index, self.image = frame
            self.anchor = self.document.first_verse(self.index)
            self.url = self.publish(self.image) if self.publish else QUrl()
        self._changed()
