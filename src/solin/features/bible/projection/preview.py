"""A single replaceable preview frame. Jobs only capture immutable inputs."""

from collections.abc import Callable
from threading import Event

from PySide6.QtCore import QCoreApplication, QSize, QUrl
from PySide6.QtGui import QImage

from solin.core.tasks import Tasks

from ..epub_text import Verse
from .layout import Document, Style, paginate
from .themes import THEMES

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


def samples(stop: Event) -> dict[str, QImage]:
    return {
        key: paginate(
            (Verse(1, ("Aa",)),), "1:1", Style(key, "", 300, False), QSize(320, 180), stop.is_set
        ).render(0)
        for key in THEMES
        if not stop.is_set()
    }


class Preview:
    def __init__(self, tasks: Tasks, changed: Callable[[], None]):
        self._tasks = tasks
        self._changed = changed
        self.publish: Callable[[QImage], QUrl] | None = None
        self.pending: Event | None = None
        self.document: Document | None = None
        self.index = 0
        self._anchor = 0
        self.image = QImage()
        self.url = QUrl()
        self.failed = False

    @property
    def ready(self) -> bool:
        return self.pending is None and self.document is not None and not self.failed

    def clear(self) -> None:
        if self.pending:
            self.pending.set()
        self.pending = None
        self.failed = False
        self.document = None
        self.index = 0
        self._anchor = 0
        self.image = QImage()
        self.url = QUrl()

    def compose(
        self, verses: tuple[Verse, ...], reference: str, style: Style, size: QSize, *, preserve: bool
    ) -> None:
        if not verses:
            self.clear()
            self._changed()
            return
        # The old image remains visible during layout, but its location belongs to the old passage.
        if not preserve:
            self._anchor = 0
        anchor = self._anchor

        def prepare(stop: Event) -> Frame | None:
            document = paginate(verses, reference, style, size, stop.is_set)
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
            self._anchor = self.document.first_verse(self.index)
            self.url = self.publish(self.image) if self.publish else QUrl()
        self._changed()
