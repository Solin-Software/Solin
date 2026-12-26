"""Camera dialog with real Qt delivery, a simulated editor and no capture hardware."""

from unittest.mock import patch

from PySide6.QtCore import QObject, QPointF, Qt, QUrl
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickWindow

from solin.bootstrap import UI
from solin.core.cameras import onvif_discovery
from solin.core.tasks import Tasks
from solin.features.scenes.camera import CameraSettings
from solin.features.scenes.onvif import OnvifDiscovery
from tests.support.qml import qml, require_type
from tests.support.signals import wait_for_signal
from tests.support.window_case import WindowTestCase

HARNESS = b"""
import QtQuick
import "scenes"
import "design"
InteractionWindow {
    id: host
    width: 640
    height: 480
    required property var settings
    required property var discovery
    property var dialog: CameraDialog { editor: model }
    QtObject {
        id: model
        property var cameras: host.settings
        property var onvif: host.discovery
        property bool ready: true
        property bool busy: false
        property string sceneId: "stage"
        property var scene: ({layers: []})
        property var document: ({revision: 1, collectionId: "show", automatic: true,
            collections: [{id:"show", name:"Show"}], cameras: []})
        signal cameraSaved()
    }
}
"""


class CameraDialogCase(WindowTestCase):
    def setUp(self):
        engine = QQmlApplicationEngine()
        self.addCleanup(self.dispose_engine, engine)
        self.tasks = Tasks(engine)
        self.addCleanup(self.tasks.shutdown)
        self.enterContext(patch("solin.core.cameras.vault.store", return_value=True))
        self.enterContext(patch("solin.core.cameras.vault.discard"))
        self.settings = CameraSettings("profile", self.tasks, engine)
        self.addCleanup(self.settings.shutdown)
        self.discover = self.enterContext(patch("solin.features.scenes.camera.discover", return_value=[]))
        self.enterContext(patch.object(self.settings, "_request_permission", self.settings._submit))
        self.search = self.enterContext(patch.object(onvif_discovery, "search", return_value=[]))
        self.streams = self.enterContext(patch.object(onvif_discovery, "streams", return_value=[]))
        self.onvif = OnvifDiscovery(engine, self.tasks)
        self.addCleanup(self.onvif.close)
        engine.setInitialProperties({"settings": self.settings, "discovery": self.onvif})
        engine.loadData(HARNESS, QUrl.fromLocalFile(UI.as_posix() + "/"))
        (root,) = engine.rootObjects()
        self.window = require_type(root, QQuickWindow)
        self.dialog = qml(require_type(root.property("dialog"), QObject))
        self.editor = qml(self.dialog.property("editor"))
        self.submissions: list[dict] = []
        self.settings.saved.connect(self.submissions.append)

    def field(self, name: str):
        return qml(require_type(self.dialog.findChild(QObject, name), QObject))

    def open_camera(self, key="", adding=True):
        self.dialog.openCamera(key, adding)
        if not self.dialog.property("opened"):
            wait_for_signal(self.dialog.opened)
        self.assertTrue(self.window.property("popupBlocking"))
        self.assertLessEqual(self.dialog.property("height"), self.window.height())

    def check_closed(self):
        if self.dialog.property("visible"):
            wait_for_signal(self.dialog.closed)
        self.assertFalse(self.window.property("popupBlocking"))


