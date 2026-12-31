from unittest.mock import patch

from PySide6.QtCore import QObject, QSize, Qt
from PySide6.QtGui import QAccessible
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QSignalSpy, QTest

from solin.core.cameras.ptz.engine import PtzExecutor
from solin.core.cameras.ptz.model import PtzProtocol
from solin.core.scenes.windows import mac_target
from solin.features.scenes.camera import CameraSettings
from solin.features.scenes.presenter import SceneEditor, Scenes
from solin.features.scenes.ptz import PtzControls
from solin.features.scenes.store import SceneStore
from tests.support.playback import Transport, simulate_playback
from tests.support.qml import qml, require_type
from tests.support.signals import wait_for_signal
from tests.support.window_case import WindowTestCase


class SceneMenuLoadingTests(WindowTestCase):
    def test_incremental_page_load_keeps_menu_choices_in_visual_order(self):
        simulate_playback(self)
        self.enterContext(patch("solin.features.scenes.devices.subscribe"))
        self.create_window()
        self.open_section("scenes", incremental=True)
        page = next(item for item in self.visual_items(self.workspace) if item.objectName() == "scenesPage")
        for name, expected in (
            ("sourceFitMenu", ["fit_contain", "fit_cover", "fit_stretch"]),
            ("singleOutputMenu", ["cardMode_both", "cardMode_direct", "cardMode_controls"]),
        ):
            with self.subTest(menu=name):
                menu = require_type(page.findChild(QObject, name), QObject)
                view = require_type(menu.property("contentItem"), QQuickItem)
                qml(view).forceLayout()
                rows = [item for item in self.visual_items(view) if item.objectName() in expected]
                self.assertEqual([row.objectName() for row in sorted(rows, key=QQuickItem.y)], expected)


class ScenePageCase(WindowTestCase):
    def open_scenes(self):
        simulate_playback(self)
        self.enterContext(patch("solin.features.scenes.devices.subscribe"))
        self.create_window()
        self.open_section("scenes")
        self.editor = require_type(self.workspace.property("session").property("scenes"), Scenes)
        self.transport = require_type(self.profiles.findChild(Transport), Transport)
        if self.editor.busy:
            wait_for_signal(self.editor.saved)
        self.assertTrue(self.editor.ready, self.editor.property("error"))
        self.page = next(
            item for item in self.visual_items(self.workspace) if item.objectName() == "scenesPage"
        )

    def control(self, name: str):
        return qml(require_type(self.page.findChild(QObject, name), QObject))

    def resize_editor(self, width: int):
        self.resize_window(self.window, QSize(width, 680))
        for item in self.visual_items(self.workspace):
            item.ensurePolished()


