"""Session-local routing for untrusted browser offers and explicit operator actions."""

from functools import partial
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING, cast
from uuid import uuid4

from PySide6.QtCore import Property, QObject, QStandardPaths, QUrl, Signal, Slot
from PySide6.QtGui import QImage

from solin.core.documents import office
from solin.core.tasks import Tasks
from solin.features.playback.queue import Track

from .downloads import Offer, Result, destination, parse_offer, transfer

if TYPE_CHECKING:
    from solin.features.ingest.controller import Ingest
    from solin.features.profiles.session import ProfileSession


class BrowserMedia(QObject):
    changed = Signal()
    projectionLockedChanged = Signal()
    imageReady = Signal(QImage, str)

    def __init__(self, session: "ProfileSession", tasks: Tasks):
        super().__init__(session)
        self._session = session
        self._tasks = tasks
        self._ingest = cast("Ingest", session.ingest)
        self._ingest.officeChanged.connect(self.changed)
        session.player.lockedChanged.connect(self._lock_changed)
        self._offer: Offer | None = None
        self._stop: Event | None = None
        self._closed = False
        self._direct = False
        self._error = ""
        self._image: tuple[str, bytes] = ("", b"")

    @Property(bool, notify=projectionLockedChanged)
    def projectionLocked(self) -> bool:
        return not self._session.player.allow_manual_projection_change(notify=False)

    @Slot()
    def _lock_changed(self) -> None:
        if self.projectionLocked:
            self.cancelDirect()
        self.projectionLockedChanged.emit()

    @Property(bool, notify=changed)
    def active(self) -> bool:
        return self._offer is not None and not self._direct

    @Property(bool, notify=changed)
    def busy(self) -> bool:
        return self._stop is not None

    @Property(str, notify=changed)
    def error(self) -> str:
        return self._error

    @Property(str, notify=changed)
    def title(self) -> str:
        return self._offer.title if self._offer else ""

    @Property(str, notify=changed)
    def origin(self) -> str:
        if not self._offer:
            return ""
        url = QUrl(self._offer.url)
        return f"{url.scheme()}://{url.authority()}"

    @Property(bool, notify=changed)
    def canProject(self) -> bool:
        return self._offer is not None and self._offer.media

    @Property(bool, notify=changed)
    def canAdd(self) -> bool:
        return self._offer is not None and (
            self._offer.suffix not in office.EXTENSIONS or bool(self._ingest.office)
        )

    @Property(str, notify=changed)
    def suffix(self) -> str:
        return self._offer.suffix[1:] if self._offer else ""

    @Slot(result=QUrl)
    def suggestedFile(self) -> QUrl:
        if not self._offer:
            return QUrl()
        root = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation)
        return QUrl.fromLocalFile(str(Path(root) / self._offer.filename))

    @Slot(str, str, str, result=bool)
    def offer(self, url: str, title: str, kind: str) -> bool:
        if not self._select(url, title, kind):
            return False
        self.changed.emit()
        return True

    @Slot(str, str, str)
    def projectDirect(self, url: str, title: str, kind: str) -> None:
        """Only invoked by a native command. Keep the page interactive during image transfer."""
        if not self.projectionLocked and kind in ("image", "video") and self._select(url, title, kind):
            self._direct = True
            self.project()

    def _select(self, url: str, title: str, kind: str) -> bool:
        # Never replace an offer underneath an open dialog or its file picker.
        if self._closed or self._offer or self._session.settings.frozen:
            return False
        self._offer = parse_offer(url, title, kind)
        return self._offer is not None

    @Slot()
    def project(self) -> None:
        item = self._offer
        if not item or not item.media or self.projectionLocked or self.busy or self._session.settings.frozen:
            return
        if item.kind == "image":
            self._start(item, None, False)
            return
        # The player's lease resolves the original URL against shared offline media.
        track = Track(uuid4().hex, item.url, item.title, 0, item.kind)
        self._session.player.request((track,), track.key)
        self.cancel()

    @Slot(QUrl, bool)
    def saveAs(self, target: QUrl, add: bool) -> None:
        item = self._offer
        if not item or self.busy or self._session.settings.frozen:
            return
        path = destination(target, item.suffix)
        if not path or (add and not self.canAdd):
            self._error = "destination"
            self.changed.emit()
            return
        self._start(item, path, add)

    def _start(self, item: Offer, path: Path | None, add: bool) -> None:
        self._error = ""
        url, data = self._image
        work = partial(transfer, item, path, data if item.url == url else b"")
        self._stop = self._tasks.start(work, partial(self._done, item, path, add), 1)
        self.changed.emit()

    def _done(self, item: Offer, path: Path | None, add: bool, result: Result | None) -> None:
        self._stop = None
        if self._closed or self._session.settings.frozen:
            self.cancel()
        elif path is None and self.projectionLocked:
            # Keep the download offer available for saving when playback resumes.
            self._direct = False
            self.changed.emit()
        elif not result:
            self._direct = False
            self._error = "transfer"
            self.changed.emit()
        else:
            if result.data:
                # Keep at most one verified, encoded image for offline reuse in this session.
                self._image = item.url, result.data
            if path is None and result.image is not None:
                self.imageReady.emit(result.image, item.title)
            self.cancel()
            # Dismissal can synchronously retire this profile.
            if add and path is not None and not self._closed and not self._session.settings.frozen:
                self._ingest.offer_file(path)

    @Slot()
    def cancel(self) -> None:
        if self._stop:
            self._stop.set()
            self._stop = None
        self._offer = None
        self._direct = False
        self._error = ""
        self.changed.emit()

    @Slot()
    def cancelDirect(self) -> None:
        if self._direct and self.busy:
            self.cancel()

    def close(self) -> None:
        """Retire before the presenter closes its shared task pool."""
        self._closed = True
        self._image = ("", b"")
        self.cancel()