class CameraDialogTests(CameraDialogCase):
    def test_advanced_capture_is_conditional_and_validates_the_combination(self):
        fmt = dict(width=1280, height=720, pixelFormat="YUYV", nativeFormat="", mediaType="video/x-raw")
        mode = fmt | dict(fpsNumerator=30, fpsDenominator=1)
        self.discover.return_value = [
            dict(id="fixed", name="USB", modes=[mode]),
            dict(
                id="variable",
                name="Stage",
                modes=[mode],
                customSize=True,
                rateRanges=[fmt | dict(shortest=[1, 60], longest=[1, 10])],
            ),
        ]
        self.open_camera()
        if self.tasks.running:
            wait_for_signal(self.tasks.idle)
        modes = self.field("cameraMode")
        modes.activated.emit(1)
        rate = self.field("customRate")
        size = self.field("customSize")
        self.assertFalse(rate.isVisible() or size.isVisible())
        self.field("cameraDevice").activated.emit(1)
        self.assertTrue(size.isVisible())
        self.assertFalse(rate.isVisible())
        modes.activated.emit(1)
        self.assertTrue(rate.isVisible())
        rate.click()
        save = self.field("saveCamera")
        self.assertFalse(save.isEnabled())
        apply_mode = self.field("applyCaptureMode")
        self.field("captureFps").setProperty("text", "61")
        apply_mode.click()
        self.assertFalse(save.isEnabled())
        self.field("captureFps").setProperty("text", "30000/1001")
        apply_mode.click()
        self.assertTrue(save.isEnabled())
        self.assertGreater(modes.property("currentIndex"), 0)
        size.click()
        self.field("captureWidth").setProperty("text", "801")
        self.field("captureHeight").setProperty("text", "600")
        with patch("solin.features.scenes.capture.discover", return_value=[]):
            apply_mode.click()
            wait_for_signal(self.tasks.idle)
        self.assertFalse(save.isEnabled())
        self.field("cancelCaptureMode").click()
        save.click()
        self.assertEqual(
            self.submissions[-1]["camera"]["mode"], fmt | dict(fpsNumerator=30000, fpsDenominator=1001)
        )

    def test_network_failure_retry_and_shared_edit(self):
        self.open_camera()
        self.field("cameraSource").activated.emit(1)
        self.field("cameraName").setProperty("text", "Front")
        self.field("cameraAddress").setProperty("text", "rtsps://camera/live")
        save = self.field("saveCamera")
        save.click()
        self.assertEqual(len(self.submissions), 1)
        self.assertFalse(save.property("enabled"))
        self.settings.completed(False)
        self.assertTrue(self.dialog.property("opened"))
        self.assertTrue(save.property("enabled"))
        save.click()
        args = self.submissions[-1]
        self.assertEqual(args["name"], "Front")
        self.assertEqual(args["camera"]["name"], "Front")
        self.assertEqual(args["camera"]["latency"], 200)
        doc = self.editor.property("document").toVariant()
        self.editor.setProperty("document", doc | {"revision": 2, "cameras": [args["camera"]]})
        self.settings.completed(True)
        self.assertTrue(self.dialog.property("opened"))
        self.editor.cameraSaved.emit()
        self.check_closed()
        self.open_camera(args["camera"]["id"], False)
        self.assertEqual(self.field("cameraAddress").property("text"), args["camera"]["uri"])
        self.field("cameraName").setProperty("text", "Updated")
        save.click()
        self.assertFalse(self.submissions[-1]["adding"])
        self.assertEqual(self.submissions[-1]["camera"], args["camera"] | {"name": "Updated"})
        self.settings.completed(False)
        self.field("cameraPassword").setProperty("text", "temporary")
        self.key(Qt.Key.Key_Escape)
        self.check_closed()
        self.assertFalse(self.field("cameraPassword").property("text"))

    def test_keyboard_focus_keeps_login_above_footer(self):
        self.open_camera()
        self.field("cameraSource").activated.emit(1)
        self.resize_window(self.window, self.window.size())
        for item in self.visual_items(self.window.contentItem()):
            item.ensurePolished()
        password = self.field("cameraPassword")
        self.field("cameraUsername").forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Tab)
        self.assertTrue(password.hasActiveFocus())
        bottom = password.mapToScene(QPointF(0, password.height())).y()
        self.assertLess(bottom, self.field("saveCamera").mapToScene(QPointF()).y())

    def test_inventory_tracks_hotplug_and_stale_document_closes_draft(self):
        self.open_camera()
        if self.tasks.running:
            wait_for_signal(self.tasks.idle)
        self.assertFalse(self.field("cameraDevice").property("enabled"))
        self.discover.return_value = [{"id": "dev", "name": "USB", "modes": []}]
        self.settings.invalidate()
        wait_for_signal(self.tasks.idle)
        self.assertEqual(self.field("cameraDevice").property("currentText"), "USB")
        self.assertEqual(self.field("cameraName").property("text"), "USB")
        self.assertTrue(self.dialog.property("canSave"))
        doc = self.editor.property("document").toVariant()
        self.editor.setProperty("document", doc | {"revision": 2})
        self.check_closed()
        self.assertFalse(self.submissions)

    def test_disconnected_camera_keeps_its_format_while_editing_ptz(self):
        camera = dict(
            id="front",
            name="Front",
            kind="local",
            deviceId="usb",
            mode=dict(
                width=1280,
                height=720,
                fpsNumerator=30000,
                fpsDenominator=1001,
                pixelFormat="NV12",
                nativeFormat="opaque",
                mediaType="video/x-raw",
            ),
            uri="",
            transport="tcp",
            latency=200,
            credentialRef="",
        )
        doc = self.editor.property("document").toVariant()
        self.editor.setProperty("document", doc | {"cameras": [camera]})
        self.discover.return_value = [dict(id="other", name="Other", modes=[])]
        self.open_camera("front", False)
        if self.tasks.running:
            wait_for_signal(self.tasks.idle)
        self.assertEqual(self.field("cameraDevice").property("currentIndex"), -1)
        mode = self.field("cameraMode")
        self.assertFalse(mode.isEnabled())
        self.assertIn("1280", mode.property("displayText"))
        self.field("ptzProtocol").setProperty("currentValue", "visca_ip")
        save = self.field("saveCamera")
        self.assertFalse(save.isEnabled())
        self.field("ptzHost").setProperty("text", "front.invalid")
        self.assertTrue(save.isEnabled())
        save.click()
        (request,) = self.submissions
        binding = dict(protocol="visca_ip", host="front.invalid", port=52381, transport="udp")
        self.assertEqual(request["camera"], camera | {"ptz": binding})
        self.settings.completed(False)
        self.discover.side_effect = TimeoutError
        self.settings.invalidate()
        wait_for_signal(self.tasks.idle)
        self.assertTrue(save.isEnabled())
        self.discover.side_effect = None
        self.settings.invalidate()
        wait_for_signal(self.tasks.idle)
        self.field("cameraDevice").activated.emit(0)
        self.assertTrue(mode.isEnabled())
        self.discover.return_value = []
        self.settings.invalidate()
        wait_for_signal(self.tasks.idle)
        self.assertFalse(save.isEnabled())

    def test_device_selection_suggests_available_names_and_preserves_a_scene_alias(self):
        self.discover.return_value = [
            dict(id="dev", name="USB", modes=[]),
            dict(id="other", name="USB", modes=[]),
        ]
        camera = dict(
            id="saved",
            name="Straße",
            kind="local",
            deviceId="dev",
            mode={},
            uri="",
            transport="tcp",
            latency=200,
            credentialRef="",
        )
        doc = self.editor.property("document").toVariant()
        self.editor.setProperty("document", doc | {"cameras": [camera]})
        self.editor.setProperty("scene", {"layers": [{"name": "STRASSE"}, {"name": "Straße (2)"}]})
        self.open_camera()
        if self.tasks.running:
            wait_for_signal(self.tasks.idle)
        field = self.field("cameraName")
        self.assertEqual(field.property("text"), "Straße (3)")
        self.assertEqual(self.field("cameraSource").property("currentIndex"), 0)
        self.assertFalse(self.field("cameraMode").property("visible"))
        self.field("saveCamera").click()
        self.assertEqual(self.submissions[-1]["camera"], camera)
        self.assertEqual(self.submissions[-1]["name"], "Straße (3)")
        self.settings.completed(False)
        self.field("cameraDevice").activated.emit(1)
        self.assertEqual(field.property("text"), "USB")
        self.assertTrue(self.field("cameraMode").property("visible"))
        field.forceActiveFocus()
        field.selectAll()
        self.key(Qt.Key.Key_X)
        self.field("cameraDevice").activated.emit(0)
        self.field("cameraSource").activated.emit(1)
        self.field("cameraSource").activated.emit(2)
        self.assertTrue(field.property("visible"))
        self.assertEqual(field.property("text"), "x")
        field.setProperty("text", " Straße ")
        self.assertFalse(self.dialog.property("canSave"))
        field.setProperty("text", "Inset")
        self.field("saveCamera").click()
        self.assertEqual(self.submissions[-1]["name"], "Inset")
        self.assertEqual(self.submissions[-1]["camera"], camera)
        self.settings.completed(False)
        self.dialog.reject()
        self.check_closed()
        self.editor.setProperty("scene", {"layers": []})
        self.open_camera("saved")
        self.assertEqual(field.property("text"), "Straße")

    def open_finder(self, *, type_name=False):
        self.open_camera()
        self.field("cameraSource").activated.emit(1)
        if type_name:
            self.field("cameraName").forceActiveFocus()
            self.key(Qt.Key.Key_X)
        self.field("findOnvif").click()
        finder = self.field("onvifDialog")
        if not finder.property("opened"):
            wait_for_signal(finder.opened)
        self.search.assert_not_called()
        return finder

    def test_discovery_only_applies_the_chosen_stream_and_optional_ptz(self):
        finder = self.open_finder()
        device = {"name": "Front", "endpoint": "https://front/device"}
        self.search.return_value = [device]
        self.field("onvifSearch").click()
        self.assertFalse(self.field("onvifSearch").property("enabled"))
        wait_for_signal(self.onvif.changed)
        self.assertEqual(self.search.call_args.args[0], "")
        self.field("onvifUsername").setProperty("text", "demo")
        self.field("onvifPassword").setProperty("text", "temporary")
        stream = {"name": "SD", "uri": "rtsp://front/sd", "endpoint": "", "profileToken": "sd"}
        hd = dict(stream, name="HD", uri="rtsp://front/hd", endpoint="https://front/ptz", profileToken="hd")
        self.streams.return_value = [stream, hd]
        self.field("onvifConnect").click()
        wait_for_signal(self.onvif.changed)
        self.assertEqual(self.streams.call_args.args[:3], (device["endpoint"], "demo", "temporary"))
        self.assertFalse(self.field("onvifUsePtz").property("visible"))
        self.field("onvifStream").setProperty("currentIndex", 1)
        self.assertFalse(self.field("cameraAddress").property("text"))
        self.assertTrue(self.field("onvifUsePtz").property("visible"))
        self.field("onvifUsePtz").click()
        self.field("useOnvifStream").click()
        if finder.property("visible"):
            wait_for_signal(finder.closed)
        self.assertFalse(self.field("onvifPassword").property("text"))
        self.assertFalse(self.field("cameraPassword").property("text"))
        self.assertEqual(self.field("cameraAddress").property("text"), hd["uri"])
        self.assertEqual(self.field("cameraName").property("text"), device["name"])
        self.assertFalse(self.submissions)
        self.field("saveCamera").click()
        (args,) = self.submissions
        self.assertEqual(args["camera"]["uri"], hd["uri"])
        self.assertEqual(args["camera"]["name"], device["name"])
        self.assertEqual(
            args["camera"]["ptz"],
            dict(protocol="onvif", endpoint=hd["endpoint"], profileToken="hd", credentialRef=""),
        )
        self.settings.completed(False)

    def test_discovered_stream_reuses_only_its_saved_connection_and_keeps_typed_name(self):
        saved = dict(
            id="back",
            name="Back",
            kind="rtsp",
            deviceId="",
            mode={},
            uri="rtsp://back:554/main",
            transport="udp",
            latency=50,
            credentialRef="a" * 32,
        )
        doc = self.editor.property("document").toVariant()
        self.editor.setProperty("document", doc | {"cameras": [saved]})
        finder = self.open_finder(type_name=True)
        self.search.return_value = [dict(name="Lobby", endpoint="https://back/device")]
        self.field("onvifSearch").click()
        wait_for_signal(self.onvif.changed)
        stream = dict(name="HD", uri="rtsp://back/main", endpoint="https://back/ptz", profileToken="hd")
        self.streams.return_value = [dict(stream, name="SD", uri="rtsp://back/sub"), stream]
        self.field("onvifConnect").click()
        wait_for_signal(self.onvif.changed)
        self.assertTrue(self.field("onvifUsePtz").property("visible"))
        self.field("onvifStream").setProperty("currentIndex", 1)
        self.assertFalse(self.field("onvifUsePtz").property("visible"))
        self.field("useOnvifStream").click()
        if finder.property("visible"):
            wait_for_signal(finder.closed)
        self.assertEqual(self.field("cameraName").property("text"), "x")
        self.field("saveCamera").click()
        (args,) = self.submissions
        self.assertEqual(args["name"], "x")
        self.assertEqual(args["camera"], saved)
        self.settings.completed(False)

    def test_targeted_search_retry_device_change_and_cancel(self):
        finder = self.open_finder()
        self.field("onvifTarget").setProperty("text", " front ")
        self.search.return_value = [
            {"name": "Front", "endpoint": "https://front/device"},
            {"name": "Side", "endpoint": "https://side/device"},
        ]
        self.field("onvifSearch").click()
        wait_for_signal(self.onvif.changed)
        self.assertEqual(self.search.call_args.args[0], "front")
        self.streams.side_effect = [
            onvif_discovery.DiscoveryError("onvif_authentication_failed"),
            [{"name": "HD", "uri": "rtsp://front/hd", "endpoint": "", "profileToken": "hd"}],
        ]
        connect = self.field("onvifConnect")
        connect.click()
        wait_for_signal(self.onvif.changed)
        self.assertTrue(self.field("onvifStatus").property("visible"))
        self.assertFalse(finder.property("canSave"))
        self.field("onvifUsername").setProperty("text", "demo")
        self.field("onvifPassword").setProperty("text", "private")
        connect.click()
        wait_for_signal(self.onvif.changed)
        self.assertTrue(finder.property("canSave"))
        self.field("onvifDevice").setProperty("currentIndex", 1)
        self.assertFalse(finder.property("canSave"))
        self.assertFalse(self.field("onvifPassword").property("text"))
        self.key(Qt.Key.Key_Escape)
        if finder.property("visible"):
            wait_for_signal(finder.closed)
        self.assertFalse(self.onvif.devices)
        self.assertFalse(self.onvif.streams)
        self.assertTrue(self.dialog.property("opened"))
        self.assertFalse(self.field("cameraAddress").property("text"))

    def test_local_camera_serial_and_ip_drafts(self):
        self.discover.return_value = [{"id": "dev", "name": "USB", "modes": []}]
        self.open_camera()
        if self.tasks.running:
            wait_for_signal(self.tasks.idle)
        self.field("cameraName").setProperty("text", "Stage")
        protocol = self.field("ptzProtocol")
        protocol.setProperty("currentValue", "visca_serial")
        self.assertFalse(self.dialog.property("canSave"))
        self.field("ptzDeviceId").setProperty("text", "COM3")
        self.field("ptzBaudRate").setProperty("currentValue", 38400)
        self.field("ptzCameraAddress").setProperty("value", 5)
        self.field("saveCamera").click()
        self.assertEqual(
            self.submissions[-1]["camera"]["ptz"],
            dict(protocol="visca_serial", deviceId="COM3", baudRate=38400, cameraAddress=5),
        )
        self.settings.completed(False)
        protocol.setProperty("currentValue", "visca_ip")
        self.field("ptzHost").setProperty("text", "cam.local")
        self.field("ptzPort").setProperty("value", 5555)
        self.field("ptzTransport").setProperty("currentIndex", 1)
        self.field("saveCamera").click()
        self.assertEqual(
            self.submissions[-1]["camera"]["ptz"],
            dict(protocol="visca_ip", host="cam.local", port=5555, transport="tcp"),
        )
        self.settings.completed(False)
        protocol.setProperty("currentValue", "onvif")
        self.assertFalse(self.field("ptzUseStreamCredentials").property("visible"))
        self.field("ptzEndpoint").setProperty("text", "https://cam/ptz")
        self.field("ptzProfileToken").setProperty("text", "main")
        self.field("ptzUsername").setProperty("text", "operator")
        self.field("ptzPassword").setProperty("text", "private")
        self.field("saveCamera").click()
        wait_for_signal(self.settings.saved)
        self.assertTrue(self.submissions[-1]["camera"]["ptz"]["credentialRef"])
        self.assertNotIn("private", str(self.submissions))
        self.settings.completed(False)
        self.key(Qt.Key.Key_Escape)
        self.check_closed()
        self.assertFalse(self.field("ptzPassword").property("text"))

    def test_edit_keeps_saved_ptz_login_until_explicit_reuse_or_removal(self):
        camera = dict(
            id="front",
            name="Front",
            kind="rtsp",
            uri="rtsp://front/live",
            transport="udp",
            latency=100,
            mode={},
            deviceId="",
            credentialRef="a" * 32,
            ptz=dict(
                protocol="onvif", endpoint="https://front/ptz", profileToken="main", credentialRef="b" * 32
            ),
        )
        doc = self.editor.property("document").toVariant()
        self.editor.setProperty("document", doc | {"cameras": [camera]})
        self.open_camera("front", False)
        save = self.field("saveCamera")
        save.click()
        self.assertEqual(self.submissions[-1]["camera"], camera)
        self.settings.completed(False)
        reuse = self.field("ptzUseStreamCredentials")
        reuse.click()
        save.click()
        self.assertEqual(self.submissions[-1]["camera"]["ptz"]["credentialRef"], camera["credentialRef"])
        self.settings.completed(False)
        reuse.click()
        self.field("ptzClearCredentials").click()
        save.click()
        self.assertFalse(self.submissions[-1]["camera"]["ptz"]["credentialRef"])
        self.settings.completed(False)
        self.field("ptzProtocol").setProperty("currentValue", "")
        save.click()
        self.assertFalse(self.submissions[-1]["camera"]["ptz"])
        self.settings.completed(False)

    def test_stale_camera_cancels_pending_stream_request_and_erases_logins(self):
        finder = self.open_finder()
        self.search.return_value = [{"name": "Front", "endpoint": "https://front/device"}]
        self.field("onvifSearch").click()
        wait_for_signal(self.onvif.changed)
        self.field("onvifUsername").setProperty("text", "demo")
        self.field("onvifPassword").setProperty("text", "private")
        self.field("onvifConnect").click()
        self.assertTrue(self.onvif.busy)
        self.editor.setProperty("sceneId", "other")
        self.assertFalse(self.onvif.busy)
        self.check_closed()
        self.assertFalse(finder.property("visible"))
        self.assertFalse(self.field("onvifPassword").property("text"))
        self.assertFalse(self.submissions)

    def test_reopening_cannot_undo_the_clear_of_an_authenticated_address(self):
        self.open_camera()
        self.field("cameraSource").activated.emit(1)
        address = self.field("cameraAddress")
        address.setProperty("text", "rtsp://user:private@front/live")
        password = self.field("cameraPassword")
        password.setProperty("text", "temporary")
        password.clear()
        self.dialog.reject()
        self.check_closed()
        self.open_camera()
        self.field("cameraSource").activated.emit(1)
        address.undo()
        password.undo()
        self.assertFalse(address.property("text"))
        self.assertFalse(password.property("text"))
