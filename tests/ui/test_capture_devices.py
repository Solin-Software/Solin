"""Audio device selection with disposable profiles and simulated discovery."""

from unittest.mock import patch

from PySide6.QtCore import QObject
from PySide6.QtQuick import QQuickItem

from solin.features.room.presenter import Room
from solin.features.scenes.recording import ProgramRecording
from tests.support.playback import Transport, simulate_playback
from tests.support.qml import qml, require_type
from tests.support.signals import wait_for_signal, wait_until
from tests.support.window_case import WindowTestCase


class CaptureDeviceTests(WindowTestCase):
    def setUp(self) -> None:
        simulate_playback(self)
        self.enterContext(patch("solin.core.hosted_meeting.service.resolve_hub", return_value=None))
        self.enterContext(patch("solin.core.hosted_meeting.service.lan_address", return_value="127.0.0.1"))
        self.outputs = self.enterContext(
            patch("solin.features.room.presenter.playback_devices", return_value=[])
        )
        self.create_window()
        self.transport = require_type(self.profiles.findChild(Transport), Transport)
        self.room = require_type(self.profiles.findChild(Room), Room)
        self.recorder = require_type(self.profiles.findChild(ProgramRecording), ProgramRecording)

    def token(self) -> str:
        return next(
            cmd["token"] for cmd in reversed(self.transport.commands) if cmd.get("operation") == "devices"
        )

    def reply(self, token: str, *inputs: str, error: str = "") -> None:
        self.transport.sceneEvent.emit(
            dict(
                type="recording",
                operation="devices",
                token=token,
                error=error,
                devices=dict(microphone=[dict(id=key, name=key.upper()) for key in inputs], system_audio=[]),
            )
        )

    def test_scoped_requests_ignore_unrelated_cancelled_and_late_replies(self) -> None:
        self.recorder.refresh()
        recorder = self.token()
        self.room.discover()
        room = self.token()
        self.assertNotEqual(room, recorder)
        self.room.discover()
        self.assertEqual(self.token(), room)
        self.reply(recorder, "recorder")
        self.assertTrue(self.room.property("scanningInputs"))
        self.assertFalse(self.room.property("inputs"))
        self.transport.sceneEvent.emit(dict(type="scene_offline", error="offline"))
        self.assertTrue(self.room.property("inputsFailed"))
        self.room.discover()
        retry = self.token()
        self.reply(room, "stale")
        self.assertTrue(self.room.property("scanningInputs"))
        self.reply(retry, "room")
        self.assertEqual(self.room.property("inputs")[0]["id"], "room")
        self.assertFalse(self.room.property("inputsFailed"))
        self.assertEqual(self.recorder.property("devices")["microphone"][0]["id"], "recorder")
        self.recorder.refresh()
        self.reply(self.token(), error="devices")
        self.assertEqual(self.recorder.property("error"), "devices")
        self.recorder.refresh()
        self.recorder.retire(True)
        self.reply(self.token(), "late")
        self.assertFalse(self.recorder.property("devices"))
        self.recorder.retire(False)

    def dialog(self, setup: bool = False) -> QObject:
        self.open_section("room")
        self.page = next(
            item for item in self.visual_items(self.workspace) if item.objectName() == "roomPage"
        )
        dialog = require_type(self.page.findChild(QObject, "roomSettingsDialog"), QObject)
        qml(dialog).edit(setup)
        if not dialog.property("opened"):
            wait_for_signal(qml(dialog).opened)
        return dialog

    def test_setup_is_a_cancellable_draft(self) -> None:
        dialog = self.dialog(True)
        switch = require_type(dialog.findChild(QQuickItem, "roomHosting"), QQuickItem)
        self.assertTrue(switch.property("checked"))
        qml(dialog).reject()
        if dialog.property("visible"):
            wait_for_signal(qml(dialog).closed)
        self.assertFalse(self.room.property("enabled"))
        qml(dialog).edit(False)
        self.assertFalse(switch.property("checked"))

    def test_saved_devices_survive_accept_before_discovery(self) -> None:
        saved = self.room.property("config") | dict(
            feed="device", input="usb", inputName="Mixer", output="pa", outputName="Speakers"
        )
        self.room.configure(saved)
        dialog = self.dialog()
        self.assertTrue(self.room.property("scanningInputs"))
        qml(dialog).accept()
        self.reply(self.token(), "other")
        self.assertEqual(self.room.property("config"), saved)
        self.room.configure(saved | dict(feed="none", output=""))
        config = self.room.property("config")
        self.assertFalse(config["input"] or config["inputName"] or config["outputName"])
        self.room.configure(saved | dict(input="default"))
        self.assertEqual(self.room.property("config"), config)

    def test_unsaved_choices_survive_reordered_and_missing_devices(self) -> None:
        original = self.room.property("config") | dict(
            feed="device", input="missing", inputName="Mixer", output="saved", outputName="Speakers"
        )
        self.room.configure(original)
        saved = dict(id="saved", name="Speakers")
        other = dict(id="other", name="Headphones")
        self.outputs.return_value = [other, saved]
        dialog = self.dialog()
        tabs = require_type(dialog.findChild(QQuickItem, "roomSettingsTabs"), QQuickItem)
        tabs.setProperty("currentIndex", 1)
        feed = require_type(dialog.findChild(QQuickItem, "roomHallInput"), QQuickItem)
        output = require_type(dialog.findChild(QQuickItem, "roomParticipantOutput"), QQuickItem)
        self.assertTrue(
            wait_until(self.room.devicesChanged, lambda: self.room.property("outputs") == [other, saved])
        )
        self.assertEqual(output.property("currentText"), "Speakers")
        self.reply(self.token(), "usb")
        self.assertIn("Mixer", feed.property("currentText"))
        for control, name in ((feed, "USB"), (output, "Headphones")):
            index = next(i for i in range(control.property("count")) if qml(control).textAt(i) == name)
            qml(control).activated.emit(index)
        self.outputs.return_value = [saved, other]
        self.room.discover()
        self.reply(self.token(), "line", "usb")
        wait_for_signal(self.room.devicesChanged)
        self.assertEqual(feed.property("currentText"), "USB")
        self.assertEqual(output.property("currentText"), "Headphones")
        self.outputs.return_value = []
        self.room.discover()
        self.reply(self.token(), error="devices")
        wait_for_signal(self.room.devicesChanged)
        qml(dialog).accept()
        self.assertEqual(
            self.room.property("config"),
            original | dict(input="usb", inputName="USB", output="other", outputName="Headphones"),
        )
