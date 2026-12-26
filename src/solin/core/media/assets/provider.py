"""Hand completed worker images to Qt Quick without a Python callback on Qt's loader thread."""

from concurrent.futures import Future
from uuid import uuid4
from weakref import WeakValueDictionary

from PySide6.QtCore import Property, QMetaObject, QObject, QSize, Qt, QUrl, Signal, Slot
from PySide6.QtGui import QImage
from PySide6.QtQml import QmlElement, QQmlImageProviderBase, qmlEngine
from PySide6.QtQuick import QQuickImageProvider

from .service import MediaAssetService

QML_IMPORT_NAME = "Solin.Media"
QML_IMPORT_MAJOR_VERSION = 1


class MediaImageProvider(QQuickImageProvider):
    """A synchronous lookup of a prepared QImage, with no I/O, decoding or resizing."""

    def __init__(self) -> None:
        super().__init__(QQmlImageProviderBase.ImageType.Image)
        self.active: MediaAssetService | None = None
        self._images: WeakValueDictionary[str, QImage] = WeakValueDictionary()

    def publish(self, image: QImage) -> QUrl:
        key = uuid4().hex
        self._images[key] = image
        return QUrl(f"image://media/{key}")

    def requestImage(self, id: str, size: QSize, requestedSize: QSize, /) -> QImage:
        image = self._images.get(id)
        if image is None:
            return QImage()
        size.setWidth(image.width())
        size.setHeight(image.height())
        return QImage(image)


class _Delivery(QObject):
    """Keep the worker's signal alive even when the requesting delegate is deleted."""

    ready = Signal(object)

    def complete(self, ticket: Future[QImage]) -> None:
        if not ticket.cancelled():
            self.ready.emit(ticket)


class _Subscription:
    ticket: Future[QImage] | None = None

    def cancel(self) -> None:
        ticket, self.ticket = self.ticket, None
        if ticket is not None:
            ticket.cancel()


@QmlElement
class ThumbnailRequest(QObject):
    """One delegate subscription. Recycling detaches just this consumer."""

    sourceChanged = Signal()
    resolutionChanged = Signal()
    readyChanged = Signal()

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._source = QUrl()
        self._resolution = 192
        self._pending = False
        self._ready = QUrl()
        self._image = QImage()
        self._subscription = _Subscription()
        self.destroyed.connect(self._subscription.cancel)
        self._delivery = _Delivery()
        self._delivery.ready.connect(self._publish, Qt.ConnectionType.QueuedConnection)

    @Property(QUrl, notify=readyChanged)
    def ready(self) -> QUrl:
        return self._ready

    def _provider(self) -> MediaImageProvider | None:
        engine = qmlEngine(self)
        provider = engine.imageProvider("media") if engine else None
        return provider if isinstance(provider, MediaImageProvider) else None

    def _get_source(self) -> QUrl:
        return self._source

    def _set_source(self, source: QUrl) -> None:
        if self._source == source:
            return
        self._subscription.cancel()
        self._source = QUrl(source)
        if not self._ready.isEmpty():
            self._ready = QUrl()
            self._image = QImage()
            self.readyChanged.emit()
        self._schedule()
        self.sourceChanged.emit()

    def _get_resolution(self) -> int:
        return self._resolution

    def _set_resolution(self, value: int) -> None:
        if value != self._resolution:
            self._resolution = value
            self._schedule()
            self.resolutionChanged.emit()

    resolution = Property(int, _get_resolution, _set_resolution, notify=resolutionChanged)

    def _schedule(self) -> None:
        # Coalesce property initialization, layout changes and delegate recycling.
        if not self._pending and not self._source.isEmpty():
            self._pending = True
            QMetaObject.invokeMethod(self, "_start", Qt.ConnectionType.QueuedConnection)

    @Slot()
    def _start(self) -> None:
        self._pending = False
        provider = self._provider()
        if provider and provider.active and provider.active.owns(self._source):
            self._subscription.cancel()
            ticket = provider.active.request(self._source, self._resolution)
            self._subscription.ticket = ticket
            ticket.add_done_callback(self._delivery.complete)

    source = Property(QUrl, _get_source, _set_source, notify=sourceChanged)

    @Slot(object)
    def _publish(self, ticket: Future[QImage]) -> None:
        if ticket is not self._subscription.ticket:
            return
        self._subscription.ticket = None
        provider = self._provider()
        image = ticket.result()
        if provider and provider.active and provider.active.owns(self._source) and not image.isNull():
            self._image = image
            self._ready = provider.publish(image)
            self.readyChanged.emit()
