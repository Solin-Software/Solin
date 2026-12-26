"""Engine-owned, asynchronous congregation search and schedule lookup."""

import json
from urllib.parse import urlencode

from PySide6.QtCore import Property, QObject, QTimer, QUrl, Signal, Slot
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from . import directory

_API = "https://hub.jw.org/meetings/api"
_DEBOUNCE_MS = 900
_TIMEOUT_MS = 15_000
_MAX_BYTES = 256 * 1024
_CACHE_SIZE = 8


class MeetingLookup(QObject):
    suggestionsChanged = Signal()
    statusChanged = Signal()
    resolved = Signal(str, dict)

    def __init__(
        self, parent: QObject | None = None, *, network: QNetworkAccessManager | None = None
    ) -> None:
        super().__init__(parent)
        self._network = network if network is not None else QNetworkAccessManager(self)
        self._debounce = QTimer(self, singleShot=True)
        self._debounce.timeout.connect(self._search)
        self._deadline = QTimer(self, singleShot=True)
        self._deadline.timeout.connect(self._fail)
        self._reply: QNetworkReply | None = None
        self._query = ""
        self._cache: dict[str, tuple[directory.Match, ...]] = {}
        self._matches: tuple[directory.Match, ...] = ()
        self._selected: directory.Match | None = None
        self._status = "idle"

    @Property(list, notify=suggestionsChanged)
    def suggestions(self) -> list[dict[str, str]]:
        return [dict(name=m.name, formattedName=m.formatted_name) for m in self._matches]

    @Property(str, notify=statusChanged)
    def status(self) -> str:
        return self._status

    def _publish(self, status: str, rows: tuple[directory.Match, ...] = ()) -> None:
        changed = self._matches != rows
        previous = self._status
        self._status, self._matches = status, rows
        if changed:
            self.suggestionsChanged.emit()
        if previous != status and self._status == status:
            self.statusChanged.emit()

    @Slot()
    def reset(self) -> None:
        self._cancel()
        self._cache.clear()
        self._publish("idle")

    @Slot(str)
    def search(self, text: str) -> None:
        self._cancel()
        query = text.strip()
        if not 4 <= len(query) <= 256 or not query.isprintable():
            self._publish("idle")
        elif (rows := self._cache.get(query.casefold())) is not None:
            self._publish("results" if rows else "empty", rows)
        else:
            self._query = query
            self._debounce.start(_DEBOUNCE_MS)
            self._publish("typing")

    @Slot()
    def _search(self) -> None:
        self._request("congregations", congregationName=self._query)
        self._publish("searching")

    @Slot(int)
    def select(self, index: int) -> None:
        if type(index) is not int or not 0 <= index < len(self._matches):
            return
        self._selected = self._matches[index]
        self._request(
            "meeting-search", first=directory.MAX_RESULTS, meetingLocationEventGuid=self._selected.guid
        )
        self._publish("loading")

    def _request(self, endpoint: str, **params: str | int) -> None:
        request = QNetworkRequest(QUrl(f"{_API}/{endpoint}?{urlencode(params)}"))
        request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.ManualRedirectPolicy,
        )
        request.setAttribute(QNetworkRequest.Attribute.CacheSaveControlAttribute, False)
        reply = self._network.get(request)
        self._reply = reply
        reply.setReadBufferSize(_MAX_BYTES + 1)
        self.destroyed.connect(reply.abort)
        reply.readyRead.connect(self._check_size)
        reply.finished.connect(reply.deleteLater)
        reply.finished.connect(self._finished)
        self._deadline.start(_TIMEOUT_MS)

    def _cancel(self) -> None:
        self._debounce.stop()
        self._query = ""
        self._selected = None
        # abort() can emit finished synchronously.
        reply = self._reply
        if reply is not None:
            self._release(reply)
            reply.abort()

    def _release(self, reply: QNetworkReply) -> None:
        self._reply = None
        self._deadline.stop()
        self.destroyed.disconnect(reply.abort)

    @Slot()
    def _fail(self) -> None:
        self._cancel()
        self._publish("unavailable")

    @Slot()
    def _check_size(self) -> None:
        reply = self._reply
        if reply is not None and self.sender() is reply and reply.bytesAvailable() > _MAX_BYTES:
            self._fail()

    @Slot()
    def _finished(self) -> None:
        reply = self._reply
        if reply is None or self.sender() is not reply:
            return
        self._release(reply)
        selected, self._selected = self._selected, None
        code = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        if code == 429:
            self._publish("rateLimited")
            return
        if code != 200 or reply.error() != QNetworkReply.NetworkError.NoError:
            self._publish("unavailable")
            return
        body = reply.read(_MAX_BYTES + 1)
        if body.size() > _MAX_BYTES:
            self._publish("unavailable")
            return
        try:
            data = json.loads(bytes(body.data()).decode("utf-8"))
            if selected is None:
                rows = directory.matches(data)
                if len(self._cache) >= _CACHE_SIZE:
                    self._cache.pop(next(iter(self._cache)))
                self._cache[self._query.casefold()] = rows
                self._publish("results" if rows else "empty", rows)
                return
            slots = directory.schedule(data, selected.guid)
        except (ValueError, RecursionError):
            self._publish("unavailable")
            return
        if not slots:
            self._publish("missing")
            return
        status = "ready" if len(slots) == 2 else "incomplete"
        self._publish(status)
        if self._status == status:
            self.resolved.emit(selected.name, slots)
