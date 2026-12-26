"""Session-shared annual typeface with a versioned, profile-independent disk cache."""

from hashlib import sha256
from io import BytesIO
from logging import getLogger
from pathlib import Path

from PySide6.QtCore import QIODevice, QObject, QSaveFile, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QFontDatabase
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from solin.core.tasks import Tasks

_URL = "https://b.jw-cdn.org/fonts/wt-clear-text/1.029/Wt-ClearText-Bold.woff2"
_VERSION = sha256(_URL.encode()).hexdigest()[:12]
_MAX_DOWNLOAD = 1024 * 1024
_MAX_FONT = 4 * 1024 * 1024
_RETRY_MS = 30_000


def _read(path: Path) -> bytes:
    try:
        with path.open("rb") as stream:
            data = stream.read(_MAX_FONT + 1)
    except OSError:
        return b""
    return data if len(data) <= _MAX_FONT else b""


def _convert(data: bytes) -> bytes:
    if (
        len(data) < 48
        or data[:4] != b"wOF2"
        or int.from_bytes(data[8:12]) != len(data)
        or int.from_bytes(data[16:20]) > _MAX_FONT
    ):
        raise ValueError("Invalid year text font response")

    from fontTools.ttLib import TTFont

    output = BytesIO()
    with TTFont(BytesIO(data)) as font:
        font.flavor = None
        font.save(output)
    return output.getvalue()


def _save(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    file = QSaveFile(str(path))
    if not file.open(QIODevice.OpenModeFlag.WriteOnly) or file.write(data) != len(data) or not file.commit():
        raise OSError(file.errorString())


class YearTextFont(QObject):
    ready = Signal()
    activityChanged = Signal()

    def __init__(self, cache: Path, parent: QObject, *, network: QNetworkAccessManager | None = None):
        super().__init__(parent)
        self._cache = cache
        self._path = cache / "fonts" / f"Wt-ClearText-Bold-{_VERSION}.ttf"
        self._network = network
        self._reply: QNetworkReply | None = None
        self._tasks = Tasks(self)
        self._tasks.idle.connect(self.activityChanged)
        self._retry = QTimer(self, singleShot=True)
        self._retry.timeout.connect(self.ensure)
        self._delay = _RETRY_MS
        self._users = 0
        self._closed = False
        self._id = -1
        self.family = ""

    @classmethod
    def shared(cls, cache: Path, parent: QObject) -> "YearTextFont":
        for font in parent.findChildren(cls, options=Qt.FindChildOption.FindDirectChildrenOnly):
            if font._cache == cache and not font._closed:
                return font
        return cls(cache, parent)

    @property
    def running(self) -> bool:
        return self._reply is not None or self._tasks.running

    def acquire(self) -> None:
        self._users += 1

    def release(self) -> None:
        self._users -= 1
        if self._users:
            return
        self._closed = True
        self._retry.stop()
        self._tasks.close()
        if self._reply is not None:
            self._reply.abort()
        if self._id >= 0:
            QFontDatabase.removeApplicationFont(self._id)

    def shutdown(self) -> None:
        if self._closed:
            self._tasks.shutdown()

    @Slot()
    def ensure(self) -> None:
        if self._closed or self.family or self.running or self._retry.isActive():
            return
        path = self._path
        self._tasks.start(lambda _: _read(path), self._cached)
        self.activityChanged.emit()

    def _register(self, data: bytes | None) -> bool:
        if not data or len(data) > _MAX_FONT:
            return False
        font_id = QFontDatabase.addApplicationFontFromData(data)
        if font_id < 0:
            return False
        families = QFontDatabase.applicationFontFamilies(font_id)
        if not families:
            QFontDatabase.removeApplicationFont(font_id)
            return False
        self._id = font_id
        self.family = families[0]
        return True

    def _cached(self, data: bytes | None) -> None:
        if self._register(data):
            self.ready.emit()
            return
        if self._network is None:
            self._network = QNetworkAccessManager(self)
        request = QNetworkRequest(QUrl(_URL))
        request.setTransferTimeout(15_000)
        request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.ManualRedirectPolicy,
        )
        reply = self._network.get(request)
        self._reply = reply
        reply.setReadBufferSize(_MAX_DOWNLOAD + 1)
        reply.readyRead.connect(self._check_size)
        reply.finished.connect(reply.deleteLater)
        reply.finished.connect(self._received)

    @Slot()
    def _check_size(self) -> None:
        if self._reply is not None and self._reply.bytesAvailable() > _MAX_DOWNLOAD:
            self._reply.abort()

    @Slot()
    def _received(self) -> None:
        reply = self._reply
        if reply is None or self.sender() is not reply:
            return
        self._reply = None
        if not self._closed:
            if (
                reply.error() == QNetworkReply.NetworkError.NoError
                and reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute) == 200
                and 0 < reply.bytesAvailable() <= _MAX_DOWNLOAD
            ):
                data = bytes(reply.readAll().data())
                self._tasks.start(lambda _: _convert(data), self._converted)
            else:
                self._failed()
        self.activityChanged.emit()

    def _converted(self, data: bytes | None) -> None:
        if not data or not self._register(data):
            self._failed()
            return
        path = self._path
        self._tasks.start(lambda _: _save(path, data), lambda _: None)
        self.ready.emit()

    def _failed(self) -> None:
        getLogger(__name__).warning("Year text font unavailable, retrying in %d ms", self._delay)
        self._retry.start(self._delay)
        self._delay = min(self._delay * 2, 300_000)
