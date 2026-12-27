"""Read-only, virtualized view over the active queue."""

from collections import OrderedDict
from os.path import splitext

from PySide6.QtCore import (
    QAbstractListModel,
    QByteArray,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    Qt,
    QUrl,
    Signal,
    Slot,
)
from PySide6.QtGui import QImage

from solin.core.media.assets.service import MediaAssetService
from solin.core.media.remote import is_remote
from solin.core.tasks import Tasks

from .preparation import ImagePage, RenderedStill
from .queue import Track

_ROOT = QModelIndex()
_TRACK = Qt.ItemDataRole.UserRole.value + 1
_THUMBNAILS = 64
type Index = QModelIndex | QPersistentModelIndex


class QueueRows(QAbstractListModel):
    currentChanged = Signal()

    def __init__(self, parent: QObject, assets: MediaAssetService):
        super().__init__(parent)
        self._assets = assets
        self._tracks: tuple[Track, ...] = ()
        self._current = -1
        self._cache: OrderedDict[int, QImage] = OrderedDict()
        self._waiting: OrderedDict[int, ImagePage] = OrderedDict()
        self._loading = -1
        self.tasks = Tasks(self, concurrency=1)
        self.tasks.idle.connect(self._next)

    def replace(self, tracks: tuple[Track, ...], current: int) -> None:
        if self._tracks is tracks:
            self._current = current
            self._next()
            return
        self.beginResetModel()
        self.tasks.close()
        self._loading = -1
        self._waiting.clear()
        self._cache.clear()
        self._tracks = tracks
        self._current = current
        self.endResetModel()

    def describe(self, track: Track, row: int, *, current: bool = False) -> dict:
        if isinstance(track, RenderedStill):
            extension = "PNG"
            image = track.image
            if isinstance(image, ImagePage):
                image = self._thumbnail(row, image, current)
            thumbnail = self._assets.frame_url(image, current=current) if image is not None else QUrl()
        else:
            filename = QUrl(track.path).fileName() if is_remote(track.path) else track.path
            extension = splitext(filename)[1][1:].upper()
            thumbnail = self._assets.url(track.path, track.media_type, current=current, artwork=track.artwork)
        return dict(
            key=track.key,
            title=track.title,
            format=extension,
            duration=track.playable_duration,
            mediaType=track.media_type,
            thumbnail=thumbnail,
        )

    def _thumbnail(self, row: int, page: ImagePage, current: bool) -> QImage | None:
        if row in self._cache:
            self._cache.move_to_end(row)
            return self._cache[row]
        # The active frame supplies its own thumbnail. Only list delegates create demand.
        if not current and row != self._loading:
            self._waiting[row] = page
            self._waiting.move_to_end(row)
            if len(self._waiting) > _THUMBNAILS:
                self._waiting.popitem(last=False)
            self._next()
        return None

    @Slot()
    def _next(self) -> None:
        if self.tasks.running:
            return
        # Defer the active row until the projection succeeds or navigation cancels it.
        row = next((i for i in reversed(self._waiting) if i != self._current), None)
        if row is None:
            return
        page = self._waiting.pop(row)
        self._loading = row

        def finished(image: QImage | None) -> None:
            self._loading = -1
            # A skip can cancel the full render. Use this result unless the frame already supplied one.
            if row not in self._cache:
                self.publish(row, image if image is not None else QImage())

        self.tasks.start(lambda stop: page.thumbnail(stop.is_set), finished)

    @Slot(int, QImage)
    def publish(self, row: int, image: QImage) -> None:
        self._waiting.pop(row, None)
        self._cache[row] = image
        self._cache.move_to_end(row)
        if len(self._cache) > _THUMBNAILS:
            # Keep the current thumbnail alive for the bar while the queue scrolls.
            self._cache.pop(next(i for i in self._cache if i != self._current))
        index = self.index(row)
        self.dataChanged.emit(index, index, [_TRACK])
        if row == self._current:
            self.currentChanged.emit()

    def roleNames(self) -> dict[int, QByteArray]:
        return {_TRACK: QByteArray(b"track")}

    def rowCount(self, parent: Index = _ROOT) -> int:
        return 0 if parent.isValid() else len(self._tracks)

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        if not index.isValid() or not 0 <= index.row() < len(self._tracks):
            return None
        track = self._tracks[index.row()]
        if role == _TRACK:
            return self.describe(track, index.row())
        return track.title if role == Qt.ItemDataRole.DisplayRole else None
