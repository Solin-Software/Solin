"""Asynchronous, single-connection OBS WebSocket transport."""

from collections.abc import Callable
from dataclasses import dataclass
from time import monotonic

from PySide6.QtCore import QObject, QTimer, QUrl, Signal, Slot
from PySide6.QtNetwork import QNetworkProxy
from PySide6.QtWebSockets import QWebSocket

from .protocol import Op, PasswordRequired, Request, decode, encode, identify

_TIMEOUT = 6.0
_AUTHENTICATION_FAILED = 4009

type SocketFactory = Callable[[QObject], QWebSocket]


def websocket(parent: QObject) -> QWebSocket:
    return QWebSocket(parent=parent)


@dataclass(frozen=True, slots=True)
class _Pending:
    request: Request
    deadline: float


class ObsClient(QObject):
    identified = Signal()
    eventReceived = Signal(str, object)
    response = Signal(str, bool, object)
    failed = Signal(str)

    def __init__(self, parent: QObject, *, socket_factory: SocketFactory):
        super().__init__(parent)
        self._socket = socket_factory(self)
        self._socket.setProxy(QNetworkProxy(QNetworkProxy.ProxyType.NoProxy))
        self._socket.setMaxAllowedIncomingMessageSize(4 * 1024 * 1024)
        self._socket.textMessageReceived.connect(self._receive)
        self._socket.disconnected.connect(self._disconnected)
        self._socket.errorOccurred.connect(self._socket_error)
        self._deadline = QTimer(self)
        self._deadline.setSingleShot(True)
        self._deadline.timeout.connect(self._expired)
        self._phase = Op.HELLO
        self._open = False
        self._password = ""
        self._serial = 0
        self._pending: dict[str, _Pending] = {}

    def open(self, port: int, password: str) -> None:
        self._open = True
        self._password = password
        self._deadline.start(round(_TIMEOUT * 1000))
        self._socket.open(QUrl(f"ws://localhost:{port}"))

    def close(self) -> None:
        self._open = False
        self._password = ""
        self._deadline.stop()
        self._pending.clear()
        self._socket.abort()

    @property
    def idle(self) -> bool:
        return self._open and self._phase == Op.REQUEST and not self._pending

    def request(self, request: Request, data: dict | None = None) -> bool:
        if not self._open or self._phase != Op.REQUEST:
            return False
        self._serial += 1
        request_id = str(self._serial)
        payload: dict[str, object] = {"requestType": request.value, "requestId": request_id}
        if data is not None:
            payload["requestData"] = data
        self._pending[request_id] = _Pending(request, monotonic() + _TIMEOUT)
        self._arm_requests()
        return self._send(Op.REQUEST, payload)

    def _send(self, op: Op, data: dict) -> bool:
        if self._socket.sendTextMessage(encode(op, data)) <= 0:
            self.fail("disconnected")
        return self._open

    @Slot(str)
    def _receive(self, text: str) -> None:
        if not self._open:
            return
        try:
            op, data = decode(text)
            if self._phase != Op.REQUEST:
                self._handshake(op, data)
            elif op == Op.RESPONSE:
                self._response(data)
            elif op == Op.EVENT:
                name, payload = data.get("eventType"), data.get("eventData", {})
                if isinstance(name, str) and isinstance(payload, dict):
                    self.eventReceived.emit(name, payload)
        except PasswordRequired:
            self.fail("authentication")
        except ValueError:
            self.fail("protocol")

    def _handshake(self, op: int, data: dict) -> None:
        if self._phase == op == Op.HELLO:
            payload = identify(data, self._password)
            self._password = ""
            self._phase = Op.IDENTIFIED
            self._deadline.start(round(_TIMEOUT * 1000))
            self._send(Op.IDENTIFY, payload)
        elif self._phase == op == Op.IDENTIFIED and data.get("negotiatedRpcVersion") == 1:
            self._phase = Op.REQUEST
            self._deadline.stop()
            self.identified.emit()
        else:
            raise ValueError("Unexpected OBS handshake message.")

    def _response(self, data: dict) -> None:
        request_id = data.get("requestId")
        if not isinstance(request_id, str):
            return
        pending = self._pending.get(request_id)
        if pending is None or data.get("requestType") != pending.request:
            return
        del self._pending[request_id]
        self._arm_requests()
        status, payload = data.get("requestStatus"), data.get("responseData", {})
        accepted = isinstance(status, dict) and status.get("result") is True and isinstance(payload, dict)
        self.response.emit(pending.request.value, accepted, payload if accepted else {})

    def _arm_requests(self) -> None:
        if self._pending:
            deadline = min(item.deadline for item in self._pending.values())
            self._deadline.start(max(1, round(1000 * (deadline - monotonic()))))
        else:
            self._deadline.stop()

    @Slot()
    def _expired(self) -> None:
        if self._phase != Op.REQUEST:
            self.fail("timeout")
            return
        now = monotonic()
        for key, pending in tuple(self._pending.items()):
            if pending.deadline > now:
                continue
            if pending.request not in (Request.SCREENSHOT, Request.VIDEO_SETTINGS):
                self.fail("timeout")
                return
            # Optional screenshots must not disconnect the operator. Late
            # replies are ignored by the same request-id check as commands.
            del self._pending[key]
            self.response.emit(pending.request.value, False, {})
        self._arm_requests()

    @Slot()
    def _disconnected(self) -> None:
        code = self._socket.closeCode().value
        self.fail("authentication" if code == _AUTHENTICATION_FAILED else "disconnected")

    @Slot()
    def _socket_error(self) -> None:
        self._disconnected()

    def fail(self, reason: str) -> None:
        if self._open:
            self.close()
            self.failed.emit(reason)
