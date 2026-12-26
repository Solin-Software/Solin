"""Exercise operator controls without a live projector, network or profile."""

from PySide6.QtCore import QObject, QSize, Qt, QUrl
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickItem, QQuickWindow
from PySide6.QtTest import QSignalSpy

from solin.bootstrap import UI
from tests.support.qml import qml, require_type
from tests.support.window_case import WindowTestCase


class IdleScreenTests(WindowTestCase):
    def load(self, body: bytes) -> QQuickItem:
        self.engine = QQmlApplicationEngine()
        self.addCleanup(self.dispose_engine, self.engine)
        self.engine.loadData(
            b"""
            import QtQuick
            import "design"
            import "settings"
            import "monitors"
            InteractionWindow {
            """
            + body
            + b"}",
            QUrl.fromLocalFile(UI.as_posix() + "/"),
        )
        (root,) = self.engine.rootObjects()
        self.window = require_type(root, QQuickWindow)
        self.resize_window(self.window, QSize(680, 530))
        control = require_type(root.findChild(QQuickItem, "control"), QQuickItem)
        for item in self.visual_items(control):
            item.ensurePolished()
        return control

    def activate(self, name: str) -> None:
        button = require_type(self.window.findChild(QQuickItem, name), QQuickItem)
        self.assertTrue(button.isEnabled() and button.isVisible())
        button.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Return)

    def test_fetch_during_edit_cancel_and_retry_after_failed_save(self):
        card = self.load(b"""
            YearTextCard {
                objectName: "control"
                width: 500
                yearText: QtObject {
                    property string quote: "Original"
                    property string reference: "First"
                    property int year: 2026
                    property string languageLabel: "English"
                    property bool custom: false
                    property string status: "ready"
                    property url preview
                    property url draftPreview
                    property string draft
                    signal saved()
                    signal saving(string quote, string reference)
                    function refresh() { status = "loading" }
                    function renderDraft(q, r) { draft = q }
                    function clearDraft() { draft = "" }
                    function save(q, r) { status = "saving"; saving(q, r) }
                }
            }
        """)
        service = card.property("yearText")
        saves = QSignalSpy(qml(service).saving)
        self.activate("refreshYearText")
        self.assertEqual(service.property("status"), "loading")
        self.activate("editYearText")
        editor = next(o for o in card.findChildren(QObject) if hasattr(o, "canSaveChanged"))
        if not editor.property("opened"):
            self.assertTrue(QSignalSpy(qml(editor).opened).wait(1500))
        field = self.window.activeFocusItem()
        field.setProperty("text", "Draft")
        reference = self.key(Qt.Key.Key_Tab)
        self.assertEqual(reference.property("text"), "First")
        reference.setProperty("text", "Draft reference")
        service.setProperty("quote", "Fetched")
        service.setProperty("reference", "Second")
        service.setProperty("status", "ready")
        self.assertEqual(field.property("text"), "Draft")
        self.assertEqual(reference.property("text"), "Draft reference")
        self.assertTrue(QSignalSpy(qml(service).draftChanged).wait(1500))
        self.assertEqual(service.property("draft"), "Draft")
        self.key(Qt.Key.Key_Escape)
        self.assertFalse(service.property("draft"))
        self.assertEqual(saves.count(), 0)
        self.activate("editYearText")
        self.assertEqual(field.property("text"), "Fetched")
        field.setProperty("text", "  ")
        self.assertFalse(editor.property("canSave"))
        field.setProperty("text", "  Revised  ")
        self.activate("saveYearText")
        self.assertEqual(saves.at(0), ["Revised", "Second"])
        self.key(Qt.Key.Key_Escape)
        self.assertTrue(editor.property("visible"))
        service.setProperty("status", "error")
        self.assertEqual(field.property("text").strip(), "Revised")
        self.activate("saveYearText")
        self.assertEqual(saves.count(), 2)
        service.setProperty("status", "ready")
        qml(service).saved.emit()
        self.assertFalse(service.property("draft"))
        self.assertFalse(editor.property("opened"))

    def test_picker_waits_for_session_confirmation_and_respects_busy_state(self):
        panel = self.load(b"""
            MonitorPanel {
                objectName: "control"
                width: 360
                height: 260
                monitors: QtObject {
                    property var screens: []
                    property var failures: []
                    property bool windowed: false
                    signal takeoverRequested(string handle, string name)
                }
                idle: QtObject {
                    property string imagePatterns: "*.png"
                    property string videoPatterns: "*.mp4"
                    property string path
                    property string title
                    property string kind
                    property string error
                    property bool busy
                    property url preview
                    property url chosen
                    function choose(url) { chosen = url; busy = true }
                    function clear() { path = "" }
                }
            }
        """)
        idle = panel.property("idle")
        picker = require_type(panel.findChild(QObject, "idleMediaPicker"), QObject)
        choose = require_type(panel.findChild(QQuickItem, "chooseIdleMedia"), QQuickItem)
        clear = self.icon("reset")
        self.assertFalse(clear.isVisible())
        choose.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.assertLessEqual(choose.mapToItem(panel, choose.boundingRect().bottomLeft()).y(), panel.height())
        url = QUrl.fromLocalFile(str(UI / "design" / "icons" / "image.svg"))
        picker.setProperty("selectedFile", url)
        qml(picker).rejected.emit()
        self.assertTrue(idle.property("chosen").isEmpty())
        qml(picker).accepted.emit()
        self.assertEqual(idle.property("chosen"), url)
        self.assertFalse(choose.isEnabled())
        self.assertFalse(clear.isVisible())
        idle.setProperty("busy", False)
        idle.setProperty("path", url.toLocalFile())
        idle.setProperty("title", "Presentation")
        idle.setProperty("kind", "image")
        self.assertTrue(clear.isVisible())
        clear.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Return)
        self.assertFalse(idle.property("path"))
        self.assertTrue(choose.hasActiveFocus())
