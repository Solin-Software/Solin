"""One local publication selector per insertion owner."""

from contextlib import ExitStack
from pathlib import Path
from threading import Event

from PySide6.QtCore import SIGNAL, Property, QBuffer, QIODevice, QObject, QSize, Signal, Slot
from PySide6.QtGui import QImageReader, QImageWriter

from solin.core.jw.jwpub_import import Publication, PublicationItem, SourceChanged, open_publication
from solin.core.media.probe import decode_picture
from solin.core.tasks import Tasks

from .publication_rows import PublicationRows


def _thumbnail(data: bytes | None, stop: Event) -> str:
    if not data or stop.is_set():
        return ""
    buffer = QBuffer()
    buffer.setData(data)
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buffer)
    if reader.format().data() not in (b"jpeg", b"png", b"gif", b"webp", b"bmp", b"tiff"):
        return ""
    size = reader.size()
    if (
        size.isEmpty()
        or max(size.width(), size.height()) > 16384
        or size.width() * size.height() > 24_000_000
    ):
        return ""
    image = decode_picture(reader, stop.is_set, bounds=QSize(192, 120))
    output = QBuffer()
    output.open(QIODevice.OpenModeFlag.WriteOnly)
    if image.isNull() or not QImageWriter(output, b"png").write(image):
        return ""
    return "data:image/png;base64," + bytes(output.data().toBase64().data()).decode("ascii")


class _Session:
    def __init__(self, path: Path, staging: Path, language: str, public_talk: bool):
        self.path = path
        self.staging = staging
        self.language = language
        self.public_talk = public_talk
        self.stop = Event()
        self.job: Event
        self.resources = ExitStack()
        self.publication: Publication

    def load(self, _: Event) -> str:
        self.publication = self.resources.enter_context(
            open_publication(self.path, self.language, self.stop.is_set)
        )
        catalog = self.publication.catalog
        if self.public_talk and catalog.symbol.casefold() != "s-34mp":
            return "symbol"
        return "" if catalog.documents else "empty"

    def retire(self, tasks: Tasks) -> None:
        # The serial pool closes the snapshot after the last reader, even if delivery was cancelled.
        self.job.set()
        self.stop.set()
        tasks.start(lambda _: self.resources.close(), lambda _: None)


class PublicationController(QObject):
    """The recipient of confirmed owns all staged files from that point onward."""

    idle = Signal()
    changed = Signal()
    loaded = Signal(str)
    confirmed = Signal(object)
    cancelled = Signal()
    browseRequested = Signal()

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._tasks = Tasks(self, concurrency=1)
        self._tasks.idle.connect(self.idle)
        self.model = PublicationRows(self)
        self._current: _Session | None = None
        self._loading: _Session | None = None
        self._previews: dict[str, Event] = {}
        self._active = self._busy = self._public_talk = self._closed = False
        self._error = ""
        self._path = ""

    @Property(QObject, constant=True)
    def rows(self) -> PublicationRows:
        return self.model

    @Property(bool, notify=changed)
    def active(self) -> bool:
        return self._active

    @Property(bool, notify=changed)
    def busy(self) -> bool:
        return self._busy

    @Property(bool, notify=changed)
    def canBrowse(self) -> bool:
        return bool(self.receivers(SIGNAL("browseRequested()")))

    @Property(bool, notify=changed)
    def publicTalk(self) -> bool:
        return self._public_talk

    @Property(str, notify=changed)
    def sourcePath(self) -> str:
        return self._path

    @Property(str, notify=changed)
    def publicationTitle(self) -> str:
        return self._current.publication.catalog.title if self._current else ""

    @Property(str, notify=changed)
    def error(self) -> str:
        return self._error

    @Property(int, notify=changed)
    def selectedCount(self) -> int:
        return len(self.model.selected)

    def open(
        self, path: str | Path, staging: str | Path, language: str = "E", public_talk: bool = False
    ) -> bool:
        """Open or replace the source. A failed replacement keeps the old selection."""
        if self._closed or self._busy or not path or not staging:
            return False
        if self._active and public_talk != self._public_talk:
            return False
        session = _Session(Path(path), Path(staging), language, public_talk)
        self._loading = session
        self._public_talk = public_talk
        self._active = self._busy = True
        self._error = ""
        if self._current is None:
            self._path = str(path)

        def ready(error: str | None) -> None:
            if session is not self._loading:
                return
            self._loading = None
            self._error = "read" if error is None else error
            if self._error:
                session.retire(self._tasks)
            else:
                if self._current:
                    self._current.retire(self._tasks)
                self._current = session
                catalog = session.publication.catalog
                self._path = catalog.source_path
                self.model.reset_catalog(catalog.documents)
            self._busy = False
            self.changed.emit()
            if session is self._current:
                self.loaded.emit(self._path)

        self._cancel_previews()
        session.job = self._tasks.start(session.load, ready)
        self.changed.emit()
        return True

    @Slot(str)
    def search(self, query: str) -> None:
        self.model.search(query)

    @Slot(bool)
    def selectAll(self, enabled: bool) -> None:
        if self._current and not self._busy:
            self.model.select_all(enabled)
            self.changed.emit()

    @Slot(str, str)
    def toggle(self, document_id: str, media_id: str) -> None:
        if self._current and not self._busy:
            self.model.toggle(document_id, media_id)
            self.changed.emit()

    @Slot(str)
    def expand(self, document_id: str) -> None:
        if self._current and not self._busy:
            self.model.expand(document_id)

    @Slot(str)
    def requestPreview(self, key: str) -> None:
        session = self._current
        if not session or self._busy or key in self._previews:
            return
        media_id = self.model.preview_id(key)
        if not media_id:
            return

        def fetch(stop: Event) -> str:
            return _thumbnail(session.publication.preview(media_id), stop)

        def ready(url: str | None) -> None:
            self._previews.pop(key, None)
            if session is self._current:
                self.model.preview_ready(media_id, url or "")

        self._previews[key] = self._tasks.start(fetch, ready)

    @Slot(str)
    def releasePreview(self, key: str) -> None:
        if stop := self._previews.pop(key, None):
            stop.set()

    @Slot()
    def confirm(self) -> None:
        session = self._current
        selected = self.model.selected
        if self._busy or not session or not selected:
            return
        self._busy = True
        self._error = ""

        def prepare(_: Event) -> tuple[PublicationItem, ...] | str:
            try:
                return session.publication.prepare(selected, session.staging)
            except SourceChanged:
                return "changed"

        def ready(result: tuple[PublicationItem, ...] | str | None) -> None:
            if session is not self._current:
                return
            if not result or isinstance(result, str):
                self._error = result if isinstance(result, str) else "prepare"
                self._busy = False
                self.changed.emit()
                return
            session.publication.release()
            self._reset()
            self.confirmed.emit(result)

        self._cancel_previews()
        session.job = self._tasks.start(prepare, ready)
        self.changed.emit()

    def _cancel_previews(self) -> None:
        for stop in self._previews.values():
            stop.set()
        self._previews.clear()

    def _reset(self) -> None:
        self._cancel_previews()
        for session in (self._current, self._loading):
            if session:
                session.retire(self._tasks)
        self._current = self._loading = None
        self._active = self._busy = self._public_talk = False
        self._path = self._error = ""
        self.model.reset_catalog(())
        self.changed.emit()

    @Slot()
    def cancel(self) -> None:
        if self._active:
            self._reset()
            self.cancelled.emit()

    @property
    def running(self) -> bool:
        return self._tasks.running

    def shutdown(self) -> None:
        self._closed = True
        self.cancel()
        self._tasks.shutdown(cancel_pending=False)
