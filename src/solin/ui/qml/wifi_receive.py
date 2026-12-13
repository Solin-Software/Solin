"""Qt Quick presentation adapter for the Wi-Fi receive session."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import (
    Property,
    QAbstractListModel,
    QCoreApplication,
    QEvent,
    QModelIndex,
    QObject,
    Qt,
    QUrl,
    Signal,
    Slot,
)
from PySide6.QtGui import QGuiApplication, QImage, QPixmap
from PySide6.QtQuick import QQuickImageProvider
from PySide6.QtQuickWidgets import QQuickWidget

from solin.styles import icons
from solin.styles.theme import PALETTE, qss_rgba
from solin.ui.qml.host import apply_qml_theme, configure_qml_host
from solin.ui.qml.svg_icons import SvgIconProvider

if TYPE_CHECKING:
    from collections.abc import Callable

    from solin.controllers.wifi_receive_session import WifiReceiveSession
    from solin.ui.media_info import MediaInfoService
    from solin.ui.qr_generation import QrGenerationSessionFactory


def _upload_labels(locale: str) -> dict[str, str]:
    return {
        "lang": locale,
        "title": QCoreApplication.translate("WifiReceiveSession", "Send Media"),
        "subtitle": QCoreApplication.translate(
            "WifiReceiveSession",
            "Select or drag photos, videos or audio files",
        ),
        "btn_label": QCoreApplication.translate("WifiReceiveSession", "Send media"),
        "drop_hint": QCoreApplication.translate("WifiReceiveSession", "Drag files here"),
        "success": QCoreApplication.translate("WifiReceiveSession", "✓ File sent!"),
        "error": QCoreApplication.translate("WifiReceiveSession", "Upload error"),
    }


def _upload_theme() -> dict[str, str]:
    return {
        "bg": PALETTE.bg0,
        "surface": PALETTE.surface,
        "surface2": PALETTE.surface_hover_strong,
        "border": PALETTE.border,
        "border2": PALETTE.border_muted,
        "accent": PALETTE.accent,
        "accent_hover": PALETTE.accent_selection,
        "accent_soft": qss_rgba(PALETTE.accent, 0.12),
        "accent_subtle": qss_rgba(PALETTE.accent, 0.03),
        "accent_subtle_hover": qss_rgba(PALETTE.accent, 0.09),
        "text": PALETTE.text_primary,
        "text_on_accent": PALETTE.text_on_accent,
        "muted": PALETTE.text_muted,
        "ok": PALETTE.success,
        "err": PALETTE.danger,
    }


class _Images(QQuickImageProvider):
    def __init__(self) -> None:
        super().__init__(QQuickImageProvider.ImageType.Image)
        self._images: dict[str, QImage] = {}
        self._lock = Lock()

    def put(self, key: str, image: QImage) -> None:
        with self._lock:
            self._images[key] = image

    def discard(self, key: str) -> None:
        with self._lock:
            self._images.pop(key, None)

    def requestImage(self, id_str, size, requested_size):  # noqa: N802
        with self._lock:
            image = self._images.get(id_str.partition("/")[0])
        if image is None:
            return QImage()
        size.setWidth(image.width())
        size.setHeight(image.height())
        return image


_MEDIA_TYPES = frozenset(("image", "video", "audio"))

_ID_ROLE = Qt.ItemDataRole.UserRole + 1
_TITLE_ROLE = _ID_ROLE + 1
_KIND_ROLE = _ID_ROLE + 2
_THUMBNAIL_ROLE = _ID_ROLE + 3


@dataclass(slots=True)
class _MediaRow:
    media_id: str
    title: str
    kind: str
    image_key: str
    original_name: str
    thumbnail: str = ""

    @property
    def display_name(self) -> str:
        if Path(self.original_name).stem == self.title:
            return self.original_name
        return self.title


class WifiReceivedMediaModel(QAbstractListModel):
    count_changed = Signal()

    def __init__(self, images: _Images, parent: QObject) -> None:
        super().__init__(parent)
        self._rows: list[_MediaRow] = []
        self._position_by_id: dict[str, int] = {}
        self._images = images
        self._thumbnail_revision = 0

    def roleNames(self):  # noqa: N802
        return {
            _ID_ROLE: b"mediaId",
            _TITLE_ROLE: b"mediaTitle",
            _KIND_ROLE: b"mediaKind",
            _THUMBNAIL_ROLE: b"thumbnailSource",
        }

    def rowCount(self, parent: QModelIndex | None = None) -> int:  # noqa: N802
        return 0 if parent is not None and parent.isValid() else len(self._rows)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < len(self._rows):
            return None
        row = self._rows[index.row()]
        if role == _ID_ROLE:
            return row.media_id
        if role == _TITLE_ROLE or role == Qt.ItemDataRole.DisplayRole:
            return row.display_name
        if role == _KIND_ROLE:
            return row.kind
        if role == _THUMBNAIL_ROLE:
            return row.thumbnail
        return None

    def _count(self) -> int:
        return len(self._rows)

    count = Property(int, _count, notify=count_changed)

    def append(self, entry: dict[str, Any]) -> _MediaRow:
        kind = entry["type"]
        row = _MediaRow(
            media_id=entry["media_id"],
            title=entry["title"],
            kind=kind if kind in _MEDIA_TYPES else "file",
            image_key=f"item-{entry['media_id']}",
            original_name=entry["orig_name"],
        )
        position = len(self._rows)
        self.beginInsertRows(QModelIndex(), position, position)
        self._rows.append(row)
        self._position_by_id[row.media_id] = position
        self.endInsertRows()
        self.count_changed.emit()
        return row

    @Slot(str)
    def remove_entry(self, media_id: str) -> None:
        position = self._position_by_id.get(media_id)
        if position is None:
            return
        self.beginRemoveRows(QModelIndex(), position, position)
        row = self._rows.pop(position)
        del self._position_by_id[media_id]
        for shifted in range(position, len(self._rows)):
            self._position_by_id[self._rows[shifted].media_id] = shifted
        self._images.discard(row.image_key)
        self.endRemoveRows()
        self.count_changed.emit()

    @Slot()
    def clear(self) -> None:
        if not self._rows:
            return
        self.beginResetModel()
        for row in self._rows:
            self._images.discard(row.image_key)
        self._rows.clear()
        self._position_by_id.clear()
        self.endResetModel()
        self.count_changed.emit()

    @Slot(str, str)
    def set_title(self, media_id: str, title: str) -> None:
        position = self._position_by_id.get(media_id)
        if position is None:
            return
        row = self._rows[position]
        if row.title != title:
            row.title = title
            index = self.index(position)
            self.dataChanged.emit(index, index, [_TITLE_ROLE, Qt.ItemDataRole.DisplayRole])

    def set_thumbnail(self, media_ids: tuple[str, ...], pixmap: QPixmap) -> None:
        if not media_ids or pixmap.isNull():
            return
        image = pixmap.toImage()
        self._thumbnail_revision += 1
        revision = self._thumbnail_revision
        for media_id in media_ids:
            position = self._position_by_id.get(media_id)
            if position is None:
                continue
            row = self._rows[position]
            self._images.put(row.image_key, image)
            row.thumbnail = f"image://wifiimages/{row.image_key}/{revision}"
            index = self.index(position)
            self.dataChanged.emit(index, index, [_THUMBNAIL_ROLE])


class WifiReceiveBridge(QObject):
    """Present the session and translate UI intents into application actions."""

    state_changed = Signal()
    qr_changed = Signal()
    page_hidden = Signal()
    add_requested = Signal(dict)
    add_all_requested = Signal(list)
    play_requested = Signal(dict)

    def __init__(
        self,
        session: WifiReceiveSession,
        *,
        locale: Callable[[], str],
        qr_generation_session_factory: QrGenerationSessionFactory,
        media_info_service_factory: Callable[[QObject], MediaInfoService],
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self.images = _Images()
        self.media = WifiReceivedMediaModel(self.images, self)
        self._session = session
        self._locale = locale
        self._qr = qr_generation_session_factory.create(parent=self)
        self._media_info = media_info_service_factory(self)
        self._has_media_requests = False
        self._media_generation = 0
        self._requesting_media: tuple[str, str] | None = None
        self._qr_url = ""
        self._qr_source = ""
        self._qr_failed = False
        self._qr_revision = 0
        session.state_changed.connect(self._sync_state)
        session.media_added.connect(self._add_media)
        session.media_removed.connect(self.media.remove_entry)
        session.media_reset.connect(self._reset_media)
        session.title_changed.connect(self.media.set_title)
        self._qr.ready.connect(self._on_qr_ready)
        self._qr.failed.connect(self._on_qr_failed)
        self._media_info.info_ready.connect(self._on_media_info)
        for entry in session.received_entries():
            self._add_media(entry)
        self._sync_state()

    def _state(self) -> str:
        return self._session.state

    def _url(self) -> str:
        return self._session.url

    def _start_error_code(self) -> str:
        return self._session.start_error_code

    def _inactivity_stopped(self) -> bool:
        return self._session.inactivity_stopped

    def _get_qr_source(self) -> str:
        return self._qr_source

    def _get_qr_failed(self) -> bool:
        return self._qr_failed

    state = Property(str, _state, notify=state_changed)
    url = Property(str, _url, notify=state_changed)
    startErrorCode = Property(str, _start_error_code, notify=state_changed)
    inactivityStopped = Property(bool, _inactivity_stopped, notify=state_changed)
    qrSource = Property(str, _get_qr_source, notify=qr_changed)
    qrFailed = Property(bool, _get_qr_failed, notify=qr_changed)

    @Slot()
    def _sync_state(self) -> None:
        url = self._session.url if self._session.state == "active" else ""
        if url != self._qr_url:
            self._qr_url = url
            self._qr_source = ""
            self._qr_failed = False
            self.images.discard("qr")
            if url:
                if not self._qr.start(url):
                    self._qr_failed = True
            else:
                self._qr.cancel()
            self.qr_changed.emit()
        self.state_changed.emit()

    @Slot(bytes)
    def _on_qr_ready(self, data: bytes) -> None:
        if not self._qr_url:
            return
        image = QImage.fromData(data)
        if image.isNull():
            self._on_qr_failed()
            return
        self._qr_revision += 1
        self.images.put("qr", image)
        self._qr_source = f"image://wifiimages/qr/{self._qr_revision}"
        self.qr_changed.emit()

    @Slot()
    def _on_qr_failed(self) -> None:
        if self._qr_url:
            self._qr_failed = True
            self.qr_changed.emit()

    @Slot(dict)
    def _add_media(self, entry: dict[str, Any]) -> None:
        generation = self._media_generation
        row = self.media.append(entry)
        if generation == self._media_generation and row.kind in _MEDIA_TYPES:
            self._has_media_requests = True
            path = entry["path"]
            previous_request = self._requesting_media
            self._requesting_media = path, row.media_id
            try:
                self._media_info.request(path, row.kind, require_title=entry["resolve_title"])
            finally:
                self._requesting_media = previous_request

    @Slot()
    def _reset_media(self) -> None:
        self._media_generation += 1
        if self._has_media_requests:
            self._has_media_requests = False
            self._media_info.clear()
        self.media.clear()

    @Slot(str, QPixmap, str)
    def _on_media_info(self, path: str, pixmap: QPixmap, title: str) -> None:
        if not self._has_media_requests:
            return
        request = self._requesting_media
        if request is not None and request[0] == path:
            # Inline cache replay only needs to populate the newly appended row.
            media_ids = (request[1],)
        else:
            media_ids = self._session.received_ids_for_path(path)
        self.media.set_thumbnail(media_ids, pixmap)
        if title:
            self._session.update_title(media_ids, title)

    @Slot()
    def start(self) -> None:
        self._session.start(_upload_labels(self._locale()), _upload_theme())

    @Slot()
    def stop(self) -> None:
        self._session.stop()

    @Slot(result=bool)
    def copyLink(self) -> bool:  # noqa: N802
        if self._session.state != "active" or not self._session.url:
            return False
        QGuiApplication.clipboard().setText(self._session.url)
        return True

    @Slot(str)
    def addMedia(self, media_id: str) -> None:  # noqa: N802
        entry = self._session.received_entry(media_id)
        if entry and self._session.state == "active":
            self.add_requested.emit(entry)

    @Slot(str)
    def removeMedia(self, media_id: str) -> None:  # noqa: N802
        if self._session.state == "active":
            self._session.remove_received_entry(media_id)

    @Slot()
    def addAll(self) -> None:  # noqa: N802
        entries = self._session.received_entries()
        if entries and self._session.state == "active":
            self.add_all_requested.emit(entries)

    @Slot(str)
    def playMedia(self, media_id: str) -> None:  # noqa: N802
        entry = self._session.received_entry(media_id)
        if entry and entry["type"] in _MEDIA_TYPES and self._session.state == "active":
            self.play_requested.emit(entry)

    def refresh_upload_page(self) -> None:
        self._session.update_upload_page(_upload_labels(self._locale()), _upload_theme())

    def cleanup(self) -> None:
        self._qr.close()
        self._reset_media()


class WifiReceivePage(QQuickWidget):
    """Mount the Qt Quick page in the desktop stack."""

    def __init__(
        self,
        session: WifiReceiveSession,
        *,
        locale: Callable[[], str],
        qr_generation_session_factory: QrGenerationSessionFactory,
        media_info_service_factory: Callable[[QObject], MediaInfoService],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._session = session
        self.bridge = WifiReceiveBridge(
            session,
            locale=locale,
            qr_generation_session_factory=qr_generation_session_factory,
            media_info_service_factory=media_info_service_factory,
            parent=self,
        )
        self.qml_load_handle = configure_qml_host(
            self,
            type_name="WifiReceiveView",
            clear_color=PALETTE.bg0,
            context_properties={"receiver": self.bridge, "receivedMedia": self.bridge.media},
            image_providers={
                "wifiimages": self.bridge.images,
                "wifiicons": SvgIconProvider(
                    {
                        "wifi": icons.ICON_NAV_WIFI,
                        "copy": icons.ICON_COPY,
                        "check": icons.ICON_CHECK,
                        "add": icons.ICON_PLUS,
                        "trash": icons.ICON_TRASH,
                        "play": icons.ICON_PLAY,
                        "audio": icons.ICON_MUSIC,
                        "video": icons.ICON_VIDEO,
                        "image": icons.ICON_IMAGE,
                        "file": icons.ICON_FILE,
                    },
                    default_icon="wifi",
                ),
            },
            mouse_tracking=True,
            dismiss_text_focus_on_pointer_press=True,
            defer_load=True,
        )

    def apply_theme(self) -> None:
        apply_qml_theme(self)
        self.bridge.refresh_upload_page()

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange and hasattr(self, "bridge"):
            self.engine().retranslate()
            self.bridge.refresh_upload_page()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._session.set_visible(True)

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        self.bridge.page_hidden.emit()
        self._session.set_visible(False)

    def cleanup(self) -> None:
        self.qml_load_handle.cancel()
        try:
            if self.rootObject() is not None:
                self.setSource(QUrl())
        finally:
            self.bridge.cleanup()
