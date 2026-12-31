from unittest.mock import patch

from PySide6.QtCore import QPoint, QPointF, QSize, Qt, QUrl
from PySide6.QtGui import QGuiApplication, QWheelEvent
from PySide6.QtQml import QQmlComponent
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QSignalSpy, QTest

from solin.bootstrap import UI
from solin.features.monitors.displays import Display, DisplayTopology
from solin.features.monitors.presenter import Monitors
from tests.support.obs import FakeObsSocket
from tests.support.qml import QQmlListReference, qml, require_type
from tests.support.signals import wait_until
from tests.support.window_case import ShellCase


class QuickAccessTests(ShellCase):
    def open_obs(self) -> FakeObsSocket:
        self.resize_window(self.window, QSize(1280, 800))
        studio = qml(self.profiles).session.obs
        self.enterContext(patch.object(studio, "_socket_factory", FakeObsSocket))
        studio.setMediaScene("Media")
        studio.setEnabled(True)
        peer = require_type(studio.findChild(FakeObsSocket), FakeObsSocket)
        peer.ready(current="Media", recording=True)
        qml(self.panel_button("obs")).click()
        return peer

    def obs_controls(self) -> dict[str, QQuickItem]:
        self.window.grabWindow()
        return {
            item.objectName(): item
            for item in self.visual_items(self.window.contentItem())
            if item.isVisible() and item.objectName()
        }

    def test_obs_locator_follows_thumbnail_mode_and_collection_size_across_panels(self):
        peer = self.open_obs()
        names = [f"Camera {i}" for i in range(20)]
        peer.emit_event("SceneListChanged")
        peer.scene_list(*names[:-1], current=names[0])
        self.assertNotIn("locate_obs", self.obs_controls())
        peer.emit_event("SceneListChanged")
        peer.scene_list(*names, current=names[-1])

        for placement in ("temporary", "right", "bottom"):
            with self.subTest(placement=placement):
                if placement != "temporary":
                    qml(self.panel_button(f"dock-{placement}")).click()
                    self.dismiss()
                controls = self.obs_controls()
                grid = controls["obsScenes"]
                locator = controls["locate_obs"]
                locator.forceActiveFocus(Qt.FocusReason.TabFocusReason)
                self.key(Qt.Key.Key_Space)
                self.assertTrue(grid.hasActiveFocus())
                self.assertTrue(grid.property("currentItem").property("live"))
                self.assertTrue(grid.property("atXEnd" if placement == "bottom" else "atYEnd"))
                qml(controls["obsShowThumbnails"]).click()
                self.assertNotIn("locate_obs", self.obs_controls())
                qml(controls["obsShowThumbnails"]).click()

        peer.emit_event("SceneListChanged")
        peer.scene_list(*names[:-1], current=names[0])
        self.assertNotIn("locate_obs", self.obs_controls())
        self.assertFalse(peer.requests("SetCurrentProgramScene"))

    def test_obs_bottom_thumbnails_scroll_in_one_row_without_switching_scenes(self):
        peer = self.open_obs()
        peer.emit_event("SceneListChanged")
        names = ["Media", *[f"Camera {i}" for i in range(24)]]
        peer.scene_list(*names, current="Media")
        qml(self.panel_button("dock-bottom")).click()
        self.dismiss()
        controls = self.obs_controls()
        grid = controls["obsScenes"]
        self.assertGreater(grid.width(), self.stack().width() * 0.9)
        self.assertLessEqual(grid.property("contentHeight"), grid.height())
        self.assertGreater(grid.property("contentWidth"), grid.width())
        point = grid.mapToScene(grid.boundingRect().center())
        wheel = QWheelEvent(
            point,
            point,
            QPoint(),
            QPoint(0, -120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.ScrollUpdate,
            False,
        )
        self.app.sendEvent(self.window, wheel)
        self.assertGreater(grid.property("contentX"), 0)
        self.assertEqual(grid.property("contentY"), 0)
        grid.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_End)
        self.window.grabWindow()
        self.assertEqual(grid.property("currentIndex"), len(names) - 1)
        self.assertTrue(grid.property("atXEnd"))
        self.key(Qt.Key.Key_Home)
        self.assertTrue(grid.property("atXBeginning"))
        peer.emit_event("CurrentProgramSceneChanged", sceneName=names[-1])
        qml(controls["locate_obs"]).click()
        self.assertTrue(grid.property("atXEnd"))
        self.assertTrue(grid.property("currentItem").property("live"))
        qml(controls["obsShowThumbnails"]).click()
        self.window.grabWindow()
        self.assertGreater(grid.property("contentHeight"), grid.height())
        self.assertTrue(wait_until(qml(grid).contentYChanged, lambda: grid.property("atYEnd")))
        qml(controls["obsShowThumbnails"]).click()
        self.window.grabWindow()
        self.assertEqual(grid.property("currentIndex"), len(names) - 1)
        self.assertTrue(wait_until(qml(grid).contentXChanged, lambda: grid.property("atXEnd")))
        self.assertEqual(grid.property("contentY"), 0)
        self.assertFalse(peer.requests("SetCurrentProgramScene"))

    def test_obs_moves_between_docks_without_interrupting_the_program(self):
        peer = self.open_obs()
        studio = qml(self.profiles).session.obs
        requests = list(peer.sent)
        area = self.stack()
        full = area.size()
        tool = self.panel_button("obs")
        qml(self.panel_button("dock-right")).click()
        self.dismiss()
        self.assertLess(area.width(), full.width())
        self.assertEqual(studio.snapshot().dock, 1)
        qml(self.panel_button("dock-bottom")).click()
        self.assertEqual(area.width(), full.width())
        self.assertLess(area.height(), full.height())
        self.assertEqual(studio.snapshot().dock, 2)
        self.resize_window(self.window, QSize(720, 540))
        visible = self.obs_controls()
        self.assertGreater(visible["obsScenes"].width(), area.width() * 0.9)
        for name in ("obsRecord", "obsScenes"):
            item = visible[name]
            self.assertGreater(item.height(), 0)
            self.assertLessEqual(item.mapToScene(item.boundingRect().bottomRight()).y(), self.window.height())
        self.assertTrue(studio.recording)
        self.assertFalse(peer.aborted)
        self.assertEqual(peer.sent, requests)
        tool.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Return)
        scenes = visible["obsScenes"]
        self.assertTrue(scenes.hasActiveFocus())
        self.key(Qt.Key.Key_Right)
        self.assertEqual(scenes.property("currentIndex"), 1)
        self.assertFalse(peer.requests("SetCurrentProgramScene"))
        self.assertIs(self.key(Qt.Key.Key_Escape), tool)
        qml(self.panel_button("pin-off")).click()
        self.assertEqual(studio.snapshot().dock, 0)
        self.assertFalse(self.expanded(tool))

    def test_obs_thumbnail_return_survives_a_rejected_take_until_confirmed(self):
        peer = self.open_obs()
        studio = qml(self.profiles).session.obs
        qml(self.panel_button("dock-bottom")).click()
        self.dismiss()
        scenes = self.obs_controls()["obsScenes"]
        scenes.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        first = scenes.property("currentItem")
        QTest.mouseClick(
            self.window,
            Qt.MouseButton.RightButton,
            pos=first.mapToScene(first.boundingRect().center()).toPoint(),
        )
        self.assertEqual(studio.returnScene, "Camera")
        self.assertTrue(first.property("returnTarget"))
        self.key(Qt.Key.Key_Right)
        self.assertEqual(scenes.property("currentIndex"), 1)
        self.key(Qt.Key.Key_F10, Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(studio.returnScene, "Lectern")
        self.assertFalse(first.property("returnTarget"))
        self.assertTrue(scenes.property("currentItem").property("returnTarget"))
        self.assertFalse(peer.requests("SetCurrentProgramScene"))
        self.key(Qt.Key.Key_Return)
        self.assertEqual(peer.requests("SetCurrentProgramScene"), [{"sceneName": "Lectern"}])
        peer.respond("SetCurrentProgramScene", accepted=False)
        self.assertTrue(self.obs_controls()["obsStatus"].isVisible())
        self.assertTrue(scenes.property("currentItem").property("returnTarget"))
        self.assertEqual(studio.currentScene, "Media")
        self.key(Qt.Key.Key_Return)
        peer.respond("SetCurrentProgramScene")
        self.assertFalse(scenes.property("currentItem").property("returnTarget"))
        self.assertTrue(scenes.property("currentItem").property("live"))

    def test_disconnected_obs_panel_opens_its_settings_and_tracks_opt_in(self):
        self.enterContext(patch("solin.features.obs.presenter.ObsClient.open"))
        studio = qml(self.profiles).session.obs
        studio.setEnabled(True)
        tool = self.panel_button("obs")
        qml(tool).click()
        settings = next(
            item
            for item in self.visual_items(self.window.contentItem())
            if item.objectName() == "obsOpenSettings" and item.isVisible()
        )
        qml(settings).click()
        self.dismiss()
        self.wait_for_panel_destination()
        switch = next(
            item
            for item in self.visual_items(self.workspace)
            if item.objectName() == "obsEnabled" and item.isVisible()
        )
        self.assertTrue(switch.property("checked"))
        qml(switch).click()
        self.assertFalse(studio.enabled)
        self.assertFalse(
            any(
                item.objectName() == "quick_obs" and item.isVisible()
                for item in self.visual_items(self.workspace)
            )
        )

    def test_close_releases_all_projection_windows_in_one_pass(self):
        display = Display("display1", "A", "Projector", 1920, 1080)
        with (
            patch.object(DisplayTopology, "secondary", return_value=(display,)),
            patch.object(DisplayTopology, "place", return_value=True),
        ):
            self.window.show()
            require_type(self.engine.findChild(Monitors), Monitors).setWindowed(True)
            self.assertTrue(
                any(
                    w.isVisible() and w.property("handle") == "windowed"
                    for w in QGuiApplication.topLevelWindows()
                )
            )
            self.close_window_without_confirmation()
            self.assertFalse(
                any(
                    w.isVisible() and w.property("handle") == "windowed"
                    for w in QGuiApplication.topLevelWindows()
                )
            )

    def panel_button(self, glyph: str) -> QQuickItem:
        return next(
            item
            for item in self.visual_items(self.window.contentItem())
            if item.isVisible() and item.property("glyph") == glyph
        )

    def dismiss(self) -> None:
        if self.window.property("popupBlocking"):
            self.assertTrue(QSignalSpy(qml(self.window).popupBlockingChanged).wait(1200))
        self.assertFalse(self.window.property("popupBlocking"))

    def test_switch_temporary_tools_without_dismissing_or_exposing_the_page(self):
        monitors = self.icon("monitors")
        room = next(i for i in self.visual_items(self.workspace) if i.objectName() == "quick_room")
        self.click(monitors.mapToScene(monitors.boundingRect().center()).toPoint())
        self.assertTrue(self.window.property("popupBlocking"))
        changes = QSignalSpy(qml(self.window).popupBlockingChanged)
        self.click(room.mapToScene(room.boundingRect().center()).toPoint())
        self.assertTrue(room.property("checked"))
        self.assertFalse(monitors.property("checked"))
        self.panel_button("dock-right")
        self.assertEqual(changes.count(), 0)
        self.key(Qt.Key.Key_Escape)
        self.dismiss()
        self.assertIs(self.window.activeFocusItem(), room)
        qml(room).click()
        self.click(room.mapToScene(room.boundingRect().center()).toPoint())
        self.dismiss()
        self.assertFalse(room.property("checked"))

    def test_tool_headers_align_and_a_pinned_tool_remains_reachable(self):
        self.resize_window(self.window, QSize(1280, 800))
        room = next(i for i in self.visual_items(self.workspace) if i.objectName() == "quick_room")
        qml(room).click()
        menu = self.icon("menu")
        edge = menu.mapToScene(QPointF(0, menu.height())).y()

        def panel_start() -> float:
            self.window.grabWindow()
            panel = next(
                i
                for i in self.visual_items(self.window.contentItem())
                if i.isVisible() and i.objectName() == "roomQuick"
            )
            return panel.mapToScene(QPointF()).y()

        self.assertEqual(panel_start(), edge)
        qml(self.panel_button("dock-right")).click()
        self.dismiss()
        self.assertEqual(panel_start(), edge)
        qml(self.icon("monitors")).click()
        self.click(room.mapToScene(room.boundingRect().center()).toPoint())
        self.dismiss()
        self.assertTrue(self.expanded(room))
        self.assertIs(self.window.activeFocusItem(), room)
        self.assertEqual(panel_start(), edge)

    def test_monitor_panel_shields_background_and_cannot_pin(self):
        button = self.icon("monitors")
        button.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Return)
        self.assertTrue(self.window.property("popupBlocking"))
        self.assertFalse(
            any(
                item.isVisible() and item.property("glyph") in ("dock-right", "dock-bottom")
                for item in self.visual_items(self.window.contentItem())
            )
        )
        menu = self.icon("menu")
        self.click(menu.mapToScene(menu.boundingRect().center()).toPoint())
        self.dismiss()
        self.assertFalse(self.window.property("menuOpen"))
        qml(button).click()
        self.key(Qt.Key.Key_Escape)
        self.dismiss()
        self.assertIs(self.window.activeFocusItem(), button)

    def add_tool(self, glyph: str) -> None:
        component = QQmlComponent(self.engine)
        component.setData(
            b"""import QtQuick
                import "shell"
                WorkspaceTool {
                    key: "sample" + glyph
                    title: glyph
                    onDockRequested: destination => savedDock = destination
                    allowedDocks: WorkspaceTool.Right | WorkspaceTool.Bottom
                    Item {}
                }""",
            QUrl.fromLocalFile(UI.as_posix() + "/"),
        )
        self.assertTrue(component.isReady(), component.errors())
        tool = component.createWithInitialProperties({"glyph": glyph})
        tool.setParent(self.engine)
        self.assertTrue(QQmlListReference(self.workspace, "tools").append(tool))

    def test_accent_belongs_to_the_flyout_and_a_mark_to_the_pinned_tool(self):
        self.add_tool("remote")
        self.add_tool("clock")
        remote, clock = self.icon("remote"), self.icon("clock")

        def marked(button: QQuickItem) -> bool:
            return any(i.isVisible() and i.objectName() == "inPlaceMark" for i in self.visual_items(button))

        qml(remote).click()
        self.assertTrue(remote.property("checked"))
        self.assertFalse(marked(remote))
        qml(self.panel_button("dock-right")).click()
        self.dismiss()
        self.assertFalse(remote.property("checked"))
        self.assertTrue(marked(remote))
        self.assertTrue(self.expanded(remote))
        # A panel over the dock hides the pinned one without unpinning it.
        qml(clock).click()
        self.assertTrue(clock.property("checked"))
        self.assertTrue(marked(remote))
        self.assertFalse(self.expanded(remote))
        self.key(Qt.Key.Key_Escape)
        self.dismiss()
        self.assertTrue(self.expanded(remote))
        # Without space for the dock, the button opens the flyout again.
        self.resize_window(self.window, QSize(680, 530))
        self.assertFalse(marked(remote))
        qml(remote).click()
        self.assertTrue(remote.property("checked"))

    def test_panel_placement_is_independent_and_temporary_tools_cover_the_right_dock(self):
        self.add_tool("remote")
        self.add_tool("clock")
        area = self.stack()
        full = area.size()
        for glyph in ("remote", "clock"):
            qml(self.icon(glyph)).click()
            qml(self.panel_button("dock-right")).click()
            self.dismiss()
        self.assertLess(area.width(), full.width())
        self.assertTrue(self.expanded(self.icon("clock")))
        qml(self.icon("remote")).click()
        self.assertTrue(self.expanded(self.icon("remote")))
        self.assertFalse(self.window.property("popupBlocking"))
        pinned = area.size()
        qml(self.icon("monitors")).click()
        temporary = next(
            item
            for item in self.visual_items(self.window.contentItem())
            if item.isVisible()
            and item.property("monitors") is not None
            and item.property("contentY") is not None
        )
        self.assertGreaterEqual(
            temporary.mapToScene(QPointF()).x(), area.mapToScene(QPointF(area.width(), 0)).x()
        )
        self.assertEqual(area.size(), pinned)
        self.click(QPoint(100, 100))
        self.dismiss()
        self.assertTrue(self.expanded(self.icon("remote")))
        qml(self.panel_button("dock-bottom")).click()
        self.assertEqual(area.width(), pinned.width())
        self.assertLess(area.height(), pinned.height())
        self.assertTrue(self.expanded(self.icon("clock")))
        self.resize_window(self.window, QSize(680, 530))
        self.assertFalse(self.expanded(self.icon("clock")))
        qml(self.icon("clock")).click()
        self.assertTrue(self.window.property("popupBlocking"))
