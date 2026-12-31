"""Drive OBS Studio through Qt signals without a listening socket or live OBS instance."""

from unittest import TestCase
from unittest.mock import patch

from PySide6.QtCore import QObject, QUrl
from PySide6.QtGui import QGuiApplication

from solin.features.obs.model import ObsSettings
from solin.features.obs.presenter import ObsStudio
from solin.features.obs.thumbnails import SceneThumbnails
from tests.support.obs import FakeObsSocket
from tests.support.qml import require_type
from tests.support.qt import owned
from tests.support.signals import wait_until


class ObsStudioTests(TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self) -> None:
        self.root = owned(self, QObject())
        self.sockets: list[FakeObsSocket] = []
        self.obs = ObsStudio(
            self.root,
            settings=ObsSettings(default_scene="Lectern", media_scene="Media"),
            socket_factory=self._socket,
        )
        self.addCleanup(self.obs.shutdown)
        self.enterContext(patch("solin.features.obs.presenter._SCENE_DELAY_MS", 0))
        self.obs.start()

    def _socket(self, parent: QObject) -> FakeObsSocket:
        socket = FakeObsSocket(parent)
        self.sockets.append(socket)
        return socket

    def _enable(self, *, current: str = "Camera", recording: bool = False) -> FakeObsSocket:
        self.obs.setEnabled(True)
        socket = self.sockets[-1]
        socket.ready(current=current, recording=recording)
        self.assertTrue(self.obs.connected)
        return socket

    def _media(self, active: bool) -> None:
        self.obs.set_media_active(active)
        self.assertTrue(wait_until(self.obs.programChanged, lambda: self.obs.scene_busy))

    def test_disabled_default_and_credential_edits(self) -> None:
        self.assertFalse(self.sockets)
        self.assertFalse(self.obs.setConnection(65536, "secret"))
        self.assertTrue(self.obs.setConnection(4456, "secret "))
        self.obs.setEnabled(True)
        first = self.sockets[-1]
        self.assertEqual(first.url, QUrl("ws://localhost:4456"))
        self.assertTrue(self.obs.setConnection(4457, "other"))
        self.assertTrue(first.aborted)
        first.receive(0, {"rpcVersion": 1})
        self.assertFalse(first.sent)
        self.assertEqual(self.sockets[-1].url.port(), 4457)
        self.assertEqual(self.obs.snapshot().password, "other")

    def test_v5_authentication_and_password_failure(self) -> None:
        self.obs.setConnection(4455, "hello")
        self.obs.setEnabled(True)
        socket = self.sockets[-1]
        socket.receive(0, {"rpcVersion": 3, "authentication": {"salt": "s", "challenge": "c"}})
        (message,) = socket.sent
        self.assertEqual(message["op"], 1)
        self.assertEqual(message["d"]["rpcVersion"], 1)
        self.assertEqual(message["d"]["authentication"], "jT5soV989m/4AIfMkwjmhA7QS2mT1252K4B/676rONM=")
        socket.close_code = 4009
        socket.disconnected.emit()
        self.assertEqual(self.obs.status, "authentication")
        self.assertTrue(socket.aborted)
        self.obs.retry()
        self.assertIsNot(self.sockets[-1], socket)
        self.obs.setConnection(4455, "")
        socket = self.sockets[-1]
        socket.receive(0, {"rpcVersion": 1, "authentication": {"salt": "s", "challenge": "c"}})
        self.assertEqual(self.obs.status, "authentication")
        self.assertFalse(socket.sent)

    def test_projection_end_waits_for_switch_and_restores_previous(self) -> None:
        socket = self._enable()
        self._media(True)
        self.obs.set_media_active(False)
        socket.respond("SetCurrentProgramScene")
        self.assertTrue(
            wait_until(
                self.obs.programChanged,
                lambda: len(socket.requests("SetCurrentProgramScene")) == 2,
            )
        )
        self.assertEqual(
            socket.requests("SetCurrentProgramScene"), [{"sceneName": "Media"}, {"sceneName": "Camera"}]
        )
        socket.respond("SetCurrentProgramScene")
        self.assertEqual(self.obs.currentScene, "Camera")

    def test_projection_respects_an_operator_override(self) -> None:
        socket = self._enable()
        self._media(True)
        socket.emit_event("CurrentProgramSceneChanged", sceneName="Media")
        socket.respond("SetCurrentProgramScene")
        socket.emit_event("CurrentProgramSceneChanged", sceneName="Lectern")
        self.obs.set_media_active(False)
        # A zero-delay edge is dispatched before the next projection edge.
        self.app.processEvents()
        self.assertEqual(socket.requests("SetCurrentProgramScene"), [{"sceneName": "Media"}])
        self.assertEqual(self.obs.currentScene, "Lectern")

    def test_consecutive_media_coalesces_a_transient_stop(self) -> None:
        socket = self._enable()
        self._media(True)
        socket.respond("SetCurrentProgramScene")
        self.obs.set_media_active(False)
        self.obs.set_media_active(True)
        self.app.processEvents()
        self.assertEqual(socket.requests("SetCurrentProgramScene"), [{"sceneName": "Media"}])

    def test_conflicting_program_event_is_reconciled_before_restoring(self) -> None:
        socket = self._enable()
        self._media(True)
        socket.emit_event("CurrentProgramSceneChanged", sceneName="Lectern")
        self.obs.set_media_active(False)
        socket.respond("SetCurrentProgramScene")
        self.assertTrue(self.obs.scene_busy)
        socket.respond("GetCurrentProgramScene", currentProgramSceneName="Media")
        self.assertTrue(
            wait_until(self.obs.programChanged, lambda: len(socket.requests("SetCurrentProgramScene")) == 2)
        )
        self.assertEqual(
            socket.sent_request("SetCurrentProgramScene")["requestData"], {"sceneName": "Camera"}
        )

    def test_projection_returns_to_the_scene_chosen_in_the_panel(self) -> None:
        socket = self._enable()
        self._media(True)
        socket.respond("SetCurrentProgramScene")
        self.assertTrue(self.obs.mediaSceneOnAir)
        self.assertEqual(self.obs.returnScene, "Camera")
        self.obs.setReturnScene("Lectern")
        self.assertEqual(self.obs.returnScene, "Lectern")
        self.assertEqual(socket.requests("SetCurrentProgramScene"), [{"sceneName": "Media"}])
        self._media(False)
        self.assertEqual(
            socket.sent_request("SetCurrentProgramScene")["requestData"], {"sceneName": "Lectern"}
        )

    def test_reconnect_reconciles_projection_using_default_if_previous_scene_disappeared(self) -> None:
        original = self._enable()
        self._media(True)
        original.respond("SetCurrentProgramScene")
        original.disconnected.emit()
        self.obs.set_media_active(False)
        self.obs.retry()
        socket = self.sockets[-1]
        socket.receive(0, {"rpcVersion": 1})
        socket.receive(2, {"negotiatedRpcVersion": 1})
        socket.scene_list("Lectern", "Media", current="Media")
        socket.respond("GetRecordStatus", outputActive=False)
        self.assertEqual(
            socket.sent_request("SetCurrentProgramScene")["requestData"], {"sceneName": "Lectern"}
        )

    def test_refresh_coalesces_notifications_and_keeps_newer_program_event(self) -> None:
        socket = self._enable()
        socket.emit_event("SceneListChanged")
        socket.emit_event("SceneListChanged")
        socket.scene_list("Camera", "Media")
        self.assertIn("Lectern", self.obs.property("scenes"))
        socket.emit_event("CurrentProgramSceneChanged", sceneName="Media")
        socket.scene_list("Camera", "Media")
        self.assertEqual(self.obs.scenes, ["Camera", "Media"])
        self.assertEqual(self.obs.currentScene, "Media")
        socket.emit_event("CurrentSceneCollectionChanging")
        self.assertFalse(self.obs.media_scene_available)
        self.obs.selectScene("Camera")
        self.assertFalse(socket.requests("SetCurrentProgramScene"))
        socket.emit_event("CurrentSceneCollectionChanged")
        socket.scene_list("Camera")
        self.assertEqual(self.obs.scenes, ["Camera"])

    def test_recording_uses_explicit_commands_and_observed_state(self) -> None:
        socket = self._enable()
        self.obs.toggleRecording()
        self.obs.toggleRecording()
        self.assertEqual(sum(msg["d"].get("requestType") == "StartRecord" for msg in socket.sent), 1)
        socket.respond("StartRecord")
        socket.emit_event("RecordStateChanged", outputActive=True, outputState="OBS_WEBSOCKET_OUTPUT_PAUSED")
        socket.respond("GetRecordStatus", outputActive=False)
        self.assertTrue(self.obs.recording)
        self.assertFalse(self.obs.recordingBusy)
        self.obs.toggleRecording()
        socket.respond("StopRecord", accepted=False)
        self.assertTrue(self.obs.recording)
        self.assertFalse(self.obs.recordingBusy)
        self.assertEqual(self.obs.issue, "record")

    def test_freeze_and_close_gate_mutations_and_ignore_late_messages(self) -> None:
        socket = self._enable()
        self.obs.freeze(True)
        self.obs.toggleRecording()
        self.obs.set_media_active(True)
        self.obs.setMediaScene("Camera")
        self.assertEqual(self.obs.snapshot().media_scene, "Media")
        self.assertFalse(socket.requests("SetCurrentProgramScene"))
        self.obs.freeze(False)
        self.assertTrue(wait_until(self.obs.programChanged, lambda: self.obs.scene_busy))
        self.obs.close()
        socket.emit_event("CurrentProgramSceneChanged", sceneName="Media")
        self.assertTrue(socket.aborted)
        self.assertFalse(self.obs.connected)
        self.assertFalse(self.obs.currentScene)
        self.obs.retry()
        self.assertEqual(len(self.sockets), 1)

    def test_thumbnail_scheduler_yields_to_commands_and_retires_stale_views(self) -> None:
        peer = self._enable()
        previews = require_type(self.obs.property("thumbnails"), SceneThumbnails)
        frames = []
        previews.frame.connect(lambda name, data: frames.append((name, data)))
        self.obs.selectScene("Lectern")
        previews.watch("Lectern")
        previews.watch("Media")
        self.app.processEvents()
        self.assertFalse(peer.requests("GetSourceScreenshot"))
        peer.respond("SetCurrentProgramScene")
        self.assertTrue(wait_until(peer.sentMessage, None))
        peer.respond("GetVideoSettings", baseWidth=1080, baseHeight=1920)

        def shots() -> list[dict]:
            return peer.requests("GetSourceScreenshot")

        self.assertTrue(wait_until(peer.sentMessage, lambda: bool(shots())))
        self.assertEqual(len(shots()), 1)
        width, height = shots()[0]["imageWidth"], shots()[0]["imageHeight"]
        self.assertLessEqual(height, 144)
        self.assertAlmostEqual(width / height, 9 / 16, places=2)
        previews.release("Lectern")
        self.obs.toggleRecording()
        peer.respond("StartRecord")
        peer.respond("GetRecordStatus", outputActive=True)
        self.assertTrue(self.obs.recording)
        self.assertEqual(len(shots()), 1)
        peer.respond("GetSourceScreenshot", accepted=False)
        self.assertFalse(frames)
        self.assertTrue(wait_until(peer.sentMessage, lambda: len(shots()) == 2))
        self.assertEqual(shots()[-1]["sourceName"], "Media")
        peer.emit_event("CurrentSceneCollectionChanging")
        peer.emit_event("CurrentSceneCollectionChanged")
        peer.scene_list("Media")
        previews.watch("Media")
        peer.respond("GetSourceScreenshot", imageData="data:image/jpeg;base64,/9j/2Q==")
        self.assertFalse(frames)
        self.assertTrue(wait_until(peer.sentMessage, lambda: len(shots()) == 3))
        peer.respond("GetSourceScreenshot", imageData="https://example.invalid/remote.png")
        self.assertEqual(frames, [("Media", "")])
        self.assertFalse(self.obs.issue)
        self.assertTrue(self.obs.connected)

    def test_thumbnail_timeout_preserves_connection_and_rejects_late_response(self) -> None:
        peer = self._enable()
        frames = []
        previews = require_type(self.obs.property("thumbnails"), SceneThumbnails)
        previews.frame.connect(lambda name, data: frames.append((name, data)))
        with patch("solin.features.obs.client._TIMEOUT", 0):
            previews.watch("Camera")
            self.assertTrue(wait_until(previews.frame, lambda: bool(frames)))
        peer.respond("GetSourceScreenshot", imageData="data:image/jpeg;base64,/9j/2Q==")
        self.assertEqual(frames, [("Camera", "")])
        self.assertFalse(peer.aborted)
        self.assertTrue(self.obs.connected)
        self.obs.selectScene("Media")
        peer.respond("SetCurrentProgramScene")
        self.assertEqual(self.obs.currentScene, "Media")

    def test_hello_timeout_closes_attempt_and_retry_uses_a_new_socket(self) -> None:
        with patch("solin.features.obs.client._TIMEOUT", 0):
            self.obs.setEnabled(True)
            socket = self.sockets[-1]
            self.assertTrue(wait_until(self.obs.statusChanged, lambda: self.obs.status == "timeout"))
        self.assertTrue(socket.aborted)
        self.obs.retry()
        self.assertIsNot(self.sockets[-1], socket)
        self.assertEqual(self.obs.status, "connecting")