class WindowCaptureTests(ScenePageCase):
    report = dict(target="Report:Editor:editor.exe", label="[editor.exe]: Report")
    other = dict(target="Other:Editor:editor.exe", label="<b>Other</b>")
    mac_window = dict(target=mac_target("org.example.Editor", "Report"), label="Report")

    def open_editor(self, platform="windows"):
        self.enterContext(patch("solin.features.scenes.windows.platform_name", return_value=platform))
        self.load_quartz = self.enterContext(patch("solin.platform.screen_capture.import_module"))
        self.open_url = self.enterContext(patch("solin.platform.screen_capture.QDesktopServices.openUrl"))
        self.open_scenes()
        self.resize_editor(1366)
        self.commands = iter(self.transport.commands)
        self.dialog = self.control("windowCaptureDialog")
        self.picker = self.control("windowPicker")
        self.refresh = self.control("refreshWindows")

    def configure(self, *, edit=False):
        if edit:
            self.control("sceneCanvas").optionsRequested.emit(12, 12)
            self.control("configureWindow").click()
        else:
            self.control("addSource").click()
            self.control("addWindow").click()
        if not self.dialog.property("opened"):
            wait_for_signal(self.dialog.opened)
        self.assertFalse(self.dialog.property("canSave"))
        self.assertFalse(self.refresh.isEnabled())

    def reply(self, *choices, error="", wgc=True):
        # Scene configuration and discovery share one serial command channel.
        for command in self.commands:
            if command["action"] == "scenes":
                self.transport.sceneEvent.emit(dict(type="scene_result", serial=command["serial"], error=""))
            elif command["action"] == "window_choices":
                result: dict = dict(type="scene_result", serial=command["serial"], error=error)
                if not error:
                    result.update(choices=list(choices), wgcAvailable=wgc)
                self.transport.sceneEvent.emit(result)
                return
        self.fail("No pending window discovery request")

    def save(self):
        self.assertTrue(self.dialog.property("canSave"))
        self.dialog.accept()
        wait_for_signal(self.editor.saved)
        if self.dialog.property("visible"):
            wait_for_signal(self.dialog.closed)
        self.assertFalse(self.editor.property("windows").property("choices"))
        return self.editor.property("layer")

    def test_capture_requires_explicit_selection_and_retargets_a_missing_window(self):
        self.open_editor()
        self.configure()
        self.reply(self.report, self.other)
        self.assertEqual(self.picker.property("currentIndex"), -1)
        self.assertFalse(self.dialog.property("canSave"))
        self.key(Qt.Key.Key_Down)
        self.assertEqual(self.picker.property("currentValue"), self.report["target"])
        self.refresh.click()
        self.assertFalse(self.dialog.property("canSave"))
        self.reply(self.other, self.report)
        self.assertEqual(self.picker.property("currentValue"), self.report["target"])
        original = self.save()
        self.assertEqual(original["kind"], "window")
        self.assertEqual(
            original["window"],
            self.report
            | dict(platform="windows", priority="title", method="auto", cursor=False, clientArea=True),
        )

        self.configure(edit=True)
        self.reply(self.other)
        self.assertEqual(self.picker.property("currentIndex"), -1)
        self.assertFalse(self.dialog.property("canSave"))
        self.key(Qt.Key.Key_Down)
        self.assertEqual(self.picker.property("displayText"), self.other["label"])
        self.control("windowPriority").setProperty("currentValue", "exe")
        self.assertTrue(self.control("windowMatchWarning").isVisible())
        method = self.control("windowMethod")
        method.activated.emit(qml(method).indexOfValue("wgc"))
        self.control("windowCursor").click()
        self.control("windowClientArea").click()
        changed = (
            original["window"]
            | self.other
            | dict(priority="exe", method="wgc", cursor=True, clientArea=False)
        )
        self.assertEqual(self.save(), original | dict(window=changed))
        self.configure(edit=True)
        self.reply(self.report, self.other)
        self.assertEqual(self.picker.property("currentValue"), self.other["target"])
        self.assertTrue(self.dialog.property("canSave"))
        self.assertTrue(self.control("windowMatchWarning").isVisible())
        self.dialog.reject()

    def test_capture_method_respects_runtime_capabilities_and_offline_state(self):
        self.open_editor()
        self.configure()
        self.reply(self.report, wgc=False)
        method = self.control("windowMethod")
        self.assertLess(method.indexOfValue("wgc"), 0)
        self.assertFalse(self.control("windowClientArea").isEnabled())
        self.key(Qt.Key.Key_Down)
        self.assertTrue(self.dialog.property("canSave"))
        self.transport.sceneEvent.emit(dict(type="scene_offline"))
        self.assertFalse(self.dialog.property("canSave"))
        self.assertFalse(self.editor.property("windows").property("choices"))
        self.dialog.reject()

    def test_refresh_failure_empty_result_and_cancel_leave_no_stale_target(self):
        window = dict(target="0\r\nReport\r\nEditor", label="Report")
        self.open_editor("x11")
        self.configure()
        for option in ("windowPriority", "windowMethod", "windowClientArea"):
            self.assertFalse(self.control(option).isVisible())
        self.assertTrue(self.control("windowCursor").isVisible())
        self.reply(window)
        self.key(Qt.Key.Key_Down)
        self.assertTrue(self.dialog.property("canSave"))
        self.refresh.click()
        self.reply(error="unavailable")
        self.assertFalse(self.dialog.property("canSave"))
        self.refresh.click()
        self.reply()
        self.assertFalse(self.picker.isEnabled())
        self.refresh.click()
        self.dialog.reject()
        if self.dialog.property("visible"):
            wait_for_signal(self.dialog.closed)
        self.reply(window)
        self.assertFalse(self.editor.property("windows").property("choices"))
        self.configure()
        name = self.control("windowSourceName")
        name.forceActiveFocus()
        self.reply(window)
        self.assertTrue(name.hasActiveFocus())
        self.assertFalse(self.dialog.property("canSave"))
        self.picker.forceActiveFocus()
        self.key(Qt.Key.Key_Down)
        self.control("windowCursor").click()
        settings = self.save()["window"]
        self.assertEqual(settings["target"], window["target"])
        self.assertTrue(settings["cursor"])

    def test_screen_access_requires_explicit_request_and_refreshes_on_grant(self):
        self.open_editor("macos")
        self.configure()
        self.reply(error="screen_permission")
        self.load_quartz.assert_not_called()
        self.open_url.assert_not_called()
        action = self.control("requestScreenAccess")
        self.assertTrue(action.hasActiveFocus())
        request = self.load_quartz.return_value.CGRequestScreenCaptureAccess
        request.return_value = True
        self.key(Qt.Key.Key_Return)
        self.load_quartz.assert_called_once_with("Quartz")
        request.assert_called_once_with()
        self.open_url.assert_not_called()
        self.assertFalse(self.refresh.isEnabled())
        self.reply(self.mac_window)
        self.assertFalse(action.isVisible())
        self.assertFalse(self.dialog.property("canSave"))
        for option in ("windowPriority", "windowMethod", "windowClientArea"):
            self.assertFalse(self.control(option).isVisible())
        self.key(Qt.Key.Key_Down)
        self.control("windowCursor").click()
        self.assertEqual(
            self.save()["window"],
            self.mac_window
            | dict(platform="macos", priority="title", method="auto", cursor=True, clientArea=True),
        )

    def test_denied_screen_access_opens_settings_and_allows_manual_retry(self):
        self.open_editor("macos")
        self.configure()
        self.reply(error="screen_permission")
        action = self.control("requestScreenAccess")
        self.assertTrue(action.isVisible())
        self.assertFalse(self.dialog.property("canSave"))
        self.assertTrue(self.refresh.isEnabled())
        face = QAccessible.queryAccessibleInterface(action)
        self.assertTrue(face.text(QAccessible.Text.Name))
        self.assertTrue(face.text(QAccessible.Text.Description))
        request = self.load_quartz.return_value.CGRequestScreenCaptureAccess
        request.return_value = False
        action.click()
        self.open_url.assert_called_once()
        self.assertEqual(
            self.open_url.call_args.args[0].toString(),
            "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
        )
        self.assertTrue(action.isVisible())
        self.assertTrue(self.refresh.isEnabled())
        self.refresh.forceActiveFocus()
        self.key(Qt.Key.Key_Return)
        self.reply(self.mac_window)
        request.assert_called_once_with()
        self.assertTrue(self.picker.hasActiveFocus())
        self.assertFalse(action.isVisible())
        self.dialog.reject()

    def test_screen_access_keeps_manual_guidance_when_native_services_fail(self):
        self.open_editor("macos")
        self.configure()
        self.reply(error="screen_permission")
        self.load_quartz.side_effect = ImportError
        self.open_url.return_value = False
        action = self.control("requestScreenAccess")
        action.click()
        self.open_url.assert_called_once()
        self.assertTrue(action.isVisible())
        self.assertTrue(self.refresh.isEnabled())
        self.assertFalse(self.dialog.property("canSave"))
        self.dialog.reject()

    def test_screen_permission_guidance_only_for_current_request(self):
        self.open_editor("macos")
        self.configure()
        action = self.control("requestScreenAccess")
        self.reply(error="screen_permission")
        self.refresh.click()
        self.reply(error="unavailable")
        self.assertFalse(action.isVisible())
        self.refresh.click()
        self.dialog.reject()
        if self.dialog.property("visible"):
            wait_for_signal(self.dialog.closed)
        self.reply(error="screen_permission")
        self.configure()
        self.assertFalse(action.isVisible())
        self.reply()
        self.assertFalse(action.isVisible())
        self.load_quartz.assert_not_called()
        self.open_url.assert_not_called()
        self.dialog.reject()

    def test_screen_permission_error_on_other_platforms_is_a_generic_failure(self):
        self.open_editor()
        self.configure()
        self.reply(error="screen_permission")
        self.assertFalse(self.control("requestScreenAccess").isVisible())
        self.assertTrue(self.refresh.isEnabled())
        self.assertFalse(self.dialog.property("canSave"))
        self.dialog.reject()

    def test_unsupported_platform_has_no_capture_action(self):
        self.open_editor("")
        self.control("addSource").click()
        self.assertFalse(self.control("addWindow").isVisible())
        self.assertFalse(self.control("addWindow").isEnabled())


