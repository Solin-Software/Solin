"""Exercise the generic tree without a profile, a network service or a player."""

from PySide6.QtCore import QObject, QPointF, QSize, Qt, QUrl
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickItem, QQuickWindow
from PySide6.QtTest import QTest

from solin.bootstrap import UI
from solin.core.media.assets.service import MediaAssetService
from solin.features.media_tree.controller import MediaTree
from solin.features.media_tree.domain import Node, Policy
from solin.features.media_tree.operations import Request, perform
from solin.features.media_tree.repository import TreeResult
from solin.features.media_tree.transfers import Transfer
from tests.support.qml import qml, require_type
from tests.support.signals import wait_for_signal, wait_until
from tests.support.window_case import WindowTestCase

URL = "https://example.invalid/Clip.mp4?token=AbC.xyz"


class TreeDownloadTests(WindowTestCase):
    def setUp(self) -> None:
        assets = MediaAssetService(None)
        self.addCleanup(assets.close)
        self.engine = QQmlApplicationEngine()
        requests: list[Request] = []
        self.store = MediaTree("profile", "tree", Policy(), requests.append, self.engine, assets)
        self.addCleanup(self.dispose_engine, self.engine)
        self.engine.setInitialProperties({"store": self.store})
        self.engine.loadData(
            b"""
            import QtQuick
            import "media_tree"
            Window {
                required property var store
                MediaTreeView {
                    anchors.fill: parent
                    store: parent.Window.window.store
                    playbackProtection: true
                }
            }
            """,
            QUrl.fromLocalFile(UI.as_posix() + "/"),
        )
        (window,) = self.engine.rootObjects()
        self.window = require_type(window, QQuickWindow)
        self.resize_window(self.window, QSize(600, 480))
        nodes = tuple(
            Node(str(i), "media", str(i), path=path, media_type="video")
            for i, path in enumerate((URL, URL, "pending:3"))
        )
        nodes += (Node("cue", "media", "Unsupported cue"),)
        self.store.completed(perform(requests.pop(), lambda command: TreeResult(command, 1, nodes)))
        self.view = next(
            i for i in self.visual_items(self.window.contentItem()) if hasattr(i, "playRequested")
        )
        self.listing = next(i for i in self.visual_items(self.view) if i.property("model") is self.store.rows)
        qml(self.listing).forceLayout()
        self.engine.incubationController().incubateFor(1000)
        for item in self.visual_items(self.view):
            item.ensurePolished()
        self.downloads: list[str] = []
        self.plays: list[str] = []
        self.store.downloadRequested.connect(self.downloads.append)
        qml(self.view).playRequested.connect(self.plays.append)

    def row(self, key: str) -> QQuickItem:
        return next(i for i in self.visual_items(self.view) if (i.property("entry") or {}).get("key") == key)

    def button(self, key: str, glyph: str) -> QQuickItem:
        return next(i for i in self.visual_items(self.row(key)) if i.property("glyph") == glyph)

    def assert_no_action(self, key: str, glyph: str) -> None:
        self.assertNotIn(glyph, [i.property("glyph") for i in self.visual_items(self.row(key))])

    def test_reopened_context_menu_keeps_responding_to_hover(self):
        self.store.transfer(URL, Transfer("ready", 1.0, "offline.mp4"))
        self.window.show()
        self.assertTrue(QTest.qWaitForWindowExposed(self.window))
        row = self.row("0")
        point = row.mapToScene(row.boundingRect().center()).toPoint()
        menu = qml(require_type(self.view.findChild(QObject, "treeMediaMenu"), QObject))
        for _ in range(2):
            QTest.mouseMove(self.window, point)
            QTest.mouseClick(self.window, Qt.MouseButton.RightButton, pos=point)
            self.assertTrue(wait_until(menu.opened, lambda: menu.property("opened")))
            content = require_type(menu.property("contentItem"), QQuickItem)
            items = [
                item
                for item in self.visual_items(content)
                if item.isVisible() and item.isEnabled() and hasattr(item, "triggered")
            ]
            self.assertGreater(len(items), 1)
            for item in items:
                item.setProperty("hoverEnabled", True)  # Offscreen platforms disable hover by default.
                QTest.mouseMove(self.window, item.mapToScene(item.boundingRect().center()).toPoint())
                # Check after Qt has rendered the new highlight and reconciled hover.
                for _ in range(2):
                    self.window.update()
                    wait_for_signal(self.window.frameSwapped)
                self.assertTrue(item.property("hovered"), item.property("text"))
            self.key(Qt.Key.Key_Escape)
            self.assertTrue(wait_until(menu.closed, lambda: not menu.property("visible")))

    def test_idle_screen_requires_a_ready_download_and_a_current_confirmation(self):
        requests: list[str] = []
        qml(self.view).idleRequested.connect(requests.append)
        self.listing.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Home)
        self.key(Qt.Key.Key_F10, Qt.KeyboardModifier.ShiftModifier)
        action = require_type(self.view.findChild(QQuickItem, "setIdleScreen"), QQuickItem)
        self.assertFalse(action.isEnabled())
        for state in ("queued", "downloading", "error"):
            self.store.transfer(URL, Transfer(state, 0.0, ""))
            self.assertFalse(action.isEnabled())
        self.store.transfer(URL, Transfer("ready", 1.0, "offline.mp4"))
        self.assertTrue(action.isVisible() and action.isEnabled())
        action.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Return)
        confirm = next(
            o
            for o in self.view.findChildren(QObject)
            if hasattr(o, "canSaveChanged") and o.property("visible")
        )
        self.assertFalse(requests)
        self.assertTrue(confirm.property("canSave"))
        self.view.setProperty("idleBusy", True)
        self.assertFalse(confirm.property("canSave"))
        self.view.setProperty("idleBusy", False)
        self.store.transfer(URL, Transfer("remote", 0.0, ""))
        self.assertFalse(confirm.property("canSave"))
        self.key(Qt.Key.Key_Escape)
        self.assertFalse(requests)

        self.store.transfer(URL, Transfer("ready", 1.0, "offline.mp4"))
        qml(self.button("1", "more")).click()
        qml(action).click()
        self.assertTrue(confirm.property("canSave"))
        qml(confirm).accept()
        self.assertEqual(requests, ["1"])
        self.assertFalse(self.plays)

    def test_unsupported_row_has_no_media_actions_or_activation(self):
        self.assert_no_action("cue", "play")
        self.assert_no_action("cue", "cloud-download")
        row = self.row("cue")
        self.assertFalse(row.property("playable"))
        self.assertTrue(row.property("mediaDetails"))
        self.view.setProperty("playbackProtection", False)
        self.listing.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_End)
        self.key(Qt.Key.Key_Return)
        self.store.requestDownload("cue")
        self.assertFalse(self.plays or self.downloads)

    def test_download_follows_the_action_column_and_skips_unresolved_rows(self):
        self.listing.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Home)
        play = self.button("0", "play")
        cloud = self.button("0", "cloud-download")
        self.assertEqual(self.key(Qt.Key.Key_Right), cloud)
        self.assertEqual(self.key(Qt.Key.Key_Right), play)
        self.assertEqual(self.key(Qt.Key.Key_Left), cloud)
        self.assertEqual(self.key(Qt.Key.Key_Tab), play)
        self.assertEqual(self.key(Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier), cloud)
        self.assertEqual(self.key(Qt.Key.Key_Down), self.button("1", "cloud-download"))
        self.key(Qt.Key.Key_Return)
        self.assertEqual(self.downloads, ["1"])
        self.assertEqual(self.key(Qt.Key.Key_Down), self.row("2"))
        self.assertFalse(self.button("2", "play").isEnabled())
        self.assert_no_action("2", "cloud-download")
        self.view.setProperty("playbackProtection", False)
        self.key(Qt.Key.Key_Return)
        self.assertFalse(self.plays)

    def test_download_precedes_play_and_releases_space_without_moving_play(self):
        def position(glyph):
            for item in self.visual_items(self.view):
                item.ensurePolished()
            return self.button("0", glyph).mapToScene(QPointF()).x()

        play = position("play")
        self.assertLess(position("cloud-download"), play)
        self.store.transfer(URL, Transfer("downloading", 0.5, ""))
        self.assertEqual(position("play"), play)
        self.store.transfer(URL, Transfer("ready", 1.0, "offline.mp4"))
        self.assertEqual(position("play"), play)
        self.assert_no_action("0", "cloud-download")
        self.listing.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Home)
        self.assertEqual(self.key(Qt.Key.Key_Right), self.button("0", "play"))

    def test_changing_actions_restores_keyboard_focus_to_the_current_row(self):
        self.listing.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Home)
        self.assertEqual(self.key(Qt.Key.Key_Right), self.button("0", "cloud-download"))
        self.store.transfer(URL, Transfer("queued", 0.0, ""))
        self.assertTrue(self.row("0").hasActiveFocus())
        self.assertEqual(self.key(Qt.Key.Key_Right), self.button("0", "play"))
        self.store.transfer(URL, Transfer("ready", 1.0, "offline.mp4"))
        self.assertTrue(self.button("0", "play").hasActiveFocus())
        self.view.setProperty("playbackProtection", False)
        self.assert_no_action("0", "play")
        self.assertTrue(self.row("0").hasActiveFocus())

    def test_download_and_retry_never_activate_a_direct_play_card(self):
        self.view.setProperty("playbackProtection", False)
        cloud = self.button("0", "cloud-download")
        for item in self.visual_items(self.view):
            item.ensurePolished()
        center = cloud.mapToScene(QPointF(cloud.width() / 2, cloud.height() / 2)).toPoint()
        mouse = Qt.MouseButton.LeftButton
        no = Qt.KeyboardModifier.NoModifier
        QTest.mouseClick(self.window, mouse, no, center)
        self.assertEqual(self.downloads, ["0"])
        for state, progress in (("queued", 0.0), ("downloading", 0.5)):
            self.store.transfer(URL, Transfer(state, progress, ""))
            self.assert_no_action("0", "cloud-download")
            self.assert_no_action("1", "cloud-download")
            QTest.mouseClick(self.window, mouse, no, center)
        self.store.transfer(URL, Transfer("error", 0.0, ""))
        self.assertTrue(self.button("0", "cloud-download").isVisible())
        self.listing.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Home)
        self.assertEqual(self.key(Qt.Key.Key_Tab), self.button("0", "cloud-download"))
        self.key(Qt.Key.Key_Space)
        self.assertEqual(self.downloads, ["0", "0"])
        self.store.transfer(URL, Transfer("ready", 1.0, "offline.mp4"))
        self.assert_no_action("0", "cloud-download")
        self.assertTrue(self.row("0").hasActiveFocus())
        self.assertFalse(self.plays)
        self.assertEqual(self.store.tree.nodes[0].path, URL)
        self.store.transfer(URL, Transfer("remote", 0.0, ""))
        self.assertTrue(self.button("0", "cloud-download").isVisible())
