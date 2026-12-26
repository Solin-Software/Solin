# pyright: strict
"""Confirmation uses a real controller and an isolated window without a linked provider."""

from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import Property, QObject, Qt, QUrl, Signal
from PySide6.QtQml import QQmlApplicationEngine, QQmlComponent
from PySide6.QtQuick import QQuickItem, QQuickWindow

from solin.bootstrap import UI
from solin.core.media.assets.service import MediaAssetService
from solin.features.media_tree.controller import MediaTree
from solin.features.media_tree.domain import Node, Policy
from solin.features.media_tree.operations import Request, perform
from solin.features.media_tree.repository import TreeResult
from tests.support.qml import qml, require_type
from tests.support.qt import owned
from tests.support.signals import wait_until
from tests.support.window_case import WindowTestCase


class Folder(QObject):
    changed = Signal()

    def __init__(self, path: str, parent: QObject):
        super().__init__(parent)
        self.path = path
        self.updating = False

    @Property(list, notify=changed)
    def managedPaths(self) -> list[str]:
        return [self.path]

    @Property(bool, notify=changed)
    def busy(self) -> bool:
        return self.updating


class TreeRemovalDialog(WindowTestCase):
    def setUp(self) -> None:
        self.engine = owned(self, QQmlApplicationEngine())
        assets = MediaAssetService(None)
        self.addCleanup(assets.close)
        self.requests: list[Request] = []
        self.store = MediaTree("p", "tree", Policy(), self.requests.append, self.engine, assets)
        self.addCleanup(self.store.shutdown)
        path = Path(self.enterContext(TemporaryDirectory())) / "track.wav"
        path.touch()
        self.folder = Folder(str(path), self.store)
        self.store.attach_folder(self.folder)
        self.nodes = (
            Node("s", "section", "Section"),
            Node("a", "media", "Clip", "s", path=str(path), media_type="audio"),
        )
        self.store.load()
        self.respond(1)
        self.store.set_additional_media(1, {"": frozenset(("a",))})
        component = QQmlComponent(self.engine, self.engine)
        component.setData(
            b"""
            import QtQuick
            import "design"
            import "media_tree"
            InteractionWindow {
                id: root
                width: 500
                height: 420
                required property QtObject store
                MediaTreeView {
                    id: view
                    anchors.fill: parent
                    store: root.store
                    playbackProtection: true
                }
                function removeAdditional() { view.removeAdditionalMedia("Meeting") }
            }
            """,
            QUrl.fromLocalFile(UI.as_posix() + "/"),
        )
        self.assertTrue(component.isReady(), component.errorString())
        window = component.createWithInitialProperties({"store": self.store})
        self.window = owned(self, require_type(window, QQuickWindow))
        self.dialog = qml(require_type(self.window.findChild(QObject, "treeRemoval"), QObject))

    def respond(self, revision: int) -> None:
        self.store.completed(perform(self.requests.pop(), lambda c: TreeResult(c, revision, self.nodes)))

    def test_physical_delete_keeps_both_actions_and_requires_explicit_consent(self) -> None:
        self.dialog.begin("a", "Clip", False, False)
        self.assertTrue(wait_until(self.dialog.opened, lambda: bool(self.dialog.property("opened"))))
        footer = qml(require_type(self.dialog.property("footer"), QQuickItem))
        actions = [
            button for button in self.visual_items(footer) if button.isVisible() and hasattr(button, "click")
        ]
        self.assertEqual(len(actions), 2)
        confirm = next(button for button in actions if button.objectName() == "confirmTreeRemoval")
        self.assertTrue(confirm.isEnabled())
        self.assertFalse(confirm.property("highlighted"))
        qml(confirm).click()
        self.assertEqual(len(self.requests), 1)

    def test_keep_and_cancel_do_not_consent_to_physical_deletion(self) -> None:
        view = next(
            item
            for item in self.visual_items(self.window.contentItem())
            if item.metaObject().indexOfProperty("currentRow") >= 0
            and item.property("model") is self.store.property("rows")
        )
        self.app.processEvents()
        view.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Home)
        self.key(Qt.Key.Key_Delete)
        self.assertEqual(self.dialog.property("fileCount"), 1)
        keep = qml(require_type(self.window.findChild(QObject, "keepGroupMedia"), QObject))
        keep.click()
        self.assertEqual(self.dialog.property("fileCount"), 0)
        self.key(Qt.Key.Key_Escape)
        self.assertFalse(self.requests)
        view.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Delete)
        self.assertEqual(self.dialog.property("fileCount"), 1)
        self.assertTrue(wait_until(self.dialog.opened, lambda: bool(self.dialog.property("opened"))))
        confirm = require_type(self.window.findChild(QObject, "confirmTreeRemoval"), QQuickItem)
        self.assertTrue(confirm.isVisible() and confirm.isEnabled())
        qml(confirm).click()
        self.assertEqual(len(self.requests), 1)

    def test_bulk_rechecks_busy_and_revision_while_visible(self) -> None:
        qml(self.window).removeAdditional()
        self.assertEqual(self.dialog.property("fileCount"), 1)
        self.assertTrue(self.dialog.property("canSave"))
        self.folder.updating = True
        self.folder.changed.emit()
        self.assertFalse(self.dialog.property("canSave"))
        self.folder.updating = False
        self.folder.changed.emit()
        self.assertTrue(wait_until(self.store.scanChanged, lambda: not self.store.scanning))
        self.store.refresh()
        self.respond(2)
        self.assertFalse(self.dialog.property("canSave"))
        self.dialog.accept()
        self.assertFalse(self.requests)
