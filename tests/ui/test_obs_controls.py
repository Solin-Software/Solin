"""Mount the OBS settings and controls in the desktop shell with no live endpoints."""

from PySide6.QtCore import QBuffer, QIODevice, QMetaObject, QObject, QUrl
from PySide6.QtGui import QColor, QImage, QImageWriter
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickItem, QQuickWindow

from solin.bootstrap import UI
from solin.features.obs.model import ObsSettings
from solin.features.obs.presenter import ObsStudio
from solin.features.obs.thumbnails import SceneThumbnails
from tests.support.obs import FakeObsSocket
from tests.support.qml import qml, require_type
from tests.support.qt import owned
from tests.support.signals import wait_until
from tests.support.window_case import WindowTestCase

_HARNESS = b"""
import QtQuick
import QtQuick.Layouts
import "design"
import "obs"
import "settings"

InteractionWindow {
    width: 1060
    height: 640
    visible: true
    color: Theme.surface

    RowLayout {
        anchors.fill: parent
        SettingsView {
            Layout.fillWidth: true
            Layout.fillHeight: true
            categoryOpen: true
            categories: [ObsSettings { obs: obsModel }]
        }
        ColumnLayout {
            Layout.preferredWidth: 290
            Layout.fillHeight: true
            Loader { sourceComponent: panel.headerActions }
            ObsPanel { id: panel; Layout.fillWidth: true; Layout.fillHeight: true; obs: obsModel }
            ObsSceneButton { objectName: "obsRoute"; obs: obsModel }
        }
    }
}
"""


