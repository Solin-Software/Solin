import json
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QEvent, QObject, QSize, Qt, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickItem, QQuickWindow
from PySide6.QtTest import QTest

from solin.features.playback.presenter import Playback
from solin.features.scenes.operator_state import OperatorState
from solin.features.scenes.presenter import Scenes
from tests.support.playback import Transport, simulate_playback, start_playback
from tests.support.qml import qml, require_type
from tests.support.signals import wait_for_signal
from tests.support.window_case import WindowTestCase


class SceneOperatorTests(WindowTestCase):
    def setUp(self):
        simulate_playback(self)
        self.enterContext(patch("solin.features.scenes.devices.subscribe"))
        self.create_window()
        self.editor = require_type(self.workspace.property("session").property("scenes"), Scenes)
        self.operator = require_type(self.editor.property("operator"), OperatorState)
        self.transport = require_type(self.profiles.findChild(Transport), Transport)
        if not self.operator.ready:
            wait_for_signal(self.operator.loaded)
        self.show_wide_workspace()
        self.control("quick_scenes").click()
        if self.editor.busy:
            wait_for_signal(self.editor.saved)
        self.assertTrue(self.editor.ready)
        self.first, self.second = (row["id"] for row in self.editor.property("document")["scenes"])
        self.polish()

    def polish(self):
        self.engine.incubationController().incubateFor(1000)
        for item in self.visual_items(self.window.contentItem()):
            item.ensurePolished()

    def control(self, name: str):
        return qml(
            next(
                item
                for item in self.visual_items(self.window.contentItem())
                if item.isVisible() and (item.objectName() == name or item.property("glyph") == name)
            )
        )

    def pin(self, side: str):
        self.control("dock-" + side).click()
        if self.window.property("popupBlocking"):
            wait_for_signal(qml(self.window).popupBlockingChanged)
        self.polish()

    def test_direct_thumbnail_and_corner_commands_do_not_cross_activate(self):
        self.pin("right")
        self.assertEqual(self.operator.cardMode, "direct")
        before = self.editor.desiredProjection, self.editor.desiredProgram

        def press(name: str) -> None:
            button = self.control(name + self.first)
            point = button.mapToScene(button.boundingRect().center()).toPoint()
            QTest.mouseMove(self.window, point)
            QTest.mouseClick(self.window, Qt.MouseButton.LeftButton, pos=point)

        press("window_")
        self.assertIn(self.first, self.windows())
        self.windows()[self.first].close()
        press("operate_")
        self.assertTrue(self.control("sceneOperator").property("canGoBack"))
        self.assertEqual((self.editor.desiredProjection, self.editor.desiredProgram), before)
        self.control("toolBack").click()
        self.polish()
        press("program_")
        if self.editor.busy:
            wait_for_signal(self.editor.saved)
        self.assertEqual(self.editor.desiredProgram, self.first)
        self.assertFalse(self.editor.programEnabled)
        self.assertFalse(self.control("sceneOperator").property("canGoBack"))

    def test_single_output_footer_keeps_navigation_separate_from_taking(self):
        self.pin("bottom")
        self.operator.setCardMode("controls")
        self.polish()
        target = self.control("program_" + self.first)
        opener = self.control("operate_" + self.first)
        self.assertLessEqual(opener.y() + opener.height(), target.y())
        opener.click()
        self.assertEqual(self.control("detailProgram").property("sceneId"), self.first)
        self.assertFalse(
            any(
                item.isVisible() and item.objectName() == "detailProjection"
                for item in self.visual_items(self.workspace)
            )
        )
        self.assertEqual(self.editor.desiredProgram, self.second)
        self.key(Qt.Key.Key_Escape)
        self.assert_keyboard_focus("operate_" + self.first)
        self.key(Qt.Key.Key_Tab)
        self.assert_keyboard_focus("program_" + self.first)
        self.key(Qt.Key.Key_Return)
        wait_for_signal(self.editor.saved)
        self.assert_keyboard_focus("program_" + self.first)
        self.assertEqual(self.editor.desiredProgram, self.first)

    def test_detail_is_private_and_back_restores_focus_inside_the_flyout(self):
        opener = self.control("operate_" + self.second)
        opener.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Space)
        self.assertEqual(self.control("detailProgram").property("sceneId"), self.second)
        self.assertEqual(self.editor.property("sceneId"), self.first)
        self.assertFalse(self.editor.programEnabled)
        self.assertFalse(
            any(
                item.property("streaming") and item.objectName().startswith("preview_")
                for item in self.visual_items(self.window.contentItem())
            )
        )
        self.key(Qt.Key.Key_Escape)
        self.assertTrue(self.window.property("popupBlocking"))
        self.assertIs(self.window.activeFocusItem(), opener)
        self.key(Qt.Key.Key_Escape)
        if self.window.property("popupBlocking"):
            wait_for_signal(qml(self.window).popupBlockingChanged)
        self.assertIs(self.window.activeFocusItem(), self.control("quick_scenes"))

    def test_pin_move_and_unpin_with_compact_fallback_and_docked_back(self):
        self.pin("right")
        self.assertEqual(self.operator.dock, 1)
        self.resize_window(self.window, QSize(680, 530))
        self.assertFalse(self.expanded(self.control("quick_scenes")))
        self.control("quick_scenes").click()
        self.pin("bottom")
        self.assertEqual(self.operator.dock, 2)
        self.assertTrue(self.control("sceneOperator").property("horizontal"))
        self.control("operate_" + self.first).click()
        self.back(Qt.FocusReason.ShortcutFocusReason)
        self.assertIs(self.window.activeFocusItem(), self.control("operate_" + self.first))
        self.control("unpinTool").click()
        self.assertEqual(self.operator.dock, 0)

    def assert_keyboard_focus(self, name: str):
        button = self.control(name)
        self.assertIs(self.window.activeFocusItem(), button)
        self.assertTrue(button.property("visualFocus"), name)

    def test_keyboard_pin_move_and_unpin_follow_the_tool(self):
        self.control("dock-right").forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Return)
        if self.window.property("popupBlocking"):
            wait_for_signal(qml(self.window).popupBlockingChanged)
        self.polish()
        self.assert_keyboard_focus("program_" + self.first)
        self.key(Qt.Key.Key_Escape)
        self.assert_keyboard_focus("quick_scenes")
        self.key(Qt.Key.Key_Tab)
        self.assert_keyboard_focus("dock-bottom")
        self.key(Qt.Key.Key_Return)
        self.polish()
        self.assertTrue(self.control("sceneOperator").property("horizontal"))
        self.assert_keyboard_focus("program_" + self.first)
        self.key(Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier)
        self.assert_keyboard_focus("unpinTool")
        self.key(Qt.Key.Key_Space)
        self.assertEqual(self.operator.dock, 0)
        self.assert_keyboard_focus("quick_scenes")

    def test_docked_card_actions_preserve_keyboard_focus_and_route_only_on_activation(self):
        self.pin("right")
        self.key(Qt.Key.Key_Return)
        self.assert_keyboard_focus("program_" + self.first)
        self.key(Qt.Key.Key_Right)
        self.assert_keyboard_focus("program_" + self.second)
        self.key(Qt.Key.Key_Tab)
        self.key(Qt.Key.Key_Left)
        self.assert_keyboard_focus("operate_" + self.first)
        self.key(Qt.Key.Key_Return)
        self.assert_keyboard_focus("toolBack")
        self.key(Qt.Key.Key_Escape)
        self.assert_keyboard_focus("operate_" + self.first)
        self.key(Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier)
        self.assert_keyboard_focus("program_" + self.first)
        self.assertEqual(self.editor.desiredProgram, self.second)
        self.key(Qt.Key.Key_Space)
        if self.editor.busy:
            wait_for_signal(self.editor.saved)
        self.assertEqual(self.editor.desiredProgram, self.first)
        self.assert_keyboard_focus("program_" + self.first)
        self.key(Qt.Key.Key_Escape)
        self.assert_keyboard_focus("quick_scenes")

    def test_bottom_grid_keeps_the_action_across_virtualized_cards_and_tabs_out(self):
        self.pin("bottom")
        self.operator.setCardMode("both")
        for n in range(10):
            self.editor.execute("createScene", {"name": f"Keyboard {n}"})
            wait_for_signal(self.editor.saved)
        self.polish()
        last = self.editor.property("document")["scenes"][-1]["id"]
        self.key(Qt.Key.Key_Space)
        self.assert_keyboard_focus("operate_" + self.first)
        self.key(Qt.Key.Key_Tab)
        self.assert_keyboard_focus("projection_" + self.first)
        self.key(Qt.Key.Key_End)
        self.polish()
        self.assert_keyboard_focus("projection_" + last)
        self.assertTrue(self.control("preview_" + last).property("streaming"))
        self.control("sceneCards").positionViewAtBeginning()
        self.polish()
        self.key(Qt.Key.Key_Tab)
        self.polish()
        self.assert_keyboard_focus("program_" + last)
        self.assertTrue(self.control("preview_" + last).property("streaming"))
        self.key(Qt.Key.Key_Home)
        self.assert_keyboard_focus("program_" + self.first)
        self.key(Qt.Key.Key_Right)
        self.key(Qt.Key.Key_Tab)
        self.assert_keyboard_focus("window_" + self.second)
        self.key(Qt.Key.Key_Tab)
        self.assertFalse(self.control("sceneCards").hasActiveFocus())
        self.key(Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier)
        self.assert_keyboard_focus("window_" + self.second)
        self.assertEqual(self.editor.desiredProjection, self.first)
        self.assertEqual(self.editor.desiredProgram, self.second)

    def test_reopening_profile_restores_dock_but_retires_windows_and_detail(self):
        self.pin("bottom")
        self.control("window_" + self.first).click()
        self.control("operate_" + self.first).click()
        key = self.profiles.property("activeId")
        self.profiles.leave()
        self.wait_for_profiles()
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertFalse(self.windows())
        self.profiles.activate(key)
        self.wait_for_profiles()
        editor = require_type(self.workspace.property("session").property("scenes"), Scenes)
        operator = require_type(editor.property("operator"), OperatorState)
        if not operator.ready:
            wait_for_signal(operator.loaded)
        if editor.busy:
            wait_for_signal(editor.saved)
        self.polish()
        self.assertTrue(self.control("sceneOperator").property("horizontal"))
        self.assertTrue(self.control("sceneCards").isVisible())
        self.assertFalse(self.windows())

    def test_keyboard_return_changes_only_program_base_during_visual_playback(self):
        self.pin("right")
        self.control("enableProgram").click()
        wait_for_signal(self.editor.saved)
        self.transport.sceneEvent.emit(dict(type="program_status", state="ready", error=""))
        self.editor.execute("createScene", {"name": "Return"})
        wait_for_signal(self.editor.saved)
        self.polish()
        target = self.editor.property("sceneId")
        player = require_type(self.workspace.property("session").property("playback"), Playback)
        start_playback(player)
        self.transport.report("playing", video=True)
        self.assertTrue(self.editor.canReturn("program"))
        self.control("program_" + target).forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_F10, Qt.KeyboardModifier.ShiftModifier)
        wait_for_signal(self.editor.saved)
        self.assertEqual(self.editor.property("document")["programId"], target)
        self.assertEqual(self.editor.property("desiredProgram"), self.first)
        self.assertEqual(self.editor.property("document")["baseId"], self.first)

    def test_inactive_routes_do_not_open_details_or_enable_delivery(self):
        self.pin("right")
        self.operator.setCardMode("both")
        self.polish()
        for bus, target in (("projection", self.second), ("program", self.first)):
            button = self.control(f"{bus}_{target}")
            point = button.mapToScene(button.boundingRect().center()).toPoint()
            QTest.mouseClick(self.window, Qt.MouseButton.LeftButton, pos=point)
            self.assertFalse(self.control("sceneOperator").property("canGoBack"))
            if self.editor.busy:
                wait_for_signal(self.editor.saved)
            self.assertTrue(button.property("prepared"))
            self.assertFalse(button.property("live"))
            self.assertFalse(self.editor.programEnabled)
            self.assertFalse(self.editor.property("projecting"))

    def test_locators_follow_the_collection_threshold_and_only_move_the_view(self):
        self.pin("bottom")
        for n in range(17):
            self.editor.execute("createScene", {"name": f"Operator {n}"})
            wait_for_signal(self.editor.saved)
        self.polish()
        self.assertFalse(
            any(
                item.isVisible() and item.objectName().startswith("locate_")
                for item in self.visual_items(self.workspace)
            )
        )
        self.editor.execute("createScene", {"name": "Last"})
        wait_for_signal(self.editor.saved)
        self.polish()
        cards = self.control("sceneCards")
        self.assertFalse(self.window.findChild(QObject, "locate_projection"))
        self.operator.setCardMode("both")
        self.polish()
        before = self.editor.property("sceneId")
        for bus, target in (("projection", self.first), ("program", self.second)):
            cards.positionViewAtEnd()
            self.polish()
            self.control(f"locate_{bus}").click()
            self.polish()
            self.assertTrue(self.control("preview_" + target).property("streaming"))
            self.assertFalse(self.control("sceneOperator").property("canGoBack"))
            self.assertEqual(self.editor.property("sceneId"), before)

    def test_source_failure_can_be_retried_from_the_affected_card_without_changing_routes(self):
        self.pin("bottom")
        self.editor.bindSurface("test", 640, 360)
        before = self.editor.desiredProjection, self.editor.desiredProgram
        for command in self.transport.commands:
            if command["action"] == "scenes":
                self.transport.sceneEvent.emit(
                    dict(
                        type="scene_result",
                        serial=command["serial"],
                        error="",
                        errors={"device": "camera_unavailable"},
                        failedSceneIds=[self.second],
                    )
                )
        self.polish()
        self.assertEqual(self.editor.failedSceneIds, [self.second])
        self.assertFalse(
            any(
                item.isVisible() and item.objectName() == "retrySource_" + self.first
                for item in self.visual_items(self.workspace)
            )
        )
        self.control("retrySource_" + self.second).click()
        request = self.transport.commands[-1]
        self.assertEqual(request["action"], "cameras_changed")
        self.transport.sceneEvent.emit(
            dict(type="scene_result", serial=request["serial"], error="", errors={}, failedSceneIds=[])
        )
        self.assertFalse(self.editor.failedSceneIds)
        self.assertFalse(self.editor.error)
        self.assertFalse(self.control("sceneOperator").property("canGoBack"))
        self.assertEqual((self.editor.desiredProjection, self.editor.desiredProgram), before)
        self.editor.bindSurface("", 0, 0)

    def test_full_size_feeds_have_priority_and_thumbnails_resume_after_release(self):
        self.pin("right")
        with patch("solin.features.scenes.presenter.MAX_FEEDS", 2):
            target = self.editor.bindFeed(self.second, "detached", 960, 540, False)
            self.assertTrue(target)
            first = self.control("preview_" + self.first)
            second = self.control("preview_" + self.second)
            self.assertTrue(first.property("streaming"))
            self.assertFalse(second.property("streaming"))
            self.editor.detachFeed(target)
            self.assertTrue(second.property("streaming"))

    def enable_program(self):
        switch = self.control("enableProgram")
        self.assertTrue(switch.isEnabled())
        switch.click()
        wait_for_signal(self.editor.saved)
        self.assertTrue(self.editor.programEnabled)
        route = self.control("program_" + self.second)
        self.assertFalse(route.property("live"))
        # Delivery health and the applied composition can arrive in either order.
        self.transport.sceneEvent.emit(dict(type="program_status", state="ready", error=""))
        self.assertFalse(route.property("live"))
        pending = [command for command in self.transport.commands if command["action"] == "scenes"]
        while pending:
            command = pending.pop()
            before = len(self.transport.commands)
            self.transport.sceneEvent.emit(
                dict(type="scene_result", serial=command["serial"], programId=command["programId"], error="")
            )
            pending.extend(item for item in self.transport.commands[before:] if item["action"] == "scenes")
        self.assertTrue(route.property("live"))
        return switch, route

    def test_recording_finishes_before_profile_is_released(self):
        self.enable_program()
        page = self.open_section_after_docking()
        switch = self.control("enableProgram")
        self.control("sceneSettings").click()
        self.control("recordingSettings").click()
        dialog = qml(require_type(page.findChild(QObject, "recordingDialog"), QObject))
        if not dialog.property("opened"):
            wait_for_signal(dialog.opened)
        self.control("recordingResolution").setProperty("currentIndex", 0)
        self.control("recordingMicrophone").activated.emit(1)
        self.control("recordingSystem").activated.emit(1)
        dialog.setProperty("directory", QUrl.fromLocalFile(str(self.database.parent)))
        dialog.accept()
        recorder = self.editor.recorder
        if recorder.tasks.running:
            wait_for_signal(recorder.tasks.idle)
        self.control("recordProgram").click()
        wait_for_signal(recorder.tasks.idle)
        command = self.transport.commands[-1]
        self.assertEqual(command["operation"], "start")
        self.assertEqual(command["resolution"], 360)
        self.assertEqual(command["microphone"]["mode"], "none")
        self.assertEqual(command["system_audio"]["mode"], "none")
        token = command["token"]
        self.transport.sceneEvent.emit(dict(type="recording", operation="start", token=token, error=""))
        self.assertFalse(switch.isEnabled())
        report = dict(type="recording", operation="audio", token=token, error="")
        self.transport.sceneEvent.emit(report | {"warnings": {"microphone": "device_unavailable"}})
        self.assertEqual(recorder.property("error"), "microphone")
        self.transport.sceneEvent.emit(report | {"warnings": {"microphone": ""}})
        self.assertFalse(recorder.property("error"))
        Path(command["path"]).write_bytes(b"test output")
        self.profiles.leave()
        self.assertEqual(self.transport.commands[-1]["operation"], "stop")
        self.transport.sceneEvent.emit(dict(type="recording", operation="stop", token="obsolete", error=""))
        self.assertTrue(recorder.draining)
        self.transport.sceneEvent.emit(dict(type="recording", operation="stop", token=token, error=""))
        self.wait_for_profiles()
        self.assertEqual([p.read_bytes() for p in self.database.parent.glob("*.mp4")], [b"test output"])

    def test_live_feedback_requires_delivery_and_failure_can_be_stopped(self):
        switch, route = self.enable_program()
        self.control("program_" + self.first).click()
        wait_for_signal(self.editor.saved)
        self.assertEqual(self.editor.property("desiredProgram"), self.first)
        self.assertTrue(route.property("live"))
        self.assertTrue(self.control("program_" + self.first).property("pending"))
        self.transport.sceneEvent.emit(
            dict(type="program_status", state="failed", error="virtual_camera_unavailable")
        )
        self.assertFalse(route.property("live"))
        self.assertTrue(switch.isEnabled())
        switch.click()
        wait_for_signal(self.editor.saved)
        self.assertFalse(self.editor.programEnabled)

    def test_reordered_detail_returns_to_same_scene_and_deletion_removes_detail(self):
        self.pin("right")
        self.control("operate_" + self.first).click()
        self.editor.execute("moveScene", {"id": self.first, "index": 1})
        wait_for_signal(self.editor.saved)
        self.control("toolBack").click()
        self.assertIs(self.window.activeFocusItem(), self.control("operate_" + self.first))
        self.control("operate_" + self.first).click()
        self.editor.execute("deleteScene", {"id": self.first, "replacementId": self.second})
        wait_for_signal(self.editor.saved)
        self.polish()
        self.assertTrue(self.control("operate_" + self.second).isVisible())
        self.assertFalse(self.control("sceneOperator").property("canGoBack"))

    def test_covered_dock_suspends_preview_until_temporary_panel_closes(self):
        self.pin("right")
        preview = self.control("preview_" + self.first)
        self.assertTrue(preview.property("streaming"))
        self.control("quick_monitors").click()
        self.assertFalse(preview.property("streaming"))
        self.key(Qt.Key.Key_Escape)
        if self.window.property("popupBlocking"):
            wait_for_signal(qml(self.window).popupBlockingChanged)
        self.assertTrue(preview.property("streaming"))

    def test_preview_demand_tracks_both_viewports_and_detail(self):
        self.pin("right")
        for number in range(16):
            self.editor.execute("createScene", {"name": f"Extra {number}"})
            wait_for_signal(self.editor.saved)
        for side in ("right", "bottom"):
            if side == "bottom":
                self.pin(side)
            self.polish()
            cards = self.control("sceneCards")
            first = self.control("preview_" + self.first)
            self.assertGreater(first.width(), 0)
            if side == "bottom":
                # A cell rounding remainder must not start another video feed at the edge.
                streaming = [
                    item
                    for item in self.visual_items(cards)
                    if item.objectName().startswith("preview_") and item.property("streaming")
                ]
                self.assertEqual(len(streaming), min(cards.property("columns"), cards.property("count")))
            cards.positionViewAtEnd()
            self.polish()
            visible = [
                item.objectName()
                for item in self.visual_items(cards)
                if item.property("streaming") and item.objectName().startswith("preview_")
            ]
            self.assertNotIn("preview_" + self.first, visible)
            self.assertIn("preview_" + self.editor.property("sceneId"), visible)
            self.control("operate_" + self.editor.property("sceneId")).click()
            self.polish()
            self.assertFalse(cards.isVisible())
            preview = self.control("detailPreview")
            self.assertTrue(preview.property("streaming"))
            self.assertGreater(preview.width(), 100)
            self.assertGreater(preview.height(), 50)
            self.control("toolBack").click()
            self.assertTrue(cards.isVisible())

    def windows(self):
        return {
            window.property("sceneId"): window
            for window in QGuiApplication.topLevelWindows()
            if window.isVisible() and window.objectName().startswith("sceneWindow_")
        }

    def test_windows_are_independent_reuse_geometry_and_close_on_removal(self):
        self.pin("right")
        for key in (self.first, self.second):
            self.control("window_" + key).click()
        one, two = self.windows()[self.first], self.windows()[self.second]
        self.control("window_" + self.first).click()
        self.assertIs(self.windows()[self.first], one)
        self.resize_window(require_type(one, QQuickWindow), QSize(480, 500))
        one.close()
        self.assertEqual(json.loads(self.operator.windowGeometry(self.first))["width"], 480)
        self.control("window_" + self.first).click()
        self.assertEqual(self.windows()[self.first].size(), QSize(480, 500))
        self.assertIs(self.windows()[self.second], two)
        self.editor.execute("deleteScene", {"id": self.second, "replacementId": self.first})
        wait_for_signal(self.editor.saved)
        self.assertEqual(set(self.windows()), {self.first})
        self.close_window_without_confirmation()
        self.assertFalse(self.windows())

    def test_link_and_automation_checks_follow_committed_state_after_write_failure(self):
        page = self.open_section_after_docking()
        for name in ("setPart", "setAutomatic"):
            with self.subTest(name=name):
                action = qml(require_type(page.findChild(QObject, name), QObject))
                before = action.property("checked")
                with patch(
                    "solin.features.scenes.store.SceneStore.execute", side_effect=ValueError("storage")
                ):
                    action.click()
                    wait_for_signal(self.editor.saved)
                self.assertEqual(self.editor.error, "storage")
                self.assertEqual(action.property("checked"), before)
                self.editor.dismissError()

    def test_part_role_can_be_toggled_without_taking_or_enabling_an_output(self):
        page = self.open_section_after_docking()
        action = qml(require_type(page.findChild(QObject, "setPart"), QObject))
        before = self.editor.property("desiredProgram"), self.editor.property("desiredProjection")
        for expected in (True, False):
            action.click()
            wait_for_signal(self.editor.saved)
            self.assertEqual(bool(self.editor.property("scene").get("part")), expected)
            self.assertEqual(action.property("checked"), expected)
            self.assertFalse(self.editor.programEnabled)
            self.assertEqual(
                (self.editor.property("desiredProgram"), self.editor.property("desiredProjection")), before
            )

    def open_section_after_docking(self):
        self.pin("right")
        self.open_section("scenes")
        return self.control("scenesPage")

    def test_editor_requests_replacement_for_inactive_program_scene(self):
        page = self.open_section_after_docking()
        self.editor.selectScene(self.second)
        qml(require_type(page.findChild(QObject, "deleteScene"), QObject)).click()
        dialog = require_type(page.findChild(QObject, "sceneDeleteDialog"), QObject)
        replacement = require_type(dialog.findChild(QQuickItem, "sceneReplacement"), QQuickItem)
        self.assertTrue(replacement.isVisible())
        qml(dialog).accept()
        wait_for_signal(self.editor.saved)
        self.assertEqual(self.editor.property("document")["programId"], self.first)
