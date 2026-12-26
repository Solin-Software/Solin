"""Script a local WebSocket peer without opening a network connection."""

import json

from PySide6.QtCore import QObject, QUrl, Signal
from PySide6.QtNetwork import QNetworkRequest
from PySide6.QtWebSockets import QWebSocket, QWebSocketHandshakeOptions, QWebSocketProtocol


class FakeObsSocket(QWebSocket):
    sentMessage = Signal()

    def __init__(self, parent: QObject):
        super().__init__(parent=parent)
        self.url = QUrl()
        self.aborted = False
        self.close_code = 1000
        self.sent: list[dict] = []

    def open(
        self, request: QNetworkRequest | QUrl | str, options: QWebSocketHandshakeOptions | None = None, /
    ) -> None:
        self.url = request.url() if isinstance(request, QNetworkRequest) else QUrl(request)

    def abort(self) -> None:
        self.aborted = True

    def closeCode(self) -> QWebSocketProtocol.CloseCode:
        return QWebSocketProtocol.CloseCode(self.close_code)

    def sendTextMessage(self, message: str, /) -> int:
        self.sent.append(json.loads(message))
        self.sentMessage.emit()
        return len(message)

    def receive(self, op: int, data: dict) -> None:
        self.textMessageReceived.emit(json.dumps({"op": op, "d": data}))

    def emit_event(self, name: str, **data: object) -> None:
        self.receive(5, {"eventType": name, "eventData": data})

    def sent_request(self, name: str) -> dict:
        return next(
            message["d"]
            for message in reversed(self.sent)
            if message["op"] == 6 and message["d"]["requestType"] == name
        )

    def requests(self, name: str) -> list[dict]:
        return [
            message["d"]["requestData"]
            for message in self.sent
            if message["op"] == 6 and message["d"]["requestType"] == name and "requestData" in message["d"]
        ]

    def respond(self, request: str, *, accepted: bool = True, **data: object) -> None:
        self.receive(
            7,
            {
                "requestType": request,
                "requestId": self.sent_request(request)["requestId"],
                "requestStatus": {"result": accepted, "code": 100 if accepted else 600},
                "responseData": data,
            },
        )

    def scene_list(self, *names: str, current: str = "Camera") -> None:
        self.respond(
            "GetSceneList",
            scenes=[{"sceneName": name} for name in reversed(names)],
            currentProgramSceneName=current,
        )

    def ready(self, *, current: str = "Camera", recording: bool = False) -> None:
        self.receive(0, {"rpcVersion": 1})
        self.receive(2, {"negotiatedRpcVersion": 1})
        self.scene_list("Camera", "Lectern", "Media", current=current)
        self.respond("GetRecordStatus", outputActive=recording)
