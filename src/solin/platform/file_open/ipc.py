"""Single-owner startup and acknowledged, user-local file-open requests."""

import hashlib
import json
import os
import re
import sys
from collections.abc import Callable
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

from PySide6.QtCore import QLockFile, QTimer, Slot
from PySide6.QtNetwork import QLocalServer, QLocalSocket

from solin.core.releases.runtime import storage_namespace

_MAX_FRAME = 1024**2
_MAX_CLIENTS = 16
_MAX_RECENT = 1024


def endpoint(directory: Path) -> str:
    # Scope even named pipes to the current user and data directory.
    scope = hashlib.sha256(os.fsencode(directory)).hexdigest()[:16]
    return os.environ.get("SOLIN_IPC_SERVER_NAME", "").strip() or f"{storage_namespace()}-{scope}"


def _decode(frame: bytes) -> tuple[str, tuple[str, ...]]:
    request = json.loads(frame)
    if not isinstance(request, dict):
        raise ValueError
    identifier, paths = request.get("id"), request.get("paths")
    if not isinstance(identifier, str) or not re.fullmatch("[0-9a-f]{32}", identifier):
        raise ValueError
    if not isinstance(paths, list) or not all(isinstance(path, str) for path in paths):
        raise ValueError
    return identifier, tuple(paths)


class Instance(QLocalServer):
    """The lock spans the whole application, including profile selection and shutdown."""

    def __init__(self, admit: Callable[[tuple[str, ...]], bool], name: str, directory: Path):
        super().__init__()
        self._name = name
        self._admit = admit
        self._recent: dict[str, None] = {}
        self._clients: set[QLocalSocket] = set()
        directory.mkdir(parents=True, exist_ok=True)
        self._lock = QLockFile(str(directory / (hashlib.sha256(name.encode()).hexdigest() + ".lock")))
        self._lock.setStaleLockTime(0)
        self.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self.newConnection.connect(self._accept)

    def start(self) -> bool:
        if self.isListening():
            return True
        if not self._lock.tryLock(0):
            if self._lock.error() != QLockFile.LockError.LockFailedError:
                raise OSError("Cannot lock the file-open endpoint")
            if sys.platform == "win32":
                import ctypes

                pid, _, _ = self._lock.getLockInfo()
                if pid > 0:
                    ctypes.windll.user32.AllowSetForegroundWindow(pid)
            return False
        if self.listen(self._name):
            return True
        # Only the lock owner may reclaim an unreachable Unix socket.
        probe = QLocalSocket()
        probe.connectToServer(self._name)
        connected = probe.waitForConnected(800)
        error = probe.error()
        probe.abort()
        if not connected and error in (
            QLocalSocket.LocalSocketError.ServerNotFoundError,
            QLocalSocket.LocalSocketError.ConnectionRefusedError,
        ):
            QLocalServer.removeServer(self._name)
            if self.listen(self._name):
                return True
        self.close()
        raise OSError("Cannot start the file-open endpoint")

    def close(self) -> None:
        super().close()
        for client in tuple(self._clients):
            client.abort()
        if self._lock.isLocked():
            self._lock.unlock()

    @Slot()
    def _accept(self) -> None:
        while client := self.nextPendingConnection():
            if len(self._clients) >= _MAX_CLIENTS:
                client.abort()
                client.deleteLater()
                continue
            self._clients.add(client)
            client.setReadBufferSize(_MAX_FRAME + 1)
            client.readyRead.connect(self._ready)
            client.disconnected.connect(self._release)
            QTimer.singleShot(3000, client, client.abort)
            if client.bytesAvailable():
                self._receive(client)

    @Slot()
    def _release(self) -> None:
        if isinstance(client := self.sender(), QLocalSocket):
            self._clients.discard(client)
            client.deleteLater()

    @Slot()
    def _ready(self) -> None:
        if isinstance(client := self.sender(), QLocalSocket):
            self._receive(client)

    def _receive(self, client: QLocalSocket) -> None:
        if client.bytesAvailable() > _MAX_FRAME:
            client.abort()
            return
        if not client.canReadLine():
            return
        try:
            identifier, paths = _decode(bytes(client.readAll().data()))
        except (ValueError, RecursionError):
            client.abort()
            return
        # Admission only queues work. Never enter a session or modal loop in a socket callback.
        if identifier not in self._recent:
            if not self._admit(paths):
                client.abort()
                return
            self._recent[identifier] = None
            if len(self._recent) > _MAX_RECENT:
                del self._recent[next(iter(self._recent))]
        client.write(identifier.encode("ascii") + b"\n")
        client.flush()
        client.disconnectFromServer()


def forward(name: str, paths: tuple[str, ...], *, timeout: float = 15) -> bool:
    """Secondary process only, before constructing the UI. Retry the same identity on ACK loss."""
    identifier = uuid4().hex
    frame = json.dumps({"id": identifier, "paths": paths}).encode("ascii") + b"\n"
    if len(frame) > _MAX_FRAME:
        return False
    expected = identifier.encode("ascii") + b"\n"
    deadline = monotonic() + timeout

    def remaining() -> int:
        return max(0, min(2000, int((deadline - monotonic()) * 1000)))

    while remaining():
        client = QLocalSocket()
        client.setReadBufferSize(len(expected) + 1)
        try:
            client.connectToServer(name)
            if client.waitForConnected(remaining()) and client.write(frame) == len(frame):
                client.flush()
                while client.bytesToWrite() and remaining():
                    if not client.waitForBytesWritten(remaining()):
                        break
                while not client.canReadLine() and remaining():
                    if not client.waitForReadyRead(remaining()):
                        break
                if client.readAll().data() == expected:
                    return True
        finally:
            client.abort()
        sleep(min(0.05, remaining() / 1000))
    return False