class ScenePageTests(ScenePageCase):
    def setUp(self):
        self.open_scenes()

    def test_canvas_remains_reachable_and_scene_edits_survive_navigation(self):
        for width in (1366, 720, 1024):
            self.resize_window(self.window, QSize(width, 660))
            for item in self.visual_items(self.page):
                item.ensurePolished()
            project = require_type(self.page.findChild(QQuickItem, "projectScene"), QQuickItem)
            self.assertTrue(project.isVisible())
            self.assertGreater(project.width(), 0)
        self.editor.execute("createScene", {"name": "Wide"})
        wait_for_signal(self.editor.saved)
        selected = self.editor.property("sceneId")
        self.editor.execute("addLayer", {"kind": "content", "sourceId": "content", "name": "Test"})
        wait_for_signal(self.editor.saved)
        self.open_section("settings")
        self.open_section("scenes")
        self.assertEqual(selected, self.editor.property("sceneId"))
        self.assertEqual(self.editor.property("layer")["sourceId"], "content")
        self.editor.execute("undo", {})
        wait_for_signal(self.editor.saved)
        self.assertFalse(self.editor.property("scene")["layers"])

    def test_sources_stay_docked_longer_than_scenes_in_both_directions(self):
        scenes, sources = self.control("sceneList"), self.control("sourceList")
        self.editor.selectLayer(self.editor.property("scene")["layers"][0]["id"])
        selected = self.editor.property("layerId")
        for width, left, right in (
            (1366, True, True),
            (1024, False, True),
            (760, False, False),
            (1024, False, True),
            (1280, True, True),
        ):
            with self.subTest(width=width):
                self.resize_editor(width)
                self.assertEqual(scenes.isVisible(), left)
                self.assertEqual(sources.isVisible(), right)
                self.assertEqual(self.editor.property("layerId"), selected)

    def test_intermediate_scenes_flyout_closes_on_docking_and_keeps_manual_collapse(self):
        self.resize_editor(1366)
        self.control("toggleScenes").click()
        self.resize_editor(1024)
        self.control("toggleScenes").click()
        flyout = self.control("scenesFlyout")
        self.assertTrue(flyout.property("visible"))
        self.assertTrue(self.control("sourceList").isVisible())
        self.resize_editor(1366)
        if flyout.property("visible"):
            wait_for_signal(flyout.closed)
        self.assertFalse(self.control("sceneList").isVisible())
        self.control("toggleScenes").click()
        self.assertTrue(self.control("sceneList").isVisible())

    def open_compact_panel(self, name: str):
        panel = self.control(f"{name.lower()}Flyout")
        self.control(f"toggle{name}").click()
        if not panel.property("opened"):
            wait_for_signal(panel.opened)
        for item in self.visual_items(panel.property("contentItem")):
            item.ensurePolished()
        return panel

    def test_compact_panels_fill_their_flyout_and_return_to_the_split(self):
        self.resize_editor(760)
        for name in ("Scenes", "Sources"):
            panel = self.open_compact_panel(name)
            listing = self.control("sceneList" if name == "Scenes" else "sourceList")
            self.assertTrue(listing.isVisible())
            self.assertGreater(listing.width(), 0)
            self.assertGreater(listing.height(), 0)
            self.assertEqual(panel.property("availableWidth"), panel.property("width"))
            self.assertEqual(panel.property("availableHeight"), panel.property("height"))
            panel.close()
            if panel.property("visible"):
                wait_for_signal(panel.closed)
        self.resize_editor(1280)
        for name in ("sceneList", "sourceList"):
            self.assertTrue(require_type(self.page.findChild(QQuickItem, name), QQuickItem).isVisible())

    def test_scene_flyout_owns_right_click_over_a_canvas_source(self):
        self.resize_editor(760)
        # Place a populated scene far enough down the list to overlap its source.
        self.editor.execute("duplicateScene", {"id": self.editor.property("sceneId")})
        wait_for_signal(self.editor.saved)
        panel = self.open_compact_panel("Scenes")
        row = require_type(self.control("sceneList").property("currentItem"), QQuickItem)
        point = row.mapToScene(row.boundingRect().center()).toPoint()
        canvas_options = QSignalSpy(self.control("sceneCanvas").optionsRequested)
        scene_menu = self.control("sceneMenu")
        QTest.mouseClick(self.window, Qt.MouseButton.RightButton, pos=point)
        self.assertEqual(canvas_options.count(), 0)
        self.assertTrue(scene_menu.property("visible"))
        self.assertFalse(self.editor.property("layerId"))

        for popup in (scene_menu, panel):
            self.key(Qt.Key.Key_Escape)
            if popup.property("visible"):
                wait_for_signal(popup.closed)
        QTest.mouseClick(self.window, Qt.MouseButton.RightButton, pos=point)
        self.assertEqual(canvas_options.count(), 1)
        self.assertTrue(self.control("sourceMenu").property("visible"))

    def test_source_menu_reorders_from_canvas_with_the_list_collapsed(self):
        self.resize_editor(760)
        self.assertFalse(self.control("sourceList").isVisible())
        self.editor.execute("addLayer", {"kind": "content", "sourceId": "content", "name": "Second"})
        wait_for_signal(self.editor.saved)
        layers = self.editor.property("scene")["layers"]
        self.editor.selectLayer(layers[-1]["id"])
        self.control("sceneCanvas").optionsRequested.emit(12, 12)
        menu = self.control("sourceMenu")
        if not menu.property("opened"):
            wait_for_signal(menu.opened)
        order = self.control("sourceOrderMenu")
        qml(order.property("parent")).click()
        if not order.property("opened"):
            wait_for_signal(order.opened)
        self.assertFalse(require_type(order.findChild(QQuickItem, "moveUp"), QQuickItem).isEnabled())
        qml(require_type(order.findChild(QQuickItem, "moveDown"), QQuickItem)).click()
        wait_for_signal(self.editor.saved)
        self.assertEqual(self.editor.property("scene")["layers"], layers[::-1])
        self.assertFalse(menu.property("visible"))

    def test_source_fit_submenu_preserves_parent_and_quick_edits_are_undoable(self):
        self.editor.selectLayer(self.editor.property("scene")["layers"][0]["id"])
        canvas = self.control("sceneCanvas")
        menu = self.control("sourceMenu")
        fit = self.control("sourceFitMenu")
        mirror = self.control("mirrorSource")
        original = self.editor.property("layer")
        canvas.optionsRequested.emit(12, 12)
        if not menu.property("opened"):
            wait_for_signal(menu.opened)
        qml(fit.property("parent")).click()
        if not fit.property("opened"):
            wait_for_signal(fit.opened)
        self.assertTrue(menu.property("visible"))
        choices = {
            item.objectName(): qml(item)
            for item in self.visual_items(self.window.contentItem())
            if item.objectName().startswith("fit_")
        }
        self.assertTrue(choices["fit_" + original["fit"]].property("checked"))
        choices["fit_cover"].click()
        wait_for_signal(self.editor.saved)
        self.assertEqual(self.editor.property("layer"), original | {"fit": "cover"})
        self.assertFalse(menu.property("visible"))
        canvas.optionsRequested.emit(12, 12)
        mirror.click()
        wait_for_signal(self.editor.saved)
        self.assertTrue(self.editor.property("layer")["mirror"])
        self.editor.execute("undo", {})
        wait_for_signal(self.editor.saved)
        self.assertEqual(self.editor.property("layer"), original | {"fit": "cover"})
        self.assertFalse(mirror.property("checked"))

    def test_canvas_properties_are_cancelable_and_apply_as_one_edit(self):
        self.editor.selectLayer(self.editor.property("scene")["layers"][0]["id"])
        self.control("sceneCanvas").optionsRequested.emit(12, 12)
        menu = self.control("sourceMenu")
        self.assertTrue(menu.property("visible"))
        original = self.editor.property("layer").copy()
        properties = self.control("sourcePropertiesDialog")
        self.control("showProperties").click()
        if not properties.property("opened"):
            wait_for_signal(properties.opened)
        mirror = qml(properties.findChild(QObject, "sourceMirror"))
        fit = qml(properties.findChild(QObject, "sourceFit"))
        mirror.click()
        properties.reject()
        if properties.property("visible"):
            wait_for_signal(properties.closed)
        self.assertEqual(self.editor.property("layer"), original)
        self.control("editSourceProperties").click()
        if not properties.property("opened"):
            wait_for_signal(properties.opened)
        self.assertEqual(mirror.property("checked"), original["mirror"])
        mirror.click()
        fit.setProperty("currentValue", "stretch")
        properties.accept()
        self.assertTrue(self.editor.busy)
        wait_for_signal(self.editor.saved)
        self.assertEqual(
            self.editor.property("layer"), original | {"mirror": not original["mirror"], "fit": "stretch"}
        )
        self.editor.execute("undo", {})
        wait_for_signal(self.editor.saved)
        self.assertEqual(self.editor.property("layer"), original)

    def add_network_camera(self):
        editor = self.editor
        settings = require_type(editor.property("cameras"), CameraSettings)
        scene = editor.property("scene")
        settings.begin(editor.property("document"), scene["id"], "", True)
        settings.save(
            dict(
                id="",
                kind="rtsp",
                name="Front",
                uri="rtsp://camera.invalid/live",
                transport="tcp",
                latency=200,
            ),
            "",
            "",
        )
        wait_for_signal(editor.saved)
        return editor.property("layer")["sourceId"]

    def test_image_adjustments_are_private_until_save_and_reset_is_reversible(self):
        editor = self.editor
        self.assertFalse(self.control("adjustCameraImage").property("visible"))
        camera = self.add_network_camera()
        dialog = self.control("cameraImageDialog")

        def edit():
            self.control("adjustCameraImage").triggered.emit()
            if not dialog.property("opened"):
                wait_for_signal(dialog.opened)
            self.assertLessEqual(dialog.property("height"), self.window.height())
            self.assertTrue(dialog.property("canSave"))

        edit()
        slider = self.control("image_saturation")
        slider.forceActiveFocus()
        self.key(Qt.Key.Key_Left)
        self.assertLess(slider.property("value"), 0)
        self.control("reset_saturation").click()
        self.assertEqual(slider.property("value"), 0)
        slider.forceActiveFocus()
        self.key(Qt.Key.Key_Right)
        amount = slider.property("value")
        self.assertGreater(amount, 0)
        self.control("enableImageAdjustments").click()
        self.assertFalse(slider.isEnabled())
        self.assertEqual(editor.imageSource(camera)["image"]["saturation"], 0)
        self.control("saveCameraImage").click()
        wait_for_signal(editor.saved)
        if dialog.property("visible"):
            wait_for_signal(dialog.closed)
        self.assertEqual(editor.imageSource(camera)["image"]["saturation"], amount)
        self.assertFalse(editor.imageSource(camera)["image"]["enabled"])
        self.resize_editor(720)
        edit()
        self.assertEqual(slider.property("value"), amount)
        self.control("resetCameraImage").click()
        self.assertTrue(slider.isEnabled())
        self.assertEqual(slider.property("value"), 0)
        self.key(Qt.Key.Key_Escape)
        if dialog.property("visible"):
            wait_for_signal(dialog.closed)
        self.assertEqual(editor.imageSource(camera)["image"]["saturation"], amount)

    def start_image_draft(self):
        camera = self.add_network_camera()
        dialog = self.control("cameraImageDialog")
        dialog.edit()
        if not dialog.property("opened"):
            wait_for_signal(dialog.opened)
        slider = self.control("image_brightness")
        slider.forceActiveFocus()
        self.key(Qt.Key.Key_Right)
        self.assertGreater(slider.property("value"), 0)
        return camera, dialog, slider

    def test_image_draft_survives_external_take_and_selection_changes(self):
        editor = self.editor
        camera, dialog, slider = self.start_image_draft()
        amount = slider.property("value")
        doc = editor.property("document")
        other = next(row["id"] for row in doc["scenes"] if row["id"] != doc["baseId"])
        self.assertTrue(editor.take("projection", other))
        wait_for_signal(editor.saved)
        self.assertGreater(editor.property("document")["revision"], doc["revision"])
        editor.selectScene(other)
        self.assertTrue(dialog.property("opened"))
        self.assertEqual(slider.property("value"), amount)
        self.assertEqual(editor.imageSource(camera)["image"]["brightness"], 0)
        self.control("saveCameraImage").click()
        wait_for_signal(editor.saved)
        self.assertEqual(editor.imageSource(camera)["image"]["brightness"], amount)
        self.assertEqual(editor.property("sceneId"), other)

    def test_image_draft_detects_changes_to_the_same_camera_in_the_room_editor(self):
        camera, dialog, slider = self.start_image_draft()
        amount = slider.property("value")
        room = require_type(self.editor.property("roomEditor"), SceneEditor)
        room.execute("saveCameraImage", dict(cameraId=camera, image={"contrast": 25}))
        wait_for_signal(room.saved)
        self.assertTrue(dialog.property("opened"))
        self.assertEqual(slider.property("value"), amount)
        self.assertFalse(dialog.property("canSave"))
        self.assertEqual(self.editor.imageSource(camera)["image"]["contrast"], 25)
        self.control("reloadCameraImage").click()
        self.assertEqual(slider.property("value"), 0)
        self.assertEqual(self.control("image_contrast").property("value"), 25)
        self.assertTrue(dialog.property("canSave"))

    def test_image_draft_is_retired_when_the_collection_changes(self):
        editor = self.editor
        camera, dialog, _ = self.start_image_draft()
        editor.execute("createCollection", {"name": "Other"})
        wait_for_signal(editor.saved)
        self.assertTrue(dialog.property("opened"))
        other = editor.property("document")["collections"][-1]["id"]
        editor.execute("activateCollection", {"id": other})
        wait_for_signal(editor.saved)
        if dialog.property("visible"):
            wait_for_signal(dialog.closed)
        self.assertFalse(dialog.property("visible"))
        self.assertEqual(editor.imageSource(camera)["image"]["brightness"], 0)

    def test_image_draft_survives_reload_after_another_instance_renames_the_camera(self):
        camera, dialog, slider = self.start_image_draft()
        amount = slider.property("value")
        profile = self.profiles.property("catalog")[0]["key"]
        writer = SceneStore(self.database, profile, ("Default", "Media", "Camera"))
        source = writer.load()["cameras"][0]
        writer.execute("saveCamera", dict(camera=source | {"name": "Stage"}, adding=False))
        save = self.control("saveCameraImage")
        save.click()
        wait_for_signal(self.editor.saved)
        self.assertEqual(self.editor.property("error"), "conflict")
        self.assertTrue(dialog.property("opened"))
        self.assertFalse(save.isEnabled())
        self.control("reloadCameraImage").click()
        wait_for_signal(self.editor.saved)
        self.assertEqual(slider.property("value"), amount)
        self.assertTrue(save.isEnabled())
        save.click()
        wait_for_signal(self.editor.saved)
        saved = writer.load()["cameras"][0]
        self.assertEqual(saved["id"], camera)
        self.assertEqual(saved["name"], "Stage")
        self.assertEqual(saved["image"]["brightness"], amount)

    def test_image_draft_can_retry_after_storage_failure(self):
        camera, dialog, slider = self.start_image_draft()
        amount = slider.property("value")
        save = self.control("saveCameraImage")
        with patch.object(SceneStore, "execute", side_effect=ValueError("storage")):
            save.click()
            wait_for_signal(self.editor.saved)
        self.assertTrue(dialog.property("opened"))
        self.assertEqual(slider.property("value"), amount)
        self.assertTrue(save.isEnabled())
        self.assertEqual(self.editor.imageSource(camera)["image"]["brightness"], 0)
        save.click()
        wait_for_signal(self.editor.saved)
        self.assertEqual(self.editor.imageSource(camera)["image"]["brightness"], amount)

    def test_image_preview_coalesces_motion_and_never_retargets_a_retired_feed(self):
        editor, engine = self.editor, self.transport
        key = self.add_network_camera()
        target = editor.bindFeed("@image:" + key, "preview", 320, 180, False)
        self.assertTrue(target)

        def reply():
            command = next(c for c in reversed(engine.commands) if c["action"] in ("scenes", "image_draft"))
            engine.sceneEvent.emit(dict(type="scene_result", serial=command["serial"], error=""))

        reply()
        for amount in range(1, 100):
            editor.previewImage(target, {"brightness": amount})
        self.assertEqual(sum(c["action"] == "image_draft" for c in engine.commands), 1)
        reply()
        self.assertEqual(engine.commands[-1]["imageDrafts"][target]["brightness"], 99)
        editor.previewImage(target, {"brightness": -20})
        editor.detachFeed(target)
        replacement = editor.bindFeed("@image:" + key, "other", 320, 180, False)
        reply()
        latest = engine.commands[-1]
        self.assertEqual(latest["action"], "scenes")
        self.assertEqual(latest["imageDrafts"], {replacement: editor.imageSource(key)["image"]})
        self.assertNotIn("image", latest["document"]["cameras"][0])
        reply()
        editor.previewImage(target, {"brightness": 25})
        self.assertIs(engine.commands[-1], latest)
        editor.detachFeed(replacement)

    def test_shared_camera_diagnostics_follow_nested_usage_recovery_and_offline(self):
        editor = self.editor
        scene = editor.property("scene")
        camera = self.add_network_camera()
        editor.execute("createScene", {"name": "Upper deck"})
        wait_for_signal(editor.saved)
        for name in ("View", "Inset"):
            editor.execute("addLayer", dict(kind="scene", sourceId=scene["id"], name=name))
            wait_for_signal(editor.saved)
            editor.execute("updateLayer", dict(id=editor.property("layerId"), visible=False))
            wait_for_signal(editor.saved)
        editor.selectScene(scene["id"])
        editor.bindSurface("test", 640, 360)
        for command in self.transport.commands:
            if command["action"] == "scenes":
                self.transport.sceneEvent.emit(
                    dict(
                        type="scene_result",
                        serial=command["serial"],
                        error="",
                        errors={camera: "private"},
                        projectionCameras=[camera],
                        programCameras=[],
                    )
                )
        status = editor.property("cameraDiagnostics")[camera]
        self.assertCountEqual(status["scenes"], [scene["name"], "Upper deck"])
        self.assertTrue(status["projection"])
        self.assertFalse(status["program"])
        self.assertEqual(status["error"], "camera_unavailable")
        dialog = self.control("cameraDialog")
        dialog.openCamera(camera, False)
        if not dialog.property("opened"):
            wait_for_signal(dialog.opened)
        self.assertIn("Upper deck", self.control("cameraUsage").property("text"))
        warning = self.control("cameraWarning")
        self.assertTrue(warning.isVisible())
        self.assertNotIn("private", warning.property("text"))
        serial = next(c["serial"] for c in reversed(self.transport.commands) if c["action"] == "scenes")
        self.transport.sceneEvent.emit(dict(type="scene_status", serial=serial, errors={}))
        self.assertFalse(warning.isVisible())
        self.transport.sceneEvent.emit(dict(type="scene_offline"))
        self.assertFalse(editor.property("cameraDiagnostics")[camera]["projection"])
        dialog.reject()
        editor.bindSurface("", 0, 0)

    def test_camera_controls_commit_the_acknowledged_token_outside_the_video_graph(self):
        calls = []

        class Camera:
            protocol = PtzProtocol.ONVIF

            def control(self, request, cancellation):
                calls.append(request.kind.value)
                return "close-up"

            def recall(self, request, cancellation):
                calls.append(request.preset.remote_token)

        executor = PtzExecutor({PtzProtocol.ONVIF: Camera()}, request_id_factory=lambda: "test")
        self.enterContext(patch("solin.features.scenes.ptz.create_executor", return_value=executor))
        editor = self.editor
        settings = require_type(editor.property("cameras"), CameraSettings)
        ptz = require_type(editor.property("ptz"), PtzControls)
        self.assertFalse(self.control("openPtz").isVisible())
        settings.begin(editor.property("document"), editor.property("sceneId"), "", True)
        settings.save(
            dict(
                id="",
                kind="rtsp",
                name="Stage",
                uri="rtsp://camera.invalid/live",
                transport="tcp",
                latency=200,
                ptz=dict(protocol="onvif", endpoint="http://camera.invalid/ptz", profileToken="hd"),
            ),
            "",
            "",
        )
        self.assertFalse(settings.property("error"))
        wait_for_signal(editor.saved)
        if ptz.busy:
            wait_for_signal(ptz.stateChanged)
        self.assertTrue(self.control("openPtz").isVisible())
        self.window.show()
        self.control("openPtz").click()
        panel = self.control("ptzPanel")
        self.assertTrue(panel.property("visible"))
        if not panel.property("opened"):
            wait_for_signal(panel.opened)
        self.assertFalse(calls)
        ptz.store("Stage", "", "")
        wait_for_signal(editor.saved)
        preset = ptz.property("camera")["presets"][0]
        self.assertEqual(preset["remoteToken"], "close-up")
        self.control("ptzRecall").click()
        wait_for_signal(ptz.stateChanged)
        self.assertEqual(calls, ["create_preset", "close-up"])
        panel.close()
        # Stop CanvasPreview before taking ownership of the test surface. A late
        # target from the render thread would otherwise submit another document.
        self.window.hide()
        self.assertFalse(self.control("sceneVideo").property("active"))
        editor.bindSurface("test", 640, 360)

        def last_document():
            return next(item for item in reversed(self.transport.commands) if item["action"] == "scenes")

        command = last_document()
        self.transport.sceneEvent.emit(dict(type="scene_result", serial=command["serial"], error=""))
        camera = last_document()["document"]["cameras"][0]
        self.assertNotIn("ptz", camera)
        self.assertNotIn("presets", camera)
        self.transport.sceneEvent.emit(dict(type="scene_result", serial=last_document()["serial"], error=""))
        before = last_document()["serial"]
        action = dict(presetId=preset["id"], timeoutMs=4000, onTimeout="keep_current")
        choices = editor.property("entryCameras")
        self.assertEqual([p["id"] for c in choices for p in c["presets"]], [preset["id"]])
        editor.execute("setEntryActions", dict(id=editor.property("sceneId"), entryActions=[action]))
        wait_for_signal(editor.saved)
        self.assertEqual(editor.property("scene")["entryActions"], [action])
        self.assertEqual(last_document()["serial"], before)
        self.assertEqual(calls, ["create_preset", "close-up"])
        editor.bindSurface("", 0, 0)

    def test_alt_crop_cannot_leave_only_the_opposite_margin(self):
        self.resize_editor(1366)
        self.editor.bindSurface("test", 1920, 1080)
        layer = self.editor.property("scene")["layers"][0]
        self.editor.selectLayer(layer["id"])
        serial = next(c["serial"] for c in reversed(self.transport.commands) if c["action"] == "scenes")
        self.transport.sceneEvent.emit(
            dict(
                type="scene_result",
                serial=serial,
                error="",
                sizes={layer["id"]: dict(width=1080, height=1080)},
            )
        )
        stage = self.control("sceneStage")
        canvas = self.control("sceneCanvas")
        start = stage.boundingRect().center()
        start.setX(0)
        end = stage.boundingRect().center()
        end.setX(stage.width() * 0.95)
        canvas.press(start)
        canvas.drag(end, Qt.KeyboardModifier.AltModifier.value)
        canvas.release(end)
        wait_for_signal(self.editor.saved)
        result = self.editor.property("layer")
        self.assertLess(result["x"], (1920 + 1080) / (2 * 1920))
        self.assertGreater(result["x"], 0.7)
        self.assertAlmostEqual(result["x"] + result["width"], 1)
        self.editor.bindSurface("", 0, 0)

    def test_only_last_draft_is_sent_and_commit_supersedes_pending_motion(self):
        editor, engine = self.editor, self.transport
        editor.bindSurface("test", 640, 360)

        def reply():
            command = engine.commands[-1]
            engine.sceneEvent.emit(dict(type="scene_result", serial=command["serial"], error=""))

        reply()
        layer = editor.property("scene")["layers"][0]
        editor.selectLayer(layer["id"])
        for i in range(100):
            editor.draft(layer | {"x": i / 100})
        self.assertEqual(sum(c["action"] == "scene_draft" for c in engine.commands), 1)
        reply()
        self.assertEqual(engine.commands[-1]["layer"]["x"], 0.99)
        editor.draft(layer | {"x": 0.3})
        editor.execute("updateLayer", {"id": layer["id"], "x": 0.5})
        wait_for_signal(editor.saved)
        reply()
        self.assertEqual(engine.commands[-1]["action"], "scenes")
        self.assertEqual(engine.commands[-1]["document"]["scenes"][0]["layers"][0]["x"], 0.5)
        editor.bindSurface("", 0, 0)
