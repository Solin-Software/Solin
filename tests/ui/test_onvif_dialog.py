"""ONVIF control selection with simulated local and network cameras."""

from unittest.mock import patch

from solin.core.cameras import onvif_discovery
from tests.support.signals import wait_for_signal
from tests.ui.test_camera_dialog import CameraDialogCase

_DEVICE = dict(name="Controller", endpoint="https://head/device")
_PROFILE = dict(name="Main", endpoint="https://head/ptz", profileToken="main")


class OnvifControlTests(CameraDialogCase):
    def setUp(self):
        super().setUp()
        self.discover.return_value = [dict(id="usb", name="Stage", modes=[])]
        self.search.return_value = [_DEVICE]
        self.controls = self.enterContext(
            patch.object(onvif_discovery, "ptz_profiles", return_value=[_PROFILE])
        )
        self.open_camera()
        if self.tasks.running:
            wait_for_signal(self.tasks.idle)
        self.finder = self.field("onvifDialog")

    def open_controls(self):
        self.field("ptzProtocol").setProperty("currentValue", "onvif")
        self.field("findOnvifPtz").click()
        if not self.finder.property("opened"):
            wait_for_signal(self.finder.opened)
        self.search.assert_not_called()
        self.controls.assert_not_called()
        self.field("onvifSearch").click()
        wait_for_signal(self.onvif.changed)

    def apply_controls(self):
        self.field("useOnvifPtz").click()
        if self.finder.property("visible"):
            wait_for_signal(self.finder.closed)
        self.streams.assert_not_called()
        self.assertFalse(self.onvif.controls)
        self.assertFalse(self.field("onvifPassword").property("text"))
        self.assertFalse(self.submissions)

    def test_usb_camera_uses_selected_control_profile_and_explicit_login(self):
        self.controls.return_value = [_PROFILE, dict(_PROFILE, name="Close", profileToken="close")]
        self.open_controls()
        self.assertEqual(self.search.call_args.args[0], "")
        self.field("onvifUsername").setProperty("text", "operator")
        self.field("onvifPassword").setProperty("text", "temporary")
        self.field("onvifConnect").click()
        wait_for_signal(self.onvif.changed)
        self.assertFalse(self.field("onvifUsePtz").isVisible())
        self.field("onvifPtzProfile").setProperty("currentIndex", 1)
        self.field("onvifUseLogin").click()
        self.apply_controls()
        self.assertFalse(self.field("ptzUseStreamCredentials").isVisible())
        self.assertEqual(self.field("ptzUsername").property("text"), "operator")
        self.assertEqual(self.field("ptzPassword").property("text"), "temporary")
        self.field("saveCamera").click()
        wait_for_signal(self.settings.saved)
        camera = self.submissions[-1]["camera"]
        self.assertEqual(camera["deviceId"], "usb")
        self.assertFalse(camera["uri"] or camera["credentialRef"])
        self.assertEqual(camera["ptz"]["endpoint"], _PROFILE["endpoint"])
        self.assertEqual(camera["ptz"]["profileToken"], "close")
        self.assertTrue(camera["ptz"]["credentialRef"])
        self.settings.completed(False)

    def test_control_query_never_borrows_or_replaces_the_stream_login(self):
        self.field("cameraSource").activated.emit(1)
        uri = "rtsp://video.local:8554/main"
        self.field("cameraAddress").setProperty("text", uri)
        self.field("cameraName").setProperty("text", "View")
        self.field("cameraUsername").setProperty("text", "viewer")
        self.field("cameraPassword").setProperty("text", "stream-secret")
        self.controls.side_effect = [onvif_discovery.DiscoveryError("onvif_ptz_missing"), [_PROFILE]]
        self.open_controls()
        self.assertEqual(self.search.call_args.args[0], "video.local")
        self.field("onvifConnect").click()
        wait_for_signal(self.onvif.changed)
        self.assertEqual(self.controls.call_args.args[:3], (_DEVICE["endpoint"], "", ""))
        self.assertTrue(self.field("onvifStatus").isVisible())
        self.assertFalse(self.finder.property("canSave"))
        self.field("onvifUsername").setProperty("text", "operator")
        self.field("onvifPassword").setProperty("text", "temporary")
        self.field("onvifConnect").click()
        wait_for_signal(self.onvif.changed)
        self.assertEqual(self.controls.call_args.args[:3], (_DEVICE["endpoint"], "operator", "temporary"))
        self.apply_controls()
        self.assertEqual(self.field("cameraPassword").property("text"), "stream-secret")
        self.assertEqual(self.field("cameraUsername").property("text"), "viewer")
        self.assertFalse(self.field("ptzPassword").property("text"))
        self.field("saveCamera").click()
        wait_for_signal(self.settings.saved)
        camera = self.submissions[-1]["camera"]
        self.assertEqual(camera["uri"], uri)
        self.assertEqual(camera["name"], "View")
        self.assertTrue(camera["credentialRef"])
        self.assertFalse(camera["ptz"]["credentialRef"])
        self.settings.completed(False)

    def test_cancel_pending_control_query_then_reopen_stream_finder(self):
        self.field("cameraSource").activated.emit(1)
        self.open_controls()
        self.field("onvifConnect").click()
        self.assertTrue(self.onvif.busy)
        self.finder.reject()
        if self.finder.property("visible"):
            wait_for_signal(self.finder.closed)
        self.assertFalse(self.onvif.busy)
        self.field("findOnvif").click()
        if not self.finder.property("opened"):
            wait_for_signal(self.finder.opened)
        self.assertFalse(self.field("useOnvifStream").isEnabled())
        self.assertFalse(self.field("ptzEndpoint").property("text"))
        self.assertFalse(self.onvif.controls or self.onvif.devices)
