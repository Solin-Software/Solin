"""On-demand workbook lookup for the timer's active week."""

import re
from dataclasses import dataclass
from datetime import date
from urllib.parse import urlencode

from PySide6.QtCore import QObject, QTimer, QUrl, Signal, Slot
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from solin.core.tasks import Tasks

from .application import DetectedMeetingPart
from .workbook_parser import document_path, parse_document

_TIMEOUT_MS = 12_000
_MAX_BYTES = 512 * 1024
_WEEK_PATH = re.compile(r"/[^/]+/wol/meetings/[^/]+/[^/]+/([0-9]{4})/([0-9]{1,2})/?")
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/158.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
    "Referer": "https://wol.jw.org/",
    "X-Requested-With": "XMLHttpRequest",
}


@dataclass(frozen=True, slots=True)
class _Target:
    token: int
    monday: date
    api_code: str


class WorkbookLookup(QObject):
    """Emit only a validated workbook. Retry with a new token or after invalidation."""

    completed = Signal(int, object)
    idle = Signal()

    def __init__(self, parent: QObject, *, network: QNetworkAccessManager | None = None) -> None:
        super().__init__(parent)
        self._network = network
        self._tasks = Tasks(self, concurrency=1)
        self._tasks.idle.connect(self.idle)
        self.destroyed.connect(self._tasks.shutdown)
        self._start = QTimer(self, singleShot=True)
        self._start.timeout.connect(self._week)
        self._deadline = QTimer(self, singleShot=True)
        self._deadline.timeout.connect(self._abort)
        self._reply: QNetworkReply | None = None
        self._target: _Target | None = None
        self._path: str | None = None
        self._closed = False

    @property
    def running(self) -> bool:
        return self._tasks.running

    def request(self, token: int, monday: date, api_code: str) -> None:
        if self._closed or (self._target is not None and self._target.token == token):
            return
        if monday.weekday() != 0 or not re.fullmatch(r"[A-Za-z0-9_-]+", api_code):
            self.invalidate()
            return
        self._replace(_Target(token, monday, api_code))

    def invalidate(self) -> None:
        self._replace(None)

    def _replace(self, target: _Target | None) -> None:
        self._target = target
        self._path = None
        self._tasks.close()
        if target is None:
            self._start.stop()
        else:
            self._start.start(0)  # Coalesce changes within the same event-loop turn.
        # Publish all state before abort can synchronously retire or replace this request.
        self._abort()

    def close(self) -> None:
        self._closed = True
        self.invalidate()

    def shutdown(self) -> None:
        self.close()
        self._tasks.shutdown()

    @Slot()
    def _week(self) -> None:
        if target := self._target:
            self._get(alias="meetings", date=target.monday.isoformat(), wtlocale=target.api_code)

    def _document(self, path: str | None) -> None:
        if path and self._target:
            self._path = path
            self._get(docid=path.rsplit("/", 1)[1], format="json", snip="yes", wtlocale=self._target.api_code)

    def _publish(self, parts: tuple[DetectedMeetingPart, ...] | None) -> None:
        if parts and self._target:
            self.completed.emit(self._target.token, parts)

    def _get(self, **params: str) -> None:
        request = QNetworkRequest(QUrl(f"https://wol.jw.org/wol/finder?{urlencode(params)}"))
        for key, value in _HEADERS.items():
            request.setRawHeader(key.encode(), value.encode())
        request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.SameOriginRedirectPolicy,
        )
        request.setAttribute(QNetworkRequest.Attribute.CacheSaveControlAttribute, False)
        request.setTransferTimeout(_TIMEOUT_MS)
        if self._network is None:
            self._network = QNetworkAccessManager(self)
        reply = self._network.get(request)
        self._reply = reply
        reply.setReadBufferSize(_MAX_BYTES + 1)
        self.destroyed.connect(reply.abort)
        reply.readyRead.connect(self._check_size)
        reply.finished.connect(reply.deleteLater)
        reply.finished.connect(self._finished)
        self._deadline.start(_TIMEOUT_MS)

    def _release(self, reply: QNetworkReply) -> None:
        self._reply = None
        self._deadline.stop()
        self.destroyed.disconnect(reply.abort)

    @Slot()
    def _abort(self) -> None:
        if reply := self._reply:
            self._release(reply)  # abort() may emit finished synchronously.
            reply.abort()

    @Slot()
    def _check_size(self) -> None:
        reply = self._reply
        if reply is not None and self.sender() is reply and reply.bytesAvailable() > _MAX_BYTES:
            self._abort()

    @Slot()
    def _finished(self) -> None:
        reply, target = self._reply, self._target
        if reply is None or self.sender() is not reply or target is None:
            return
        self._release(reply)
        url = reply.url()
        if (
            reply.error() != QNetworkReply.NetworkError.NoError
            or reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute) != 200
            or url.scheme() != "https"
            or url.authority() != "wol.jw.org"
            or reply.bytesAvailable() > _MAX_BYTES
        ):
            return
        payload = bytes(reply.read(_MAX_BYTES + 1).data())
        if len(payload) > _MAX_BYTES:
            return
        path = self._path
        if path is None:
            match = _WEEK_PATH.fullmatch(url.path())
            if match and (int(match[1]), int(match[2])) == target.monday.isocalendar()[:2]:
                self._tasks.start(lambda stop: document_path(payload, target.api_code, stop), self._document)
        else:
            self._tasks.start(lambda stop: parse_document(payload, path, stop), self._publish)
