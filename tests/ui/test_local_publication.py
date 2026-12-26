"""Interaction and late-worker delivery through the desktop publication selector."""

from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from PySide6.QtCore import QObject, Qt, QUrl
from PySide6.QtQml import QQmlComponent, QQmlEngine
from PySide6.QtQuick import QQuickItem, QQuickWindow

from solin.bootstrap import UI
from solin.core.jw.jwpub_import import Publication, PublicationItem
from solin.features.ingest.publication import PublicationController
from tests.support.local_publication import IMAGE, build_catalog_jwpub
from tests.support.qml import qml, require_type
from tests.support.qt import owned
from tests.support.signals import wait_until
from tests.support.window_case import WindowTestCase


class PublicationTests(WindowTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = build_catalog_jwpub(self.root / "test.jwpub")
        self.stage = self.root / "staging"
        self.controller = owned(self, PublicationController())
        self.addCleanup(self.controller.shutdown)
        self.batches: list[tuple[PublicationItem, ...]] = []
        self.controller.confirmed.connect(self.batches.append)
        self.loaded: list[str] = []
        self.controller.loaded.connect(self.loaded.append)

    def show_dialog(self):
        engine = owned(self, QQmlEngine())
        component = QQmlComponent(engine, engine)
        component.setData(
            b"""
            import QtQuick
            import "design"
            import "ingest"
            InteractionWindow {
                id: host
                required property QtObject selector
                width: 780
                height: 640
                PublicationDialog { objectName: "selector"; controller: host.selector }
            }
            """,
            QUrl.fromLocalFile(str(UI / "PublicationTest.qml")),
        )
        self.assertTrue(component.isReady(), component.errorString())
        root = component.createWithInitialProperties({"selector": self.controller})
        self.window = owned(self, require_type(root, QQuickWindow))
        self.addCleanup(self.window.close)
        self.dialog = qml(require_type(self.window.findChild(QObject, "selector"), QObject))
        self.activate_window()

    def wait_for_dialog(self):
        self.assertTrue(wait_until(self.dialog.opened, lambda: bool(self.dialog.property("opened"))))
        self.assertTrue(self.dialog.property("activeFocus"))

    def load(self, path: Path, *, talk: bool = False):
        controller = self.controller
        self.assertTrue(controller.open(path, self.stage, "E", talk))
        self.assertFalse(controller.open(path, self.stage, "E", talk))
        self.assertTrue(wait_until(controller.changed, lambda: not controller.busy))

    def entry(self, row: int) -> dict:
        model = self.controller.model
        return require_type(model.data(model.index(row), Qt.ItemDataRole.UserRole.value + 1), dict)

    def test_scoped_selection_partial_group_and_shared_ids(self):
        self.load(self.path)
        c = self.controller
        c.toggle("10", "")
        c.expand("10")
        c.toggle("10", "4")
        self.assertEqual(self.entry(0)["checkState"], Qt.CheckState.PartiallyChecked.value)
        c.search(" SEC ond ")
        self.assertEqual(c.model.rowCount(), 1)
        self.assertEqual(c.selectedCount, 2)
        c.toggle("20", "")
        self.assertEqual(c.selectedCount, 6)
        c.selectAll(True)
        self.assertEqual(c.selectedCount, 7)
        c.search("")
        self.assertTrue(self.entry(0)["expanded"])
        c.selectAll(False)
        self.assertEqual(c.model.rowCount(), 3)
        self.assertFalse(c.selectedCount)
        self.assertFalse(self.stage.exists())

    def test_public_talk_validates_symbol_before_replacing_and_remembering(self):
        talk = build_catalog_jwpub(
            self.root / "talk.jwpub", schema_sql="UPDATE Publication SET Symbol='s-34MP'"
        )
        c = self.controller
        self.load(self.path, talk=True)
        self.assertEqual(c.error, "symbol")
        self.assertEqual(self.loaded, [])
        self.load(talk, talk=True)
        c.toggle("10", "")
        self.load(self.path, talk=True)
        self.assertEqual(self.loaded, [str(talk)])
        self.assertEqual(c.sourcePath, str(talk))
        self.assertEqual(c.selectedCount, 3)
        c.confirm()
        c.confirm()
        self.assertTrue(wait_until(c.confirmed, lambda: bool(self.batches)))
        self.assertEqual(len(self.batches), 1)
        self.assertIsInstance(self.batches[0], tuple)
        self.assertEqual([item["source_item_id"] for item in self.batches[0]], ["4", "1", "6"])
        c.shutdown()
        self.assertEqual(Path(self.batches[0][1]["url"]).read_bytes(), IMAGE)

    def test_cancel_after_preparation_before_delivery_removes_only_pending_batch(self):
        self.load(self.path)
        c = self.controller
        c.toggle("10", "")
        prepared = Event()
        original = Publication.prepare

        def prepare(*args):
            result = original(*args)
            prepared.set()
            return result

        with patch.object(Publication, "prepare", prepare):
            c.confirm()
            self.assertTrue(prepared.wait(5))
            c.cancel()
        self.load(self.path)
        self.assertEqual(self.batches, [])
        self.assertFalse(list(self.stage.iterdir()))
        self.assertFalse(c.selectedCount)
        self.assertTrue(c.active)

    def test_dialog_keyboard_preview_and_handoff(self):
        c = self.controller
        c.browseRequested.connect(lambda: None)
        self.show_dialog()
        self.load(self.path)
        self.wait_for_dialog()
        self.assertTrue(c.canBrowse)
        view = require_type(self.window.findChild(QQuickItem, "publicationList"), QQuickItem)
        self.assertTrue(wait_until(qml(view).countChanged, lambda: view.property("count") == 3))
        qml(view).forceLayout()
        view.setProperty("currentIndex", 0)
        view.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Space)
        self.assertEqual(c.selectedCount, 3)
        self.assertEqual(c.model.rowCount(), 3)
        self.key(Qt.Key.Key_Right)
        self.assertEqual(c.model.rowCount(), 6)
        self.assertTrue(wait_until(c.model.dataChanged, lambda: bool(self.entry(1)["thumbnail"])))
        self.assertTrue(self.entry(1)["thumbnail"].startswith("data:image/png;base64,"))
        self.assertFalse(self.stage.exists())
        confirm = require_type(self.window.findChild(QQuickItem, "publicationImport"), QQuickItem)
        confirm.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Return)
        self.assertTrue(wait_until(c.confirmed, lambda: bool(self.batches)))
        self.assertFalse(c.active)

    def test_next_publication_can_open_immediately_on_confirmation(self):
        self.show_dialog()
        c = self.controller
        next_path = build_catalog_jwpub(self.root / "second.jwpub", direct=True)
        c.confirmed.connect(lambda _: c.open(next_path, self.stage))
        self.load(self.path)
        c.search("First")
        c.toggle("10", "")
        c.confirm()
        self.assertTrue(wait_until(c.loaded, lambda: len(self.loaded) == 2))
        self.assertEqual(c.sourcePath, str(next_path))
        self.assertTrue(c.active)
        self.assertEqual(c.selectedCount, 0)
        self.assertEqual(c.model.rowCount(), 3)
        self.wait_for_dialog()
        self.key(Qt.Key.Key_Escape)
        self.assertFalse(c.active)
        self.assertEqual(Path(self.batches[0][1]["url"]).read_bytes(), IMAGE)

    def test_escape_cancels_without_materialization(self):
        self.show_dialog()
        self.load(self.path)
        self.controller.selectAll(True)
        self.wait_for_dialog()
        self.key(Qt.Key.Key_Escape)
        self.assertFalse(self.controller.active)
        self.assertEqual(self.batches, [])
        self.assertFalse(self.stage.exists())
