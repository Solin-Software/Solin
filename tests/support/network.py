"""Controllable Qt replies for deterministic network and interaction tests."""

import json
from urllib.parse import parse_qs

from PySide6.QtCore import QIODevice, QObject, QUrl
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest


class Reply(QNetworkReply):
    aborted = False
    body = b""

    def __init__(self, request: QNetworkRequest, parent: QObject) -> None:
        super().__init__(parent)
        self.setRequest(request)
        self.open(QIODevice.OpenModeFlag.ReadOnly)

    def abort(self) -> None:
        self.aborted = True
        self.setError(self.NetworkError.OperationCanceledError, "")
        self.finished.emit()

    def bytesAvailable(self) -> int:
        return len(self.body)

    def readData(self, maxlen: int) -> bytes:
        data, self.body = self.body[:maxlen], self.body[maxlen:]
        return data

    def respond(self, data: object, code: int = 200) -> None:
        self.setAttribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute, code)
        self.body = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.readyRead.emit()
        self.setFinished(True)
        self.finished.emit()

    def query(self) -> dict[str, list[str]]:
        return parse_qs(self.request().url().query(QUrl.ComponentFormattingOption.FullyEncoded))


class Network(QNetworkAccessManager):
    def __init__(self) -> None:
        super().__init__()
        self.requests: list[Reply] = []

    def createRequest(
        self,
        op: QNetworkAccessManager.Operation,
        request: QNetworkRequest,
        outgoingData: QIODevice | None = None,
    ) -> Reply:
        reply = Reply(request, self)
        self.requests.append(reply)
        return reply