class ObsControlsTests(WindowTestCase):
    def setUp(self) -> None:
        root = owned(self, QObject())
        self.sockets: list[FakeObsSocket] = []
        self.obs = ObsStudio(root, settings=ObsSettings(media_scene="Media"), socket_factory=self._socket)
        self.addCleanup(self.obs.shutdown)
        self.obs.start()
        self.engine = QQmlApplicationEngine()
        self.addCleanup(self.dispose_engine, self.engine)
        self.engine.rootContext().setContextProperty("obsModel", self.obs)
        self.warnings = []
        self.engine.warnings.connect(self.warnings.extend)
        self.engine.loadData(_HARNESS, QUrl.fromLocalFile(UI.as_posix() + "/"))
        (window,) = self.engine.rootObjects()
        self.window = require_type(window, QQuickWindow)
        self.engine.incubationController().incubateFor(1000)
        self._items = list(self.visual_items(self.window.contentItem()))
        for item in self._items:
            item.ensurePolished()
        self._items.extend(self.visual_items(self.window.contentItem()))

    def _socket(self, parent: QObject) -> FakeObsSocket:
        socket = FakeObsSocket(parent)
        self.sockets.append(socket)
        return socket

    def item(self, name: str) -> QObject:
        if (root_child := self.window.findChild(QObject, name)) is not None:
            return root_child
        for item in self.visual_items(self.window.contentItem()):
            if item.objectName() == name:
                return item
            if (child := item.findChild(QObject, name)) is not None:
                return child
        raise AssertionError(f"Missing OBS control {name}")

    def invoke(self, name: str, method: str) -> None:
        self.assertTrue(QMetaObject.invokeMethod(self.item(name), method))

    def assert_no_qml_warnings(self) -> None:
        self.assertEqual([warning.toString() for warning in self.warnings], [])

    def test_connection_draft_cancel_validation_and_save(self) -> None:
        self.invoke("obsEditConnection", "click")
        dialog = self.item("obsConnectionDialog")
        port = self.item("obsPort")
        password = self.item("obsPassword")
        port.setProperty("text", "65536")
        self.assertFalse(dialog.property("canSave"))
        port.setProperty("text", "4457")
        password.setProperty("text", "draft")
        self.assertTrue(dialog.property("canSave"))
        self.assertTrue(QMetaObject.invokeMethod(dialog, "reject"))
        self.assertEqual(self.obs.snapshot().port, 4455)
        self.assertEqual(self.obs.snapshot().password, "")

        self.invoke("obsEditConnection", "click")
        self.assertEqual(port.property("text"), "4455")
        port.setProperty("text", "4458")
        password.setProperty("text", "saved")
        self.assertTrue(QMetaObject.invokeMethod(dialog, "accept"))
        self.assertEqual(self.obs.snapshot().port, 4458)
        self.assertEqual(self.obs.snapshot().password, "saved")
        self.assertFalse(self.sockets)
        self.assert_no_qml_warnings()

    def test_visible_cards_render_snapshots_and_toggle_back_to_list(self) -> None:
        self.obs.setEnabled(True)
        socket = self.sockets[-1]
        socket.ready()
        self.assertTrue(wait_until(socket.sentMessage, None))
        socket.respond("GetVideoSettings", accepted=False)
        self.assertTrue(wait_until(socket.sentMessage, lambda: bool(socket.requests("GetSourceScreenshot"))))
        grid = self.item("obsScenes")
        first = require_type(grid.property("currentItem"), QQuickItem)
        self.assertEqual(first.property("text"), socket.requests("GetSourceScreenshot")[0]["sourceName"])
        picture = next(i for i in self.visual_items(first) if i.objectName() == "obsSceneImage")
        jpg = QImage(160, 90, QImage.Format.Format_RGB32)
        jpg.fill(QColor("red"))
        encoded = QBuffer()
        encoded.open(QIODevice.OpenModeFlag.WriteOnly)
        self.assertTrue(QImageWriter(encoded, b"jpeg").write(jpg))
        socket.respond(
            "GetSourceScreenshot",
            imageData="data:image/jpeg;base64," + bytes(encoded.data().toBase64().data()).decode("ascii"),
        )
        self.assertTrue(wait_until(qml(picture).statusChanged, lambda: picture.property("paintedWidth") > 0))
        self.invoke("obsShowThumbnails", "click")
        self.assertFalse(self.obs.snapshot().thumbnails)
        self.window.grabWindow()
        self.assertLess(grid.property("cellHeight"), 50)
        self.assertFalse(
            any(
                i.objectName() == "obsSceneImage"
                for i in self.visual_items(require_type(grid.property("currentItem"), QQuickItem))
            )
        )
        self.assertFalse(socket.requests("SetCurrentProgramScene"))
        self.invoke("obsShowThumbnails", "click")
        self.assertTrue(self.obs.snapshot().thumbnails)
        self.assertTrue(wait_until(socket.sentMessage, None))
        socket.respond("GetVideoSettings", baseWidth=1920, baseHeight=1080)
        self.assertTrue(
            wait_until(socket.sentMessage, lambda: len(socket.requests("GetSourceScreenshot")) > 1)
        )
        self.assert_no_qml_warnings()

    def test_scroll_replaces_visible_demand_and_hidden_window_releases_it(self) -> None:
        self.obs.setEnabled(True)
        socket = self.sockets[-1]
        socket.ready()
        socket.emit_event("SceneListChanged")
        names = [f"Scene {i}" for i in range(60)]
        socket.scene_list(*names, current=names[0])
        self.assertTrue(wait_until(socket.sentMessage, None))
        socket.respond("GetVideoSettings", baseWidth=1920, baseHeight=1080)
        self.assertTrue(wait_until(socket.sentMessage, lambda: bool(socket.requests("GetSourceScreenshot"))))
        grid = self.item("obsScenes")
        grid.setProperty("currentIndex", len(names) - 1)
        qml(grid).positionViewAtEnd()
        self.window.grabWindow()
        socket.respond("GetSourceScreenshot", accepted=False)
        self.assertTrue(
            wait_until(socket.sentMessage, lambda: len(socket.requests("GetSourceScreenshot")) > 1)
        )
        self.assertIn(socket.requests("GetSourceScreenshot")[-1]["sourceName"], names[30:])
        self.window.hide()
        self.app.processEvents()
        frames = []
        previews = require_type(self.obs.property("thumbnails"), SceneThumbnails)
        previews.frame.connect(lambda name, data: frames.append(name))
        socket.respond("GetSourceScreenshot", accepted=False)
        self.assertFalse(frames)
        self.assertTrue(self.obs.connected)
        self.assertFalse(socket.requests("SetCurrentProgramScene"))
        self.assert_no_qml_warnings()

    def test_player_button_and_panel_recording_use_server_state(self) -> None:
        button = self.item("obsRoute")
        self.assertFalse(button.property("visible"))
        self.obs.setEnabled(True)
        socket = self.sockets[-1]
        socket.ready()
        self.assertTrue(button.property("visible"))
        self.assertFalse(button.property("checked"))
        self.invoke("obsRoute", "click")
        self.assertFalse(button.property("enabled"))
        socket.respond("SetCurrentProgramScene")
        self.assertTrue(button.property("checked"))
        self.assertTrue(button.property("enabled"))

        record = self.item("obsRecord")
        self.invoke("obsRecord", "click")
        socket.sent_request("StartRecord")
        self.assertFalse(record.property("enabled"))
        socket.respond("StartRecord")
        socket.respond("GetRecordStatus", outputActive=True)
        self.assertTrue(self.obs.recording)
        self.assertTrue(record.property("enabled"))

        self.obs.freeze(True)
        self.assertFalse(button.property("enabled"))
        self.assertFalse(record.property("enabled"))
        self.assert_no_qml_warnings()
