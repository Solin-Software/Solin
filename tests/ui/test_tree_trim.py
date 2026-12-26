"""The tree owns occurrence edits, while the injected editor owns only a draft."""

from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PySide6.QtCore import QObject, Qt, QUrl
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickItem, QQuickWindow

from solin.bootstrap import UI
from solin.core.media.assets.service import MediaAssetService
from solin.features.media_tree.controller import MediaTree
from solin.features.media_tree.details import MediaDetails
from solin.features.media_tree.domain import Node, Policy
from solin.features.media_tree.operations import Receipt, Request, perform
from solin.features.media_tree.repository import TreeCommand
from solin.features.media_tree.trim import TrimEditor
from solin.features.profiles.repository import ProfileRepository
from tests.support.playback import TrimTransport, audio_file
from tests.support.qml import qml, require_type
from tests.support.qt import owned
from tests.support.signals import wait_until
from tests.support.window_case import WindowTestCase


class TreeTrimTests(WindowTestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.repo = self.enterContext(closing(ProfileRepository(root / "test.db")))
        self.read = TreeCommand(self.repo.create("Local"), "playlist")
        path = audio_file(root / "track.wav").toLocalFile()
        self.audio = Node(
            "one",
            "media",
            "First",
            path=path,
            media_type="audio",
            details=MediaDetails(key_symbol="fixture", track=4),
            duration=10_000,
        )
        self.other = replace(self.audio, id="two")
        self.repo.tree(
            replace(self.read, nodes=(self.audio, self.other, Node("section", "section", "Group")))
        )
        self.pending: list[Request] = []
        assets = self.enterContext(closing(MediaAssetService(None)))
        owner = owned(self, QObject())
        self.tree = MediaTree(
            self.read.profile_id, self.read.context, Policy(), self.pending.append, owner, assets
        )
        self.addCleanup(self.tree.shutdown)
        self.tree.load()
        self.complete()

    def complete(self):
        self.tree.completed(perform(self.pending.pop(), self.repo.tree))

    def test_trim_is_occurrence_local_retryable_and_preserves_metadata(self):
        save = self.tree.save_trim
        self.assertFalse(save("section", 0, 0, 10_000_000))
        self.assertFalse(save("one", 0, 0, 999_999))
        self.assertFalse(save("one", 0, 0, 2**63))
        self.assertFalse(save("one", 0, 0, 10_000_000, expected=replace(self.audio, path="different.wav")))
        self.assertFalse(self.pending)
        self.assertTrue(save("one", 3_000_000_001, 2, 9_000_000_000))
        self.assertFalse(save("one", 0, 0, 10_000_000))
        self.tree.completed(Receipt(self.pending.pop(), error="storage"))
        self.assertEqual(self.tree.tree.by_id["one"], self.audio)
        self.assertTrue(save("one", 3_000_000_001, 2, 9_000_000_000))
        self.complete()
        self.repo.close()
        first, second, _ = self.repo.tree(self.read).nodes
        self.assertEqual(first.details, self.audio.details.cut(3_000_000_001, 2, 9_000_000_000))
        self.assertEqual(second, self.other)
        self.assertTrue(save("one", 0, 0, 9_000_000_000))
        self.complete()
        restored = self.tree.tree.by_id["one"]
        self.assertFalse(restored.details.trimmed)
        self.assertEqual(restored.details.duration(restored.duration), 900_000)

    def test_tree_menu_opens_the_injected_editor_for_the_current_occurrence(self):
        self.enterContext(patch.object(MediaAssetService, "url", return_value=QUrl()))
        transport = TrimTransport(self.tree)
        editor = TrimEditor(self.tree, transport)
        engine = QQmlApplicationEngine()
        self.addCleanup(self.dispose_engine, engine)
        self.addCleanup(editor.shutdown)
        engine.setInitialProperties({"store": self.tree, "editor": editor})
        engine.loadData(
            b"""
            import QtQuick
            import "design"
            import "media_tree"
            InteractionWindow {
                id: root
                required property var editor
                required property var store
                width: 800
                height: 600
                visible: true
                opacity: 0
                MediaTreeView {
                    anchors.fill: parent
                    store: root.store
                    trimEditor: root.editor
                    playbackProtection: true
                }
            }
            """,
            QUrl.fromLocalFile(str(UI / "TrimCommandTest.qml")),
        )
        self.window = require_type(engine.rootObjects()[0], QQuickWindow)

        def open_editor(key: str):
            node = self.tree.tree.by_id[key]
            editor.open(key, node.title, node.path, node.media_type)

        self.tree.trimRequested.connect(open_editor)
        editor.saveRequested.connect(self.tree.save_trim)
        view = next(
            i for i in self.visual_items(self.window.contentItem()) if i.property("model") is self.tree.rows
        )
        qml(view).forceLayout()
        view.setProperty("currentIndex", 1)
        view.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_F10, Qt.KeyboardModifier.ShiftModifier)
        action = require_type(self.window.findChild(QQuickItem, "mediaItemTrimAction"), QQuickItem)
        self.assertTrue(action.isEnabled() and action.isVisible())
        qml(action).click()
        self.assertTrue(editor.active)
        dialog = qml(require_type(self.window.findChild(QObject, "trimDialog"), QObject))
        self.assertTrue(wait_until(dialog.opened, lambda: dialog.property("opened")))
        transport.report("paused")
        editor.moveHandle(True, 500)
        dialog.accept()
        self.complete()
        self.assertEqual(self.tree.tree.by_id["one"], self.audio)
        self.assertEqual(self.tree.tree.by_id["two"].details.start_trim_ticks, 5_000_000)
