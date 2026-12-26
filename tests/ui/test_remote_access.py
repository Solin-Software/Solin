"""Drive remote settings and the temporary rail against an in-memory session."""

from ipaddress import IPv4Address
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PySide6.QtCore import QMetaObject, QObject, QSize, Qt, QUrl
from PySide6.QtGui import QAccessible
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickWindow
from PySide6.QtWidgets import QFileDialog

from solin.bootstrap import UI
from solin.core.lan import LanInterface
from solin.features.remote.presenter import RemoteAccess
from tests.support.qml import QQmlListReference, qml, require_type
from tests.support.signals import wait_until
from tests.support.window_case import ShellCase, WindowTestCase

HARNESS = b"""
import QtQuick
import "design"
import "settings"
import "shell"
import "remote"

InteractionWindow {
    width: 1080
    height: 760
    visible: true
    color: Theme.surface
    QtObject {
        id: backend
        objectName: "backend"
        property bool deferSave: false
        property var state: ({
            enabled: false, busy: false, internet: false, linkOrigin: "", publicHandNames: true,
            network: "", networkOptions: [{label: "LAN", value: "key"}],
            error: "", statusKind: "off", statusMessage: "", locationName: "", passwordHint: "",
            media: { enabled: false, credentialsRequired: true, username: "", endpoint: "https://example.invalid/media/", qrEnabled: false },
            timer: { enabled: false, credentialsRequired: false, username: "", endpoint: "", qrEnabled: false },
            setupEnabled: false, qrDestination: "", qrSource: "", qrAddress: "", qrError: "",
            fingerprint: "", verificationCode: "", sessions: [], timerViewers: 0, sessionError: ""
        })
        signal requested(string action, string target)
        function update(patch) { state = Object.assign({}, state, patch) }
        function clearError() { update({error: ""}) }
        function refreshNetworks() { requested("refresh", "") }
        function setNetwork(value) { update({network: value}) }
        function setInternet(value) { update({internet: value}) }
        function rotateLink() { requested("rotate", state.linkOrigin) }
        function setEnabled(value) { update({enabled: value}) }
        function setScopeEnabled(scope, value) { requested(scope, String(value)) }
        function copyAddress(scope) { requested("copy", scope); return true }
        function openQr(scope) { update({qrDestination: scope, fingerprint: "00:00", verificationCode: "1234"}) }
        function completeSetup() { requested("complete", "setup"); update({qrDestination: ""}) }
        function saveCertificate(file) { requested("certificate", file.toString()) }
        function closeQr() { requested("close", state.qrDestination); update({qrDestination: ""}) }
        function appNames(name) { return ["Media " + name] }
        function saveLocation(name) { update({locationName: name}); return true }
        function saveCredentials(scope, name, first, second) {
            if (first !== second) { update({error: "mismatch"}); return false }
            requested("save", scope)
            if (deferSave) { update({busy: true}); return true }
            update({[scope]: Object.assign({}, state[scope], {username: name})})
            return true
        }
        function disconnectSession(id) { requested("disconnect", id) }
        function disconnectAll() { requested("all", "") }
    }
    RemoteAddressDialog { remote: backend }
    NavigationHost {
        anchors.fill: parent
        navigationBlocked: false
        shortcutsBlocked: false
        footerDescription: ""
        footerText: ""
        footerIcon: Item {}
        tools: [RemoteTool { remote: backend }]
        sections: [Section {
            key: "settings"
            title: "Settings"
            glyph: "settings"
            SettingsView {
                title: "Settings"
                categories: [RemoteSettings { remote: backend }]
            }
        }]
    }
}
"""


class RemoteSettingsTests(ShellCase):
    def test_first_visit_discovers_networks_and_selects_by_key(self) -> None:
        network = LanInterface("test", "LAN", IPv4Address("192.168.0.15"))
        self.enterContext(
            patch("solin.features.remote.presenter.discover_lan_interfaces", return_value=(network,))
        )
        self.open_section("settings")
        page = next(i for i in self.visual_items(self.workspace) if hasattr(i, "selectCategory"))
        remote = require_type(page.property("remote"), RemoteAccess)
        categories = QQmlListReference(page, "categories")
        index = next(i for i in range(categories.count()) if categories.at(i).property("glyph") == "devices")
        qml(page).selectCategory(index, False)
        picker = next(i for i in self.visual_items(page) if i.objectName() == "remoteNetwork")
        self.assertTrue(wait_until(remote.changed, lambda: picker.property("count") == 2))
        picker.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Down)
        self.assertEqual(remote.property("state")["network"], network.selection_key)


