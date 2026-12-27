import os
import unittest
from pathlib import Path

from PySide6.QtCore import QObject, QPoint, Qt, QUrl
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickItem, QQuickWindow
from PySide6.QtTest import QSignalSpy, QTest

from solin.bootstrap import UI
from solin.core.media.engine import PlaybackEngine
from solin.core.media.paths import runtime_root
from solin.core.media.protocol import fixed_end_ms
from solin.features.media_tree.trim import TrimEditor
from tests.support.playback import TrimTransport
from tests.support.qml import qml, require_type
from tests.support.qt import owned
from tests.support.signals import wait_until
from tests.support.window_case import WindowTestCase


class TrimDialogTests(WindowTestCase):
    def mount(self, *, native: bool = False):
        parent = owned(self, QObject())
        self.transport = TrimTransport(parent)
        self.playback = PlaybackEngine(parent)
        self.addCleanup(self.playback.wait_for_shutdown)
        channel = self.playback.trim if native else self.transport
        self.editor = TrimEditor(parent, channel)
        self.engine = QQmlApplicationEngine()
        self.addCleanup(self.dispose_engine, self.engine)
        self.addCleanup(self.editor.shutdown)
        self.engine.addImportPath(str(runtime_root() / "qml"))
        self.engine.setInitialProperties({"editor": self.editor})
        self.engine.loadData(
            b"""
            import QtQuick
            import QtQuick.Controls
            import "media_tree"
            ApplicationWindow {
                id: root
                required property var editor
                width: 680
                height: 530
                visible: true
                TrimDialog { editor: root.editor }
            }
        """,
            QUrl.fromLocalFile(str(UI / "TrimHarness.qml")),
        )
        (window,) = self.engine.rootObjects()
        self.window = require_type(window, QQuickWindow)
        self.dialog = qml(require_type(self.window.findChild(QObject, "trimDialog"), QObject))

    def control(self, name: str) -> QQuickItem:
        return require_type(self.window.findChild(QQuickItem, name), QQuickItem)

    def test_drag_and_keyboard_edit_then_cancel_without_publishing(self):
        self.mount()
        saved = QSignalSpy(self.editor.saveRequested)
        self.editor.open("item", "Audio", "clip.wav", "audio")
        self.transport.report("paused")
        self.assertTrue(wait_until(self.dialog.opened, lambda: self.dialog.property("opened")))
        seek = self.control("trimSeek")
        point = seek.mapToScene(seek.boundingRect().center()).toPoint()
        QTest.mouseClick(self.window, Qt.MouseButton.LeftButton, pos=point)
        self.assertAlmostEqual(self.editor.property("positionMs"), 5000, delta=15)
        grip = self.control("trimStartGrip")
        point = grip.mapToScene(grip.boundingRect().center()).toPoint()
        QTest.mousePress(self.window, Qt.MouseButton.LeftButton, pos=point)
        QTest.mouseMove(self.window, point + QPoint(100, 0))
        QTest.mouseRelease(self.window, Qt.MouseButton.LeftButton, pos=point + QPoint(100, 0))
        dragged = self.editor.property("startMs")
        self.assertGreater(dragged, 0)
        self.key(Qt.Key.Key_Right)
        self.assertEqual(self.editor.startMs, dragged + 1)
        field = self.control("trimEnd")
        field.forceActiveFocus()
        qml(field).selectAll()
        for key in (Qt.Key.Key_0, Qt.Key.Key_Period, Qt.Key.Key_1):
            self.key(key)
        self.assertFalse(self.dialog.property("canSave"))
        self.key(Qt.Key.Key_Escape)
        self.assertFalse(self.editor.active)
        self.assertEqual(saved.count(), 0)

    def test_accepting_a_start_field_edit_preserves_the_fixed_end_at_the_seek_limit(self):
        self.mount()
        saved = QSignalSpy(self.editor.saveRequested)
        self.editor.open(
            "item", "Audio", "clip.wav", "audio", base_duration_ticks=120_000_000, end_trim_ticks=20_000_000
        )
        self.transport.report("paused")
        self.assertTrue(wait_until(self.dialog.opened, lambda: self.dialog.property("opened")))
        self.assertEqual(self.control("trimSeek").property("to"), 10000)
        self.assertFalse(self.dialog.property("canSave"))
        field = self.control("trimStart")
        field.forceActiveFocus()
        qml(field).selectAll()
        self.key(Qt.Key.Key_1)
        self.assertTrue(self.dialog.property("canSave"))
        self.dialog.accept()
        self.assertEqual(saved.count(), 1)
        _, start, tail, base = saved.at(0)
        self.assertEqual((start, fixed_end_ms(base, tail)), (10_000_000, 10000))

    @unittest.skipUnless(os.getenv("SOLIN_TEST_GPU"), "Requires hardware-accelerated desktop")
    def test_paused_video_reaches_the_private_surface_and_clip_finishes(self):
        self.mount(native=True)
        video = Path(__file__).parents[1] / "fixtures/media_extract/video.mp4"
        self.editor.open("v", "Video", str(video), "video")
        self.assertTrue(
            wait_until(self.editor.stateChanged, lambda: bool(self.editor.ready), timeout_ms=20000)
        )
        surface = qml(require_type(self.control("trimVideo").property("item"), QQuickItem))
        self.assertTrue(wait_until(surface.frameReady, None, timeout_ms=10000))
        self.assertFalse(surface.property("error"))
        self.editor.moveHandle(True, 500)
        self.editor.moveHandle(False, 1500)
        qml(self.control("trimPlay")).click()
        self.assertTrue(self.editor.playing)
        self.assertTrue(
            wait_until(self.editor.stateChanged, lambda: not self.editor.playing, timeout_ms=10000)
        )
        self.assertFalse(self.editor.failed)
        self.assertEqual(self.editor.positionMs, 1500)
        self.dialog.reject()
