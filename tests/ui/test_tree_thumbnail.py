from unittest.mock import patch

from PySide6.QtCore import QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QImage
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest

from solin.core.media.probe import MediaInfo
from solin.features.media_tree.rows import TreeRows
from tests.support.playback import audio_file, simulate_playback
from tests.support.qml import qml, require_type
from tests.support.signals import wait_for_signal
from tests.support.window_case import ShellCase
from tests.ui.playlist import open_playlist, playlist_row


class TreeThumbnailTests(ShellCase):
    def setUp(self) -> None:
        simulate_playback(self)
        super().setUp()
        self.store = open_playlist(self)

    def add_file(self, source: QUrl) -> QQuickItem:
        self.assertTrue(self.store.addFiles([source], "", ""))
        wait_for_signal(self.store.saved)
        return playlist_row(self, self.store.tree.nodes[0].id)

    def thumbnail(self, row: QQuickItem) -> QQuickItem:
        return next(i for i in self.visual_items(row) if i.property("mediaType") is not None)

    def test_duration_stays_on_the_thumbnail_when_the_file_becomes_unavailable(self):
        source = audio_file(self.database.with_suffix(".wav"))
        with patch(
            "solin.features.media_tree.scanner.probe_media", return_value=MediaInfo("Clip", 62000, False)
        ):
            row = self.add_file(source)
        thumbnail = self.thumbnail(row)
        badges = [i for i in self.visual_items(row) if i.isVisible() and "1:02" in (i.property("text") or "")]
        self.assertEqual(len(badges), 1)
        badge = badges[0]
        self.assertTrue(
            thumbnail.boundingRect().contains(badge.mapRectToItem(thumbnail, badge.boundingRect()))
        )

        rows = require_type(self.store.property("rows"), TreeRows)
        rows.check_paths({self.store.tree.nodes[0].path})
        self.assertTrue(thumbnail.property("missing"))
        self.assertTrue(badge.isVisible())
        play = next(i for i in self.visual_items(row) if i.property("glyph") == "play")
        self.assertFalse(play.isEnabled())

    def test_local_thumbnail_is_delivered_and_refreshed_when_replaced(self):
        path = self.database.with_suffix(".png")
        image = QImage(80, 40, QImage.Format.Format_RGB32)
        image.fill(0)
        self.assertTrue(image.save(str(path)))
        thumbnail = self.thumbnail(self.add_file(QUrl.fromLocalFile(str(path))))
        if not thumbnail.property("loaded"):
            wait_for_signal(qml(thumbnail).loadedChanged)
        self.assertTrue(thumbnail.property("loaded"))
        self.assertTrue(image.scaled(36, 36).save(str(path)))
        if self.store.scanning:
            wait_for_signal(self.store.scanChanged)
        self.store.checkFiles()
        wait_for_signal(qml(thumbnail).sourceChanged)
        if not thumbnail.property("loaded"):
            wait_for_signal(qml(thumbnail).loadedChanged)
        self.assertTrue(thumbnail.property("loaded"))

    def test_only_the_visible_copy_requests_the_image_while_dragging(self):
        path = self.database.with_suffix(".png")
        image = QImage(8, 8, QImage.Format.Format_RGB32)
        image.fill(0)
        self.assertTrue(image.save(str(path)))
        row = self.add_file(QUrl.fromLocalFile(str(path)))
        thumbnail = self.thumbnail(row)
        source = thumbnail.property("source")
        self.assertFalse(source.isEmpty())
        row.setVisible(False)
        self.assertTrue(thumbnail.property("source").isEmpty())
        row.setVisible(True)
        self.assertEqual(thumbnail.property("source"), source)

        grip = next(i for i in self.visual_items(row) if i.property("glyph") == "grip")
        start = grip.mapToScene(QPointF(grip.width() / 2, grip.height() / 2)).toPoint()
        mouse = Qt.MouseButton.LeftButton
        no = Qt.KeyboardModifier.NoModifier
        QTest.mousePress(self.window, mouse, no, start)
        try:
            QTest.mouseMove(self.window, start + QPoint(48, 0))
            self.assertTrue(row.property("gap"))
            self.assertTrue(thumbnail.property("source").isEmpty())
            ghost = next(
                i for i in self.visual_items(self.workspace) if i.property("entry") and i.property("preview")
            )
            self.assertEqual(self.thumbnail(ghost).property("source"), source)
        finally:
            self.key(Qt.Key.Key_Escape)
            QTest.mouseRelease(self.window, mouse, no, start)
        self.assertEqual(thumbnail.property("source"), source)