class RemoteAccessTests(WindowTestCase):
    def setUp(self) -> None:
        # The file dialog watches this directory until its engine is destroyed.
        self.export_folder = Path(self.enterContext(TemporaryDirectory()))
        self.engine = QQmlApplicationEngine()
        self.addCleanup(self.dispose_engine, self.engine)
        self.engine.loadData(HARNESS, QUrl.fromLocalFile(UI.as_posix() + "/"))
        (root,) = self.engine.rootObjects()
        self.window = require_type(root, QQuickWindow)
        self.activate_window()
        self.engine.incubationController().incubateFor(1000)
        self.backend = qml(require_type(self.window.findChild(QObject, "backend"), QObject))
        self.calls: list[tuple[str, str]] = []
        self.backend.requested.connect(lambda action, target: self.calls.append((action, target)))
        self.app.processEvents()

    def item(self, name: str):
        return qml(
            next(
                i
                for i in self.visual_items(self.window.contentItem())
                if i.isVisible() and i.objectName() == name
            )
        )

    def wait_closed(self) -> None:
        self.assertTrue(
            wait_until(
                qml(self.window).popupBlockingChanged, lambda: not self.window.property("popupBlocking")
            )
        )

    def test_network_and_scope_flags_gate_activation_independently_of_saved_addresses(self) -> None:
        self.assertFalse(self.icon("devices").isVisible())
        host = self.item("remoteEnabled")
        self.assertFalse(host.isEnabled())
        self.item("refreshNetworks").click()
        copy = self.item("mediaCopyAddress")
        before = copy.property("text")
        width = copy.width()
        copy.click()
        self.assertNotEqual(copy.property("text"), before)
        self.assertEqual(copy.width(), width)
        self.assertEqual(self.calls[-2:], [("refresh", ""), ("copy", "media")])
        self.assertFalse(self.item("mediaQr").isEnabled())
        network = self.item("remoteNetwork")
        network.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Down)
        self.assertEqual(network.property("currentValue"), "key")
        host.click()
        self.assertTrue(self.item("quick_devices").isVisible())
        self.assertFalse(self.item("mediaEnabled").isEnabled())
        self.item("timerEnabled").click()
        self.assertEqual(self.calls[-1], ("timer", "true"))
        self.backend.update({"network": "", "networkOptions": []})
        self.assertTrue(host.isEnabled())
        host.click()
        self.assertFalse(self.icon("devices").isVisible())

    def test_internet_needs_no_adapter_and_shows_the_current_timer_policy(self) -> None:
        mode = self.item("remoteMode")
        timer = QAccessible.queryAccessibleInterface(self.item("timerEnabled"))
        local = timer.text(QAccessible.Text.Description)
        mode.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Down)
        self.assertTrue(mode.hasActiveFocus())
        self.assertFalse(
            any(
                item.isVisible() and item.objectName() in {"remoteNetwork", "refreshNetworks", "remoteSetup"}
                for item in self.visual_items(self.window.contentItem())
            )
        )
        self.assertFalse(self.item("rotateLink").isEnabled())
        host = self.item("remoteEnabled")
        self.assertTrue(host.isEnabled())
        host.click()
        self.assertFalse(self.item("mediaEnabled").isEnabled())
        self.assertTrue(self.item("timerEnabled").isEnabled())
        warning = timer.text(QAccessible.Text.Description)
        self.assertTrue(warning)
        self.assertNotEqual(warning, local)
        self.backend.update({"publicHandNames": False})
        self.assertNotEqual(timer.text(QAccessible.Text.Description), warning)
        mode.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Up)
        self.assertTrue(self.item("remoteNetwork").isVisible())
        self.assertTrue(self.item("remoteSetup").isVisible())
        self.assertTrue(host.property("checked"))

    def test_long_internet_address_fits_beside_copy_and_qr_at_compact_width(self) -> None:
        page = next(i for i in self.visual_items(self.window.contentItem()) if hasattr(i, "selectCategory"))
        self.resize_window(self.window, QSize(680, 530))
        qml(page).selectCategory(0, False)
        origin = "https://" + "a" * 32 + ".remote.example"
        address = origin + "/remote/3AXY/timer/"
        timer = {"enabled": True, "username": "operator", "endpoint": address, "qrEnabled": True}
        self.backend.update({"enabled": True, "internet": True, "linkOrigin": origin, "timer": timer})
        self.app.processEvents()
        label = next(i for i in self.visual_items(page) if i.isVisible() and i.property("text") == address)
        self.assertLessEqual(label.property("contentWidth"), label.width())
        self.item("timerCopyAddress").click()
        self.assertEqual(self.calls[-1], ("copy", "timer"))
        self.item("timerQr").click()
        self.assertTrue(self.item("remoteCode").isVisible())
        self.key(Qt.Key.Key_Escape)
        self.wait_closed()

    def test_link_rotation_requires_confirmation_for_the_current_link(self) -> None:
        self.backend.update({"enabled": True, "internet": True, "linkOrigin": "https://one.invalid"})
        rotate = self.item("rotateLink")
        rotate.click()
        self.key(Qt.Key.Key_Escape)
        self.wait_closed()
        rotate.click()
        self.backend.update({"linkOrigin": "https://two.invalid"})
        self.wait_closed()
        self.assertFalse(self.calls)
        rotate.click()
        self.key(Qt.Key.Key_Return)
        self.wait_closed()
        self.assertEqual(self.calls, [("rotate", "https://two.invalid")])
        self.backend.update({"linkOrigin": ""})
        self.assertFalse(rotate.isEnabled())

    def test_credentials_keep_a_rejected_draft_and_discard_secrets_on_save_or_cancel(self) -> None:
        self.backend.update({"enabled": True})
        self.item("mediaCredentials").click()
        self.item("remoteName").setProperty("text", "operator")
        password = self.item("remotePassword")
        confirm = self.item("remoteConfirmation")
        password.setProperty("text", "x")
        confirm.setProperty("text", "y")
        self.item("saveRemoteEdit").click()
        self.assertTrue(password.isVisible())
        self.assertTrue(password.property("text"))
        confirm.setProperty("text", "x")
        self.item("saveRemoteEdit").click()
        self.wait_closed()
        self.assertEqual(self.calls[-1], ("save", "media"))
        self.assertFalse(password.property("text"))
        self.assertFalse(confirm.property("text"))
        self.assertTrue(self.item("mediaEnabled").isEnabled())
        self.item("timerCredentials").click()
        self.assertFalse(self.item("remoteName").property("text"))
        draft = self.item("remotePassword")
        draft.setProperty("text", "x")
        self.key(Qt.Key.Key_Escape)
        self.wait_closed()
        self.assertFalse(draft.property("text"))

    def test_credential_write_failure_leaves_the_editor_available_for_retry(self) -> None:
        self.backend.setProperty("deferSave", True)
        self.item("timerCredentials").click()
        self.item("remoteName").setProperty("text", "operator")
        self.item("remotePassword").setProperty("text", "x")
        self.item("remoteConfirmation").setProperty("text", "x")
        save = self.item("saveRemoteEdit")
        save.click()
        self.assertFalse(save.isEnabled())
        self.key(Qt.Key.Key_Escape)
        self.assertTrue(save.isVisible())
        self.backend.update({"busy": False, "error": "failed"})
        self.assertTrue(save.isVisible())
        self.assertTrue(save.isEnabled())
        save.click()
        self.backend.update({"busy": False, "error": ""})
        self.wait_closed()
        self.assertEqual(self.calls, [("save", "timer")] * 2)

    def test_location_preview_and_reset_at_compact_width(self) -> None:
        page = next(i for i in self.visual_items(self.window.contentItem()) if hasattr(i, "selectCategory"))
        self.resize_window(self.window, QSize(680, 530))
        qml(page).selectCategory(0, False)
        self.app.processEvents()
        self.item("remoteLocation").click()
        self.item("remoteName").setProperty("text", "Hall")
        self.assertIn("Hall", self.item("appNamesPreview").property("text"))
        self.item("saveRemoteEdit").click()
        self.wait_closed()
        self.item("remoteLocation").click()
        self.assertEqual(self.item("remoteName").property("text"), "Hall")
        self.item("remoteName").setProperty("text", "")
        self.item("saveRemoteEdit").click()
        self.wait_closed()

    def test_setup_close_and_invalidation_are_distinct_from_app_qr(self) -> None:
        self.backend.update({"setupEnabled": True})
        self.item("remoteSetup").click()
        self.assertTrue(self.item("saveCertificate").isEnabled())
        self.item("showFingerprint").click()
        # The presenter sends an inline PNG. Exercise the decoder without requesting a URL.
        image = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
        self.backend.update({"qrAddress": "https://example.invalid/setup/", "qrSource": image})
        code = self.item("remoteCode")
        self.assertTrue(wait_until(code.statusChanged, lambda: code.property("sourceSize").width() > 0))
        self.item("setupCopyAddress").click()
        self.assertEqual(self.calls[-1], ("copy", "setup"))
        self.item("closeRemoteQr").click()
        self.wait_closed()
        self.assertEqual(self.calls[-1], ("complete", "setup"))
        self.backend.openQr("setup")
        self.assertFalse(self.item("showFingerprint").property("checked"))
        self.backend.update({"qrDestination": ""})
        self.wait_closed()
        self.backend.openQr("timer")
        self.assertFalse(
            any(
                i.isVisible() and i.objectName() == "saveCertificate"
                for i in self.visual_items(self.window.contentItem())
            )
        )
        self.key(Qt.Key.Key_Escape)
        self.wait_closed()
        self.assertEqual(self.calls[-2:], [("complete", "setup"), ("close", "timer")])

    def test_certificate_export_only_accepts_the_current_guide(self) -> None:
        folder = self.export_folder
        picker = require_type(self.window.findChild(QObject, "certificatePicker"), QObject)
        self.assertTrue(picker.setProperty("options", QFileDialog.Option.DontUseNativeDialog.value))
        picker.setProperty("currentFolder", QUrl.fromLocalFile(str(folder)))
        target = QUrl.fromLocalFile(str(folder / "test.cer"))
        self.backend.openQr("setup")
        self.item("saveCertificate").click()
        self.assertTrue(picker.property("visible"))
        self.backend.update({"qrDestination": ""})
        self.assertFalse(picker.property("visible"))
        self.backend.openQr("setup")
        self.assertTrue(picker.setProperty("selectedFile", target))
        self.assertTrue(QMetaObject.invokeMethod(picker, "accepted"))
        self.assertFalse(self.calls)
        self.item("saveCertificate").click()
        self.assertTrue(picker.setProperty("selectedFile", target))
        self.assertTrue(QMetaObject.invokeMethod(picker, "accepted"))
        self.assertEqual(self.calls, [("certificate", target.toString())])

    def test_stale_disconnect_cannot_target_another_device_or_public_viewer(self) -> None:
        first = {"id": "media:1", "label": "Browser", "scope": "media", "connected": True}
        second = dict(first, id="timer:1", scope="timer", connected=False)
        self.backend.update({"enabled": True, "sessions": [first], "timerViewers": 3})
        self.item("quick_devices").click()
        self.assertTrue(self.item("timerViewers").isVisible())
        self.item("disconnectSession").click()
        self.backend.update({"sessions": [second]})
        self.assertFalse(self.calls)
        self.item("disconnectSession").click()
        self.key(Qt.Key.Key_Return)
        self.assertEqual(self.calls, [("disconnect", "timer:1")])
        self.backend.update({"sessions": [dict(second, pending=True)]})
        self.assertFalse(self.item("disconnectAll").isEnabled())
        self.backend.update({"sessions": [first, second]})
        self.item("disconnectAll").click()
        dialog = require_type(self.window.findChild(QObject, "confirmDisconnect"), QObject)
        self.assertTrue(dialog.property("visible"))
        self.backend.update({"sessions": [first, dict(second, id="timer:2")]})
        self.assertTrue(wait_until(qml(dialog).visibleChanged, lambda: not dialog.property("visible")))
        self.assertEqual(self.calls, [("disconnect", "timer:1")])
        self.item("disconnectAll").click()
        self.key(Qt.Key.Key_Return)
        self.assertEqual(self.calls[-1], ("all", ""))
        self.backend.update({"sessions": []})
        self.assertFalse(self.item("disconnectAll").isEnabled())
        self.backend.update({"enabled": False})
        self.wait_closed()
