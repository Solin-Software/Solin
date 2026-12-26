"""Read-only, virtualized view over the active queue."""

from os.path import splitext

from PySide6.QtCore import (
    QAbstractListModel,
    QByteArray,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    Qt,
    QUrl,
)

from solin.core.media.assets.service import MediaAssetService
from solin.core.media.remote import is_remote

from .preparation import RenderedStill
from .queue import Track

_ROOT = QModelIndex()
_TRACK = Qt.ItemDataRole.UserRole.value + 1
type Index = QModelIndex | QPersistentModelIndex


def describe(track: Track, assets: MediaAssetService, *, current: bool = False) -> dict:
    filename = QUrl(track.path).fileName() if is_remote(track.path) else track.path
    return dict(
        key=track.key,
        title=track.title,
        format="PNG" if isinstance(track, RenderedStill) else splitext(filename)[1][1:].upper(),
        duration=track.playable_duration,
        mediaType=track.media_type,
        thumbnail=assets.frame_url(track.image, current=current)
        if isinstance(track, RenderedStill)
        else assets.url(track.path, track.media_type, current=current, artwork=track.artwork),
    )


class QueueRows(QAbstractListModel):
    def __init__(self, parent: QObject, assets: MediaAssetService):
        super().__init__(parent)
        self._assets = assets
        self._tracks: tuple[Track, ...] = ()

    def replace(self, tracks: tuple[Track, ...]) -> None:
        if self._tracks is tracks:
            return
        self.beginResetModel()
        self._tracks = tracks
        self.endResetModel()

    def roleNames(self) -> dict[int, QByteArray]:
        return {_TRACK: QByteArray(b"track")}

    def rowCount(self, parent: Index = _ROOT) -> int:
        return 0 if parent.isValid() else len(self._tracks)

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        if not index.isValid() or not 0 <= index.row() < len(self._tracks):
            return None
        track = self._tracks[index.row()]
        if role == _TRACK:
            return describe(track, self._assets)
        return track.title if role == Qt.ItemDataRole.DisplayRole else None
