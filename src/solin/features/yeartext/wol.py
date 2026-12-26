"""Cancellable requests for WOL's localized annual text snippet."""

import json
import re
from urllib.parse import urlencode

from PySide6.QtCore import QObject, QTimer, QUrl, Signal, Slot
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

_TIMEOUT_MS = 12_000
_MAX_BYTES = 64 * 1024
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


def _plain(html: str) -> str:
    # Leave incomplete trailing markup alone without rescanning it for every '<'.
    head, end, tail = html.rpartition(">")
    return " ".join((re.sub(r"<[^>]+>", "", head + end) + tail).split())


def parse(payload: bytes) -> tuple[str, str]:
    """Keep WOL's final nonempty paragraph as the localized reference."""
    try:
        data = json.loads(payload.decode("utf-8"))
    except (ValueError, RecursionError):
        return "", ""
    if not isinstance(data, dict) or not data.get("exists"):
        return "", ""
    content = data.get("content")
    if not isinstance(content, str) or not content:
        return "", ""
    # Split at closing tags first so repeated unclosed paragraphs take linear work.
    lines = []
    for block in re.split(r"</p>", content, flags=re.IGNORECASE)[:-1]:
        opening = re.search(r"<p", block, re.IGNORECASE)
        if opening and (line := _plain(block[opening.end() :].partition(">")[2])):
            lines.append(line)
    if not lines:
        return _plain(content), ""
    if len(lines) == 1:
        return lines[0], ""
    return "\n".join(lines[:-1]), lines[-1]


class Finder(QObject):
    finished = Signal(bytes)

    def __init__(self, parent: QObject):
        super().__init__(parent)
        self._network: QNetworkAccessManager | None = None
        self._reply: QNetworkReply | None = None
        self._deadline = QTimer(self, singleShot=True)
        self._deadline.timeout.connect(self._fail)

    @property
    def running(self) -> bool:
        return self._reply is not None

    def request(self, year: int, language: str) -> None:
        self.cancel()
        query = urlencode(dict(docid=f"110{year}800", format="json", snip="yes", wtlocale=language))
        request = QNetworkRequest(QUrl(f"https://wol.jw.org/wol/finder?{query}"))
        for key, value in _HEADERS.items():
            request.setRawHeader(key.encode(), value.encode())
        request.setAttribute(QNetworkRequest.Attribute.CacheSaveControlAttribute, False)
        request.setTransferTimeout(_TIMEOUT_MS)
        if self._network is None:
            self._network = QNetworkAccessManager(self)
        reply = self._network.get(request)
        self._reply = reply
        reply.setReadBufferSize(_MAX_BYTES + 1)
        reply.readyRead.connect(self._check_size)
        reply.finished.connect(reply.deleteLater)
        reply.finished.connect(self._finished)
        self._deadline.start(_TIMEOUT_MS)

    def cancel(self) -> None:
        self._deadline.stop()
        reply, self._reply = self._reply, None
        if reply is not None:
            reply.abort()

    @Slot()
    def _check_size(self) -> None:
        reply = self._reply
        if reply is not None and self.sender() is reply and reply.bytesAvailable() > _MAX_BYTES:
            self._fail()

    @Slot()
    def _fail(self) -> None:
        self.cancel()
        self.finished.emit(b"")

    @Slot()
    def _finished(self) -> None:
        reply = self._reply
        if reply is None or self.sender() is not reply:
            return
        self._deadline.stop()
        self._reply = None
        if (
            reply.error() != QNetworkReply.NetworkError.NoError
            or reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute) != 200
            or reply.bytesAvailable() > _MAX_BYTES
        ):
            self.finished.emit(b"")
            return
        self.finished.emit(bytes(reply.read(_MAX_BYTES + 1).data()))
