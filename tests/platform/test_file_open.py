import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from uuid import uuid4

from PySide6.QtCore import QObject, QProcess, QUrl, Signal, qInstallMessageHandler
from PySide6.QtGui import QFileOpenEvent, QGuiApplication
from PySide6.QtNetwork import QLocalServer, QLocalSocket

from solin.platform.file_open import FileOpen, arguments
from solin.platform.file_open.ipc import Instance, forward
from tests.support.qt import owned
from tests.support.signals import wait_until


class Receiver(QObject):
    delivered = Signal()

    def __init__(self):
        super().__init__()
        self.calls: list[tuple[str, ...]] = []

    def open_files(self, paths: tuple[str, ...]):
        self.calls.append(paths)
        self.delivered.emit()


class FileOpenTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.first = self.folder / "a b.pdf"
        self.first.touch()
        self.second = self.folder / "vídeo.mp4"
        self.second.touch()
        self.receiver = owned(self, Receiver())
        self.router = owned(self, FileOpen(self.app))
        self.addCleanup(self.router.close)
        self.name = "solin-test-" + uuid4().hex

    def instance(self):
        instance = owned(self, Instance(self.router.enqueue, self.name, self.folder))
        self.addCleanup(instance.close)
        return instance

    def client(self):
        client = owned(self, QLocalSocket())
        self.addCleanup(client.abort)
        client.connectToServer(self.name)
        assert client.waitForConnected(1000)
        return client

    def test_deferred_startup_combines_local_events_and_arguments_then_allows_reopen(self):
        self.router.enqueue(arguments([str(self.first), str(self.folder), str(self.folder / "missing")]))
        for path in (self.first, self.second):
            assert QGuiApplication.sendEvent(self.app, QFileOpenEvent(QUrl.fromLocalFile(str(path))))
        QGuiApplication.sendEvent(self.app, QFileOpenEvent(QUrl("https://example.org")))
        self.router.bind(self.receiver.open_files)
        self.assertFalse(self.receiver.calls)
        assert wait_until(self.receiver.delivered, lambda: bool(self.receiver.calls))
        self.assertEqual(self.receiver.calls, [(str(self.first), str(self.second))])
        QGuiApplication.sendEvent(self.app, QFileOpenEvent(str(self.first)))
        assert wait_until(self.receiver.delivered, lambda: len(self.receiver.calls) == 2)
        self.assertEqual(self.receiver.calls[-1], (str(self.first),))

    def test_local_document_handler_leaves_urls_and_media_in_their_original_batch(self):
        document = self.folder / "Perfil #1.SOLINPROFILE"
        document.touch()
        url = "https://example.org/sample.solinprofile"
        documents = owned(self, Receiver())

        def review(file: QUrl):
            documents.open_files((str(Path(file.toLocalFile())),))

        self.router.bind(None, documents={".solinprofile": review})
        self.router.enqueue((str(self.first), url, str(document), str(self.second)))
        assert wait_until(documents.delivered, lambda: bool(documents.calls))
        self.assertEqual(documents.calls, [(str(document),)])
        self.router.bind(self.receiver.open_files, documents={".solinprofile": review})
        assert wait_until(self.receiver.delivered, lambda: bool(self.receiver.calls))
        self.assertEqual(self.receiver.calls, [(str(self.first), url, str(self.second))])

    def test_fragmented_request_and_ack_retry_across_profile_switch(self):
        server = self.instance()
        assert server.start()
        old = owned(self, Receiver())
        self.router.bind(old.open_files)
        self.router.bind(None)
        url = "https://example.org/audio.mp3"
        identifier = uuid4().hex
        frame = json.dumps({"id": identifier, "paths": [str(self.first), url]}).encode() + b"\n"
        for _ in range(2):
            client = self.client()
            client.write(frame[:-1])
            client.flush()
            client.write(frame[-1:])
            client.flush()
            assert wait_until(client.readyRead, client.canReadLine)
            self.assertEqual(client.readLine().data(), identifier.encode() + b"\n")
            self.router.bind(self.receiver.open_files)
            assert wait_until(self.receiver.delivered, lambda: bool(self.receiver.calls))
        self.router.enqueue((str(self.second),))
        assert wait_until(self.receiver.delivered, lambda: len(self.receiver.calls) >= 2)
        self.assertFalse(old.calls)
        self.assertEqual(self.receiver.calls, [(str(self.first), url), (str(self.second),)])

    def test_idle_client_expires_without_dynamic_socket_slot_warnings(self):
        server = self.instance()
        assert server.start()
        messages: list[str] = []
        previous = qInstallMessageHandler(lambda _, __, message: messages.append(message))
        try:
            client = self.client()
            assert wait_until(
                client.disconnected,
                lambda: client.state() == QLocalSocket.LocalSocketState.UnconnectedState,
            )
        finally:
            qInstallMessageHandler(previous)
        self.assertFalse(self.receiver.calls)
        self.assertFalse([m for m in messages if "QLocalSocket" in m and "abort()" in m])

    def test_lock_lifetime_and_invalid_frames(self):
        first = self.instance()
        second = self.instance()
        assert first.start()
        assert not second.start()
        first.close()
        assert second.start()
        first.close()
        for frame in (b"[]\n", b"bad\n", json.dumps({"id": uuid4().hex, "paths": [True]}).encode() + b"\n"):
            client = self.client()
            client.write(frame)
            client.flush()
            assert wait_until(
                client.disconnected,
                lambda client=client: client.state() == QLocalSocket.LocalSocketState.UnconnectedState,
            )
            self.assertFalse(client.bytesAvailable())
        self.assertFalse(self.receiver.calls)

    def test_client_requires_application_ack(self):
        silent = owned(self, QLocalServer())
        self.addCleanup(silent.close)
        assert silent.listen(self.name)
        assert not forward(self.name, (), timeout=0.05)

    def test_second_process_forwards_arguments_before_creating_services(self):
        server = self.instance()
        assert server.start()
        self.router.bind(self.receiver.open_files)
        client = owned(self, QProcess())
        script = """
import os, sys
from pathlib import Path
from unittest.mock import patch
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["SOLIN_IPC_SERVER_NAME"] = sys.argv.pop(1)
from solin import bootstrap
os.chdir(sys.argv.pop(1))
with patch.object(bootstrap, "_storage", return_value=Path.cwd()), patch.object(
    bootstrap, "create_engine", side_effect=AssertionError
):
    sys.exit(bootstrap.main())
"""
        client.start(
            sys.executable,
            ["-c", script, self.name, str(self.folder), self.first.name, "--native-frame", self.second.name],
        )
        try:
            assert wait_until(
                client.finished, lambda: client.state() == QProcess.ProcessState.NotRunning, timeout_ms=20000
            )
            self.assertEqual(client.exitCode(), 0, client.readAllStandardError().data())
            assert wait_until(self.receiver.delivered, lambda: bool(self.receiver.calls))
            # macOS can resolve /var to /private/var and decompose Unicode in argv.
            first, second = map(Path, self.receiver.calls[0])
            for actual, expected in ((first, self.first), (second, self.second)):
                self.assertTrue(actual.is_absolute())
                self.assertTrue(actual.samefile(expected))
        finally:
            if client.state() != QProcess.ProcessState.NotRunning:
                client.kill()
                client.waitForFinished(3000)
