"""Exercise room scene editing and tool navigation without devices or a meeting server."""

from unittest.mock import patch

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickItem

from solin.core.hosted_meeting.service import HostedMeetingService, MeetingState
from solin.features.room.presenter import Room
from solin.features.scenes.presenter import SceneEditor, Scenes
from tests.support.playback import Transport, simulate_playback
from tests.support.qml import qml, require_type
from tests.support.signals import wait_for_signal, wait_until
from tests.support.window_case import ShellCase


class RoomSceneEditorTests(ShellCase):
    def setUp(self):
        simulate_playback(self)
        self.enterContext(patch("solin.features.scenes.devices.subscribe"))
        self.enterContext(patch("solin.core.hosted_meeting.service.resolve_hub", return_value=None))
        self.enterContext(patch("solin.features.room.presenter.playback_devices", return_value=[]))
        super().setUp()
        self.resize_window(self.window, QSize(1280, 800))
        self.open_section("room")
        session = self.workspace.property("session")
        self.room = require_type(session.property("room"), Room)
        self.scenes = require_type(session.property("scenes"), Scenes)

    def item(self, name: str) -> QQuickItem:
        self.engine.incubationController().incubateFor(1000)
        for item in self.visual_items(self.window.contentItem()):
            item.ensurePolished()
            if item.objectName() == name and item.isVisible():
                return item
        self.fail(f"Missing visible control {name}")

    def wait_for_menu_close(self):
        self.assertTrue(
            wait_until(
                qml(self.window).popupBlockingChanged, lambda: not self.window.property("popupBlocking")
            )
        )

    def open_editor(self) -> SceneEditor:
        self.item("roomScenes").forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Return)
        self.wait_for_stack(self.stack())
        self.assertTrue(self.window.property("canGoBack"))
        page = self.stack().property("currentItem")
        editor = require_type(self.scenes.property("roomEditor"), SceneEditor)
        self.assertIs(page.property("editor"), editor)
        self.assertTrue(wait_until(editor.documentChanged, lambda: bool(editor.ready)))
        return editor

    def test_prepare_sources_before_hosting_and_keep_app_selection(self):
        self.show_wide_workspace()
        self.open_section("scenes")
        self.assertTrue(wait_until(self.scenes.documentChanged, lambda: bool(self.scenes.ready)))
        before = self.scenes.property("document")["scenes"], self.scenes.property("sceneId")
        self.open_section("room")
        editor = self.open_editor()
        self.assertFalse(self.room.active)
        self.assertFalse(self.item("programScene").isEnabled())
        for name in ("projectScene", "sceneProfiles"):
            self.assertFalse(self.stack().property("currentItem").findChild(QQuickItem, name).isVisible())
        editor.selectScene(editor.property("document")["mediaId"])
        original = editor.property("scene")["layers"]
        qml(self.item("addSource")).click()
        qml(self.item("addParticipants")).click()
        wait_for_signal(editor.saved)
        layer = editor.property("layer")
        self.assertEqual((layer["kind"], layer["sourceId"]), ("participants", "participants"))
        self.wait_for_menu_close()
        self.key(Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        wait_for_signal(editor.saved)
        self.assertEqual(editor.property("scene")["layers"], original)
        self.back(Qt.FocusReason.ShortcutFocusReason)
        self.wait_for_stack(self.stack())
        self.item("roomPage")
        self.open_section("scenes")
        self.assertEqual(
            (self.scenes.property("document")["scenes"], self.scenes.property("sceneId")), before
        )
        self.assertTrue(self.item("sceneProfiles").isEnabled())
        self.assertTrue(self.item("projectScene").isEnabled())

    def test_room_options_and_detached_preview_stay_with_the_room(self):
        self.show_wide_workspace()
        room = self.open_editor()
        automatic = self.scenes.property("document")["automatic"]
        qml(self.item("sceneSettings")).click()
        qml(self.item("setAutomatic")).click()
        wait_for_signal(room.saved)
        self.assertFalse(room.property("document")["automatic"])
        self.assertEqual(self.scenes.property("document")["automatic"], automatic)
        self.wait_for_menu_close()
        scene = room.property("sceneId")
        qml(self.item("sceneOptions_" + scene)).click()
        qml(self.item("openSceneWindow")).click()
        window = next(
            w for w in QGuiApplication.topLevelWindows() if w.isVisible() and w.property("sceneId") == scene
        )
        self.addCleanup(window.close)
        preview = require_type(window.findChild(QQuickItem, "detailPreview"), QQuickItem)
        self.assertIs(preview.property("editor"), room)
        self.wait_for_menu_close()
        self.back(Qt.FocusReason.MouseFocusReason)
        self.wait_for_stack(self.stack())
        self.item("roomPage")
        self.assertTrue(window.isVisible())
        self.assertEqual(preview.property("sceneId"), scene)

    def test_compact_editor_takes_only_on_request_and_back_preserves_spotlight(self):
        self.resize_window(self.window, QSize(760, 640))
        self.room.configure(self.room.property("config") | {"enabled": True})
        service = require_type(self.room.findChild(HostedMeetingService), HostedMeetingService)
        service._update(state=MeetingState.LIVE, output="live")
        self.addCleanup(service._update, state=MeetingState.IDLE)
        self.assertTrue(wait_until(self.scenes.documentChanged, lambda: bool(self.scenes.ready)))
        transport = require_type(self.profiles.findChild(Transport), Transport)
        serial = 0

        def confirm():
            nonlocal serial
            for command in transport.commands:
                if command["action"] == "scenes" and command["serial"] > serial:
                    serial = command["serial"]
                    transport.sceneEvent.emit(
                        dict(
                            type="scene_result",
                            serial=command["serial"],
                            liveId=command["liveId"],
                            programId=command["programId"],
                            roomId=command["roomId"],
                            roomReady=bool(command["roomId"]),
                        )
                    )

        self.assertTrue(self.scenes.preview_room((1,)))
        confirm()
        self.assertTrue(self.scenes.take_room())
        confirm()
        self.assertTrue(self.scenes.roomLive)
        room = self.open_editor()
        before = room.programId
        self.assertTrue(before)
        media = room.property("document")["mediaId"]
        room.selectScene(media)
        self.assertEqual(room.desiredProgram, before)
        button = self.item("programScene")
        button.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Return)
        if room.busy:
            wait_for_signal(room.saved)
        self.assertEqual(room.desiredProgram, media)
        self.assertFalse(button.property("live"))
        confirm()
        self.assertTrue(button.property("live"))
        self.back(Qt.FocusReason.MouseFocusReason)
        self.wait_for_stack(self.stack())
        self.item("roomPage")
        self.assertEqual(room.programId, media)
        self.assertTrue(self.scenes.roomLive)
        self.open_section("scenes")
        for name in ("projectScene", "programScene"):
            self.assertFalse(self.item(name).isEnabled())
        self.scenes.clear_room()
        for name in ("projectScene", "programScene"):
            self.assertTrue(self.item(name).isEnabled())
