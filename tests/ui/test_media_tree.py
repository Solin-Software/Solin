from contextlib import closing
from dataclasses import replace
from pathlib import Path
from shutil import copyfile
from unittest.mock import patch

from PySide6.QtCore import QMimeData, QObject, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent, QImage
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest

from solin.core.media.framing import ImageTransform
from solin.core.media.probe import MediaInfo
from solin.features.media_tree.domain import Node
from solin.features.media_tree.repository import TreeCommand
from solin.features.media_tree.rows import TreeRows
from solin.features.profiles.repository import ProfileRepository
from solin.features.profiles.session import ProfileSession
from tests.support.playback import audio_file, simulate_playback
from tests.support.qml import qml, require_type
from tests.support.signals import wait_for_signal, wait_until
from tests.support.window_case import ShellCase
from tests.ui.playlist import open_playlist, playlist_row


class MediaTreeTests(ShellCase):
    def setUp(self) -> None:
        simulate_playback(self)
        # The dedicated thumbnail suite exercises real decoding. Interaction tests
        # must not leave a worker reading a temporary file during teardown.
        self.enterContext(patch("solin.core.media.assets.service.read_artwork", return_value=QImage()))
        super().setUp()
        path = self.database.with_suffix(".png")
        image = QImage(8, 8, QImage.Format.Format_RGB32)
        image.fill(0)
        self.assertTrue(image.save(str(path)))
        self.image = QUrl.fromLocalFile(str(path))
        self.store = open_playlist(self)
        self.rows = require_type(self.store.property("rows"), TreeRows)

    def tree_view(self) -> QQuickItem:
        # Shell tab strips use Qt-private instance models without Python converters.
        return next(
            item
            for item in self.visual_items(self.workspace)
            if item.metaObject().indexOfProperty("currentRow") >= 0 and item.property("model") is self.rows
        )

    def create(self, kind: str, parent: str, title: str) -> str:
        self.store.saveName("", kind, parent, title, "")
        wait_for_signal(self.store.saved)
        return next(node.id for node in self.store.tree.nodes if node.title == title)

    def row(self, key: str) -> QQuickItem:
        return playlist_row(self, key)

    def point(self, key: str, offset: int | None = None) -> QPoint:
        item = self.row(key)
        grip = next(i for i in self.visual_items(item) if i.property("glyph") == "grip")
        center = grip.mapToScene(QPointF(grip.width() / 2, grip.height() / 2))
        if offset is not None:
            center.setX(item.mapToScene(QPointF(item.property("inset") + offset, 0)).x())
        return center.toPoint()

    def image_files(self, count: int) -> list[QUrl]:
        source = Path(self.image.toLocalFile())
        return [self.image] + [
            QUrl.fromLocalFile(str(copyfile(source, source.with_stem(f"photo-{i}")))) for i in range(1, count)
        ]

    def add_images(self, count: int = 1) -> list[str]:
        self.assertTrue(self.store.addFiles(self.image_files(count), "", ""))
        wait_for_signal(self.store.saved)
        return [node.id for node in self.store.tree.nodes[-count:]]

    def test_refresh_above_viewport_keeps_rows_contiguous_when_scrolling_back(self):
        keys = self.add_images(30)
        view = self.tree_view()
        qml(view).forceLayout()
        qml(view).positionViewAtBeginning()
        height = self.row(keys[0]).height()
        view.setProperty("contentY", view.property("originY") + 12.5 * height)
        qml(view).forceLayout()
        anchor = self.row(keys[13])
        before = anchor.y() - view.property("contentY")

        session = require_type(self.profiles.session, ProfileSession)
        command = TreeCommand(session.profile_id, self.store.context)
        added = Node("added", "media", "Added", path=self.image.toLocalFile(), media_type="image")
        with closing(ProfileRepository(self.database)) as repo:
            current = repo.tree(command)
            nodes = current.nodes[:11] + (added,) + current.nodes[11:]
            self.assertFalse(repo.tree(replace(command, revision=current.revision, nodes=nodes)).error)
        self.store.refresh()
        self.assertTrue(wait_until(self.store.stateChanged, lambda: added.id in self.store.tree.by_id))
        qml(view).forceLayout()
        self.assertAlmostEqual(self.row(keys[13]).y() - view.property("contentY"), before)

        view.setProperty("contentY", view.property("contentY") - 4 * height)
        qml(view).forceLayout()
        previous, inserted, following = (self.row(key) for key in (keys[10], added.id, keys[11]))
        self.assertAlmostEqual(previous.y() + previous.height(), inserted.y())
        self.assertAlmostEqual(inserted.y() + inserted.height(), following.y())

    def test_switching_sections_preserves_selection_and_scroll_position(self):
        keys = self.add_images(24)
        view = self.tree_view()
        qml(view).forceLayout()
        view.setProperty("currentIndex", len(keys) - 1)
        qml(view).positionViewAtEnd()
        qml(view).forceLayout()
        offset = view.property("contentY")
        self.assertGreater(offset, 0)

        self.open_section("library")
        self.open_section("playlists")
        self.assertTrue(view.isVisible())
        self.assertEqual(view.property("currentItem").property("entry")["key"], keys[-1])
        self.assertAlmostEqual(view.property("contentY"), offset)

    def test_group_removal_defaults_to_removing_contents_even_after_cancel(self):
        group = self.create("section", "", "Group")
        self.assertTrue(self.store.addFiles([self.image], group, ""))
        wait_for_signal(self.store.saved)
        view = self.tree_view()
        for confirm in (False, True):
            view.forceActiveFocus(Qt.FocusReason.TabFocusReason)
            self.key(Qt.Key.Key_Home)
            self.key(Qt.Key.Key_Delete)
            keep = next(
                i
                for i in self.visual_items(self.window.contentItem())
                if i.isVisible() and hasattr(i, "checkStateChanged")
            )
            self.assertFalse(keep.property("checked"))
            if confirm:
                tree = next(i for i in self.visual_items(self.workspace) if hasattr(i, "chooseFiles"))
                dialog = next(
                    i
                    for i in tree.findChildren(QObject)
                    if i.property("visible") and hasattr(i, "accept") and i.property("title")
                )
                qml(dialog).accept()
                wait_for_signal(self.store.saved)
            else:
                qml(keep).click()
                self.assertTrue(keep.property("checked"))
                self.key(Qt.Key.Key_Escape)
                self.assertIn(group, self.store.tree.by_id)
        self.assertFalse(self.store.tree.nodes)

    def test_move_command_animates_the_occurrence_and_its_displaced_sibling(self):
        first, second = self.add_images(2)
        self.window.setOpacity(0)
        self.window.show()
        start = self.point(first)
        other = self.point(second)
        self.store.move(first, "", 1)
        wait_for_signal(self.store.saved)
        self.assertEqual(self.store.tree.children[""], [second, first])
        self.assertGreater(self.row(first).y(), self.row(second).y())
        view = self.tree_view()
        if view.property("animate"):
            self.assertLess(self.point(first).y(), self.point(second).y())
        else:
            self.assertEqual((self.point(second), self.point(first)), (start, other))

    def test_move_into_an_empty_group_animates_depth_even_at_the_same_index(self):
        group = self.create("section", "", "Group")
        (media,) = self.add_images()
        start = self.point(media)
        self.window.setOpacity(0)
        self.window.show()
        self.store.move(media, group, 0)
        wait_for_signal(self.store.saved)
        view = self.tree_view()
        row = self.row(media)
        self.assertEqual(row.property("index"), 1)
        self.assertEqual(row.property("level"), 1)
        self.assertFalse(self.row(group).property("entry")["empty"])
        if view.property("animate"):
            self.assertLess(self.point(media).x(), start.x() + row.property("indent"))
            self.assertGreater(row.property("offsetY"), 0)
            while row.property("levelOffset"):
                wait_for_signal(qml(row).levelOffsetChanged)
        self.assertEqual(self.point(media).x(), start.x() + row.property("indent"))
        self.assertEqual(row.property("offsetY"), 0)

    def test_top_edge_of_next_section_accepts_root_media_even_far_from_left_edge(self):
        first = self.create("section", "", "A")
        last = self.create("section", "", "B")
        (media,) = self.add_images()
        end = self.row(last).mapToScene(QPointF(300, 6)).toPoint()
        mouse = Qt.MouseButton.LeftButton
        no = Qt.KeyboardModifier.NoModifier
        QTest.mousePress(self.window, mouse, no, self.point(media))
        QTest.mouseMove(self.window, end)
        QTest.mouseRelease(self.window, mouse, no, end)
        wait_for_signal(self.store.saved)
        self.assertEqual(self.store.tree.children[""], [first, media, last])

    def test_media_over_the_next_header_stays_at_root_as_the_preview_moves(self):
        first = self.create("section", "", "A")
        last = self.create("section", "", "B")
        self.create("subsection", last, "Child")
        (media,) = self.add_images()
        mouse = Qt.MouseButton.LeftButton
        no = Qt.KeyboardModifier.NoModifier
        title = self.point(last, 16)
        QTest.mousePress(self.window, mouse, no, self.point(media))
        QTest.mouseMove(self.window, title)
        # The gap now occupies the original header. Cross its width before releasing.
        end = title + QPoint(250, 2)
        QTest.mouseMove(self.window, end)
        QTest.mouseRelease(self.window, mouse, no, end)
        wait_for_signal(self.store.saved)
        self.assertEqual(self.store.tree.children[""], [first, media, last])

    def test_dragging_up_across_root_media_never_previews_inside_the_previous_section(self):
        group = self.create("section", "", "A")
        child, upper, lower = self.add_images(3)
        self.store.move(child, group, 0)
        wait_for_signal(self.store.saved)
        mouse = Qt.MouseButton.LeftButton
        no = Qt.KeyboardModifier.NoModifier
        end = self.point(upper, 160) - QPoint(0, 12)
        parents = []

        def record_preview():
            drag = self.rows.drag
            if drag and drag.target:
                parents.append(drag.target.slot.parent)

        self.rows.reflowFinished.connect(record_preview)
        try:
            QTest.mousePress(self.window, mouse, no, self.point(lower))
            QTest.mouseMove(self.window, end)
            # Cross the preview in both directions without leaving its vertical span.
            QTest.mouseMove(self.window, end - QPoint(156, 2))
            QTest.mouseMove(self.window, end)
            QTest.mouseRelease(self.window, mouse, no, end)
        finally:
            self.rows.reflowFinished.disconnect(record_preview)
        wait_for_signal(self.store.saved)
        self.assertEqual(set(parents), {""})
        self.assertEqual(self.store.tree.children[""], [group, lower, upper])
        self.assertEqual(self.store.tree.children[group], [child])

    def drop_external_image(self, start: QPointF, end: QPointF) -> None:
        mime = QMimeData()
        mime.setUrls([self.image])
        args = (Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        for event in (QDragEnterEvent(start, *args), QDragMoveEvent(end, *args), QDropEvent(end, *args)):
            self.app.sendEvent(self.window, event)
            self.assertTrue(event.isAccepted())
        wait_for_signal(self.store.saved)

    def test_external_media_over_a_section_title_precedes_the_section(self):
        first = self.create("section", "", "A")
        last = self.create("section", "", "B")
        title = QPointF(self.point(last, 320))
        self.drop_external_image(title, title)
        a, media, b = self.store.tree.children[""]
        self.assertEqual((a, b), (first, last))
        self.assertEqual(self.store.tree.by_id[media].kind, "media")

    def test_bottom_edge_leaves_the_previous_group_for_an_external_drop(self):
        a = self.create("section", "", "A")
        b = self.create("section", "", "B")
        center = QPointF(self.point(a, 300)) + QPointF(0, 62)
        edge = self.row(b).mapToScene(QPointF(300, -3))
        self.drop_external_image(center, edge)
        first, media, last = self.store.tree.children[""]
        self.assertEqual((first, last), (a, b))
        self.assertEqual(self.store.tree.by_id[media].kind, "media")

    def test_media_can_land_after_the_final_subsection_while_the_group_grows(self):
        section = self.create("section", "", "A")
        part = self.create("subsection", section, "Part")
        child, source = self.add_images(2)
        self.store.move(child, part, 0)
        wait_for_signal(self.store.saved)
        last = self.row(child)
        end = last.mapToScene(QPointF(300, last.height() - 18)).toPoint()
        start = self.point(source)
        self.window.setOpacity(0)
        self.window.show()
        mouse = Qt.MouseButton.LeftButton
        no = Qt.KeyboardModifier.NoModifier
        QTest.mousePress(self.window, mouse, no, start)
        QTest.mouseMove(self.window, end)
        view = self.tree_view()
        if view.property("animate"):
            surface = next(
                i
                for i in self.visual_items(view)
                if i.isVisible() and i.property("first") and i.property("last") and i.property("level") == 0
            )
            gap = next(i for i in self.visual_items(view) if (i.property("entry") or {}).get("gap"))
            # Hit testing already sees the new slot. The background is still growing into it.
            self.assertLess(
                surface.mapToScene(QPointF(0, surface.height())).y(),
                gap.mapToScene(QPointF(0, gap.height() / 2)).y(),
            )
        # Stay in the same target while the previous row sheds its outer padding.
        end -= QPoint(2, 2)
        QTest.mouseMove(self.window, end)
        QTest.mouseRelease(self.window, mouse, no, end)
        wait_for_signal(self.store.saved)
        self.assertEqual(self.store.tree.children[section], [part, source])
        self.assertEqual(self.store.tree.children[part], [child])

    def test_external_drop_can_leave_an_empty_subsection_without_leaving_its_section(self):
        section = self.create("section", "", "A")
        part = self.create("subsection", section, "Part")
        row = self.row(part)
        start = row.mapToScene(QPointF(250, row.height() - 47))
        end = row.mapToScene(QPointF(250, row.height() - 16))
        self.drop_external_image(start, end)
        first, media = self.store.tree.children[section]
        self.assertEqual(first, part)
        self.assertEqual(self.store.tree.by_id[media].kind, "media")
        self.assertFalse(self.store.tree.children[part])

    def test_fast_drop_past_empty_section_preserves_contiguous_layout(self):
        (media,) = self.add_images()
        group = self.create("section", "", "Group")
        view = self.tree_view()
        start = self.point(media)
        middle = self.point(group, 150) + QPoint(0, 60)
        self.window.setOpacity(0)
        self.window.show()
        mouse = Qt.MouseButton.LeftButton
        no = Qt.KeyboardModifier.NoModifier
        QTest.mousePress(self.window, mouse, no, start)
        QTest.mouseMove(self.window, middle)
        qml(view).forceLayout()
        header = self.row(group)
        gap = next(i for i in self.visual_items(view) if (i.property("entry") or {}).get("gap"))
        self.assertEqual(gap.y(), header.y() + header.height())
        if view.property("animate"):
            # The target is already inside the group while its indicator is still approaching.
            indicator = next(
                i
                for i in self.visual_items(self.workspace)
                if i.isVisible() and i.property("placeholder") is True
            )
            self.assertLess(indicator.mapToScene(QPointF()).y(), gap.mapToScene(QPointF()).y())
        end = middle + QPoint(0, 160)
        QTest.mouseMove(self.window, end)
        QTest.mouseRelease(self.window, mouse, no, end)
        wait_for_signal(self.store.saved)
        self.assertEqual(self.store.tree.children[""], [group, media])
        qml(view).forceLayout()
        header = self.row(group)
        self.assertEqual(self.row(media).y(), header.y() + header.height())

    def test_second_grab_follows_the_visible_handle_while_cards_settle(self):
        first, second = self.add_images(2)
        self.window.setOpacity(0)
        self.window.show()
        start = self.point(first)
        end = self.point(second) + QPoint(0, 15)
        mouse = Qt.MouseButton.LeftButton
        no = Qt.KeyboardModifier.NoModifier
        QTest.mousePress(self.window, mouse, no, start)
        QTest.mouseMove(self.window, end)
        QTest.mouseRelease(self.window, mouse, no, end)
        wait_for_signal(self.store.saved)
        self.assertEqual(self.store.tree.children[""], [second, first])
        handle = self.point(second)
        QTest.mousePress(self.window, mouse, no, handle)
        try:
            QTest.mouseMove(self.window, handle + QPoint(48, 0))
            self.assertEqual(self.rows.ghostEntry(0)["key"], second)
        finally:
            self.key(Qt.Key.Key_Escape)
            QTest.mouseRelease(self.window, mouse, no, handle)

    def add_audio(self, count: int = 1, *, with_image: bool = False) -> list[str]:
        sources = [audio_file(self.database.with_name(f"Áudio-{i}.wav")) for i in range(count)]
        if with_image:
            sources.append(self.image)
        with patch(
            "solin.features.media_tree.scanner.probe_media", return_value=MediaInfo("Audio", 1000, False)
        ):
            self.assertTrue(self.store.addFiles(sources, "", ""))
            wait_for_signal(self.store.saved)
        return [node.id for node in self.store.tree.nodes[-len(sources) :]]

    def test_groups_and_markers_do_not_instantiate_media_actions(self):
        section = self.create("section", "", "A")
        subgroup = self.create("subsection", section, "B")
        marker = self.create("marker", subgroup, "C")
        for key in (section, subgroup, marker):
            with self.subTest(key=key):
                glyphs = {i.property("glyph") for i in self.visual_items(self.row(key))}
                self.assertTrue(glyphs.isdisjoint({"play", "cloud-download"}))
                self.assertEqual("add" in glyphs, key != marker)

    def test_thumbnail_edits_are_private_until_play_and_scoped_to_the_occurrence(self):
        image = QImage(320, 180, QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.blue)
        self.assertTrue(image.save(self.image.toLocalFile()))
        with patch("solin.core.media.assets.service.read_artwork", return_value=image):
            first, other = self.add_images(2)
            row = self.row(first)
            thumb = next(i for i in self.visual_items(row) if i.property("canPan") is not None)
            while not thumb.property("loaded"):
                wait_for_signal(qml(thumb).loadedChanged)
            point = thumb.mapToScene(thumb.boundingRect().center()).toPoint()
            requests = self.observe_playback(direct=True)
            for _ in range(6):
                QTest.wheelEvent(
                    self.window, point, QPoint(0, 120), QPoint(), Qt.KeyboardModifier.ControlModifier
                )
            self.assertGreater(thumb.property("zoom"), 1)
            QTest.mousePress(self.window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point)
            QTest.mouseMove(self.window, point + QPoint(12, 5))
            end = point + QPoint(24, 7)
            QTest.mouseMove(self.window, end)
            QTest.mouseRelease(self.window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, end)
            self.assertFalse(requests)
            self.assertGreater(thumb.property("pan").x(), 0)
            player = require_type(self.profiles.session, ProfileSession).player
            self.click(self.point(first, 180))
            self.assertEqual(requests, [first])
            self.assertTrue(
                wait_until(player.trackChanged, lambda: player.property("current")["key"] == first)
            )
            self.assertTrue(
                wait_until(
                    player.editor.sourceChanged, lambda: not player.editor.property("source").isEmpty()
                )
            )
            self.assertEqual(player.editor.zoom, thumb.property("zoom"))
            self.assertAlmostEqual(
                player.editor.property("offset").x(), thumb.property("pan").x() / thumb.width()
            )
            self.assertTrue(wait_until(self.store.saved, lambda: not self.store.saving))
            self.assertEqual(self.store.tree.by_id[first].framing, player.editor.applied)
            self.assertEqual(self.store.tree.by_id[other].framing, ImageTransform())
            reset = next(i for i in self.visual_items(thumb) if i.property("glyph") == "reset")
            self.click(reset.mapToScene(reset.boundingRect().center()).toPoint())
            self.assertEqual(requests, [first])
            self.assertTrue(wait_until(self.store.saved, lambda: not self.store.saving))
            self.assertEqual(self.store.tree.by_id[first].framing, ImageTransform())
            self.assertGreater(player.editor.property("zoom"), 1)

    def test_pan_keeps_its_cursor_and_blocks_hover_outside_the_thumbnail_until_release(self):
        image = QImage(320, 180, QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.blue)
        self.window.setOpacity(0)
        self.window.show()
        with patch("solin.core.media.assets.service.read_artwork", return_value=image):
            keys = self.add_images(20)
            view = self.tree_view()
            thumb = next(i for i in self.visual_items(self.row(keys[4])) if i.property("canPan") is not None)
            while not thumb.property("loaded"):
                wait_for_signal(qml(thumb).loadedChanged)
            point = thumb.mapToScene(thumb.boundingRect().center()).toPoint()
            origin = view.property("contentY")
            self.assertGreater(view.property("contentHeight"), view.height())
            QTest.mouseMove(self.window, point)
            QTest.wheelEvent(
                self.window, point, QPoint(0, 120), QPoint(), Qt.KeyboardModifier.ControlModifier
            )
            play = next(i for i in self.visual_items(self.row(keys[1])) if i.property("glyph") == "play")
            play.setProperty("hoverEnabled", True)
            outside = play.mapToScene(play.boundingRect().center()).toPoint()
            button, no = Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
            self.assertEqual(self.window.cursor().shape(), Qt.CursorShape.OpenHandCursor)
            QTest.mousePress(self.window, button, no, point)
            try:
                self.assertEqual(self.window.cursor().shape(), Qt.CursorShape.ClosedHandCursor)
                # Cross the pan threshold first, then the list's vertical drag threshold.
                for distance in (6, 8, 12, 16, 24, 48):
                    QTest.mouseMove(self.window, point - QPoint(0, distance))
                self.assertLess(thumb.property("pan").y(), 0)
                self.assertEqual(view.property("contentY"), origin)
                self.assertFalse(view.property("dragging"))
                QTest.mouseMove(self.window, outside)
                # Qt Quick updates hover on a frame even with an exclusive grab.
                self.window.update()
                wait_for_signal(self.window.afterAnimating)
                self.assertFalse(play.property("hovered"))
                self.assertEqual(self.window.cursor().shape(), Qt.CursorShape.ClosedHandCursor)
                self.assertGreater(thumb.property("pan").x(), 0)
            finally:
                QTest.mouseRelease(self.window, button, no, outside)
            QTest.mouseMove(self.window, outside + QPoint(1, 0))
            self.assertTrue(play.property("hovered"))
            self.assertNotEqual(self.window.cursor().shape(), Qt.CursorShape.ClosedHandCursor)

    def test_thumbnail_shortcuts_do_not_move_focus_to_play(self):
        image = QImage(180, 180, QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.green)
        with patch("solin.core.media.assets.service.read_artwork", return_value=image):
            (key,) = self.add_images()
            row = self.row(key)
            thumb = next(i for i in self.visual_items(row) if i.property("canPan") is not None)
            while not thumb.property("loaded"):
                wait_for_signal(qml(thumb).loadedChanged)
            row.forceActiveFocus(Qt.FocusReason.TabFocusReason)
            ctrl = Qt.KeyboardModifier.ControlModifier
            self.key(Qt.Key.Key_Plus, ctrl)
            self.assertIs(self.key(Qt.Key.Key_Right, ctrl), row)
            # A square still at low zoom can only pan vertically in a wide frame.
            self.assertEqual(thumb.property("pan").x(), 0)
            self.assertIs(self.key(Qt.Key.Key_Down, ctrl), row)
            self.assertGreater(thumb.property("pan").y(), 0)
            self.key(Qt.Key.Key_0, ctrl)
            self.assertEqual(thumb.property("zoom"), 1)
            wait_for_signal(self.store.saved)
            self.assertEqual(self.key(Qt.Key.Key_Right).property("glyph"), "play")

    def test_direct_image_play_accepts_pointer_and_keyboard_only_while_available(self):
        (image,) = self.add_images()
        requests = self.observe_playback(direct=True)
        self.click(self.point(image, 180))
        self.key(Qt.Key.Key_Return)
        self.assertEqual(requests, [image, image])
        self.rows.check_paths({self.store.tree.by_id[image].path})
        self.key(Qt.Key.Key_Space)
        self.click(self.point(image, 180))
        self.assertEqual(requests, [image, image])

    def observe_playback(self, *, direct: bool = False) -> list[str]:
        tree = next(
            i
            for i in self.visual_items(self.workspace)
            if i.isVisible()
            and i.property("playbackProtection") is not None
            and i.property("store") is self.store
        )
        if direct:
            tree.setProperty("playbackProtection", False)
        requests: list[str] = []
        qml(tree).playRequested.connect(lambda key: requests.append(key))
        return requests

    def test_unsupported_step_is_excluded_from_the_player_queue(self):
        session = require_type(self.profiles.session, ProfileSession)
        step = Node("cue", "media", "Step")
        clip = Node("clip", "media", "Photo", path=self.image.toLocalFile(), media_type="image")
        with closing(ProfileRepository(self.database)) as repo:
            revision = repo.tree(TreeCommand(session.profile_id, self.store.context)).revision
            repo.tree(TreeCommand(session.profile_id, self.store.context, revision, nodes=(step, clip)))
        self.store.refresh()
        wait_for_signal(self.store.stateChanged)
        self.assertEqual(self.store.tree.nodes, (step, clip))
        with patch.object(session.player, "request") as request:
            session.playFrom(self.store, step.id)
            request.assert_not_called()
        session.playFrom(self.store, clip.id)
        wait_for_signal(session.player.trackChanged)
        self.assertEqual(session.player.count, 1)
        self.assertEqual(session.player.property("current")["key"], clip.id)

    def test_queue_captures_known_missing_paths_at_the_time_of_selection(self):
        self.add_audio(with_image=True)
        session = require_type(self.profiles.session, ProfileSession)
        available, missing = self.store.tree.nodes
        self.rows.check_paths({missing.path})
        session.playFrom(self.store, available.id)
        self.rows.check_paths(set())
        wait_for_signal(session.player.trackChanged)
        self.assertEqual(session.player.count, 1)
        self.assertEqual(session.player.property("current")["key"], available.id)
        session.playFrom(self.store, missing.id)
        wait_for_signal(session.player.trackChanged)
        self.assertEqual(session.player.count, 2)
        self.assertEqual(session.player.index, 1)
        self.assertEqual(session.player.property("current")["mediaType"], "image")

    def test_queue_keeps_folded_occurrences_and_survives_tree_edits(self):
        group = self.create("section", "", "Group")
        first, middle, last, image = self.add_audio(3, with_image=True)
        self.store.move(first, group, 0)
        wait_for_signal(self.store.saved)
        self.store.toggle(group)
        wait_for_signal(self.store.saved)
        play = next(i for i in self.visual_items(self.row(middle)) if i.property("glyph") == "play")
        qml(play).click()
        session = require_type(self.profiles.session, ProfileSession)
        player = session.player
        wait_for_signal(player.trackChanged)
        self.assertEqual(player.count, 4)
        self.assertEqual(player.index, 1)
        self.assertEqual(player.property("current")["key"], middle)
        self.store.remove(first, False)
        wait_for_signal(self.store.saved)
        self.store.saveName(last, "media", "", "Renamed", "")
        wait_for_signal(self.store.saved)
        player.skip(-1)
        self.assertEqual(player.property("current")["key"], first)
        player.skip(2)
        self.assertEqual(player.property("current")["key"], last)
        self.assertNotEqual(player.property("current")["title"], "Renamed")
        session.playFrom(self.store, first)
        self.assertEqual(player.index, 2)
        player.skip(1)
        self.assertEqual(player.property("current")["key"], image)
        session.playFrom(self.store, middle)
        wait_for_signal(player.trackChanged)
        self.assertEqual(player.count, 3)
        self.assertEqual(player.index, 0)

    def test_protected_play_requires_the_explicit_button_on_the_selected_media(self):
        first, second = self.add_audio(with_image=True)
        requests = self.observe_playback()
        self.click(self.point(first, 180))
        self.click(self.point(second, 70))
        self.assertFalse(requests)
        play = self.key(Qt.Key.Key_Tab)
        self.assertEqual(play.property("glyph"), "play")
        self.key(Qt.Key.Key_Return)
        self.assertEqual(requests, [second])
        self.click(self.point(second, 180))
        self.assertFalse(play.hasActiveFocus())
        center = play.mapToScene(QPointF(play.width() / 2, play.height() / 2)).toPoint()
        self.click(center)
        self.assertEqual(requests, [second, second])
        self.rows.check_paths({self.store.tree.by_id[second].path})
        self.assertFalse(play.isEnabled())
        self.click(center)
        self.assertEqual(requests, [second, second])

    def test_keyboard_navigation_reaches_play_and_keeps_it_with_the_current_media(self):
        first, second = self.add_audio(with_image=True)
        requests = self.observe_playback()
        view = self.tree_view()
        view.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Home)
        self.assertEqual(self.key(Qt.Key.Key_Right).property("glyph"), "play")
        self.assertEqual(self.key(Qt.Key.Key_Down).property("glyph"), "play")
        self.assertFalse(requests)
        self.key(Qt.Key.Key_Space)
        self.assertEqual(requests, [second])
        self.assertEqual(self.key(Qt.Key.Key_Up).property("glyph"), "play")
        self.key(Qt.Key.Key_Return)
        self.assertEqual(requests, [second, first])
        self.assertEqual(self.key(Qt.Key.Key_Left), self.row(first))
        self.assertEqual(self.key(Qt.Key.Key_Tab).property("glyph"), "play")
        self.assertEqual(self.key(Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier), self.row(first))
        self.key(Qt.Key.Key_Down)
        self.assertEqual(self.key(Qt.Key.Key_Tab).property("glyph"), "play")
        self.key(Qt.Key.Key_Return)
        self.assertEqual(requests, [second, first, second])
        self.key(Qt.Key.Key_Tab)
        self.assertFalse(view.hasActiveFocus())

    def test_play_navigation_keeps_the_focused_button_in_the_viewport(self):
        media = self.add_audio(16)
        requests = self.observe_playback()
        view = self.tree_view()
        view.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Home)
        self.key(Qt.Key.Key_Right)
        for _ in media[1:]:
            self.key(Qt.Key.Key_Down)
        play = self.window.activeFocusItem()
        self.assertEqual(play.property("glyph"), "play")
        self.assertTrue(view.contains(play.mapToItem(view, QPointF(play.width() / 2, play.height() / 2))))
        self.key(Qt.Key.Key_Return)
        self.assertEqual(requests, [media[-1]])

    def test_play_focus_returns_to_the_row_at_group_boundaries(self):
        group = self.create("section", "", "Group")
        (media,) = self.add_audio()
        view = self.tree_view()
        view.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_End)
        self.assertEqual(self.key(Qt.Key.Key_Tab).property("glyph"), "play")
        self.assertEqual(self.key(Qt.Key.Key_Up), self.row(group))
        self.key(Qt.Key.Key_Tab)
        self.assertFalse(view.hasActiveFocus())
        self.rows.check_paths({self.store.tree.by_id[media].path})
        view.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_End)
        self.assertEqual(self.key(Qt.Key.Key_Right), self.row(media))
        self.key(Qt.Key.Key_Tab)
        self.assertFalse(view.hasActiveFocus())

    def test_touch_hold_and_right_click_do_not_activate_direct_play(self):
        (media,) = self.add_audio()
        requests = self.observe_playback(direct=True)
        point = self.point(media, 180)
        self.hold_for_popup(point)
        self.key(Qt.Key.Key_Escape)
        self.assertTrue(
            wait_until(
                qml(self.window).popupBlockingChanged, lambda: not self.window.property("popupBlocking")
            )
        )
        self.assertFalse(requests)
        touch = QTest.touchEvent(self.window, QTest.createTouchDevice(), False)
        touch.press(0, point, self.window).commit()
        touch.release(0, point, self.window).commit()
        self.assertEqual(requests, [media])
        QTest.mouseClick(self.window, Qt.MouseButton.RightButton, pos=point)
        self.assertTrue(self.window.property("popupBlocking"))
        self.assertEqual(requests, [media])

    def test_direct_play_keeps_the_menu_and_grip_independent(self):
        (media,) = self.add_audio()
        requests = self.observe_playback(direct=True)
        self.click(self.point(media))
        more = next(i for i in self.visual_items(self.row(media)) if i.property("glyph") == "more")
        self.click(more.mapToScene(QPointF(more.width() / 2, more.height() / 2)).toPoint())
        self.key(Qt.Key.Key_Escape)
        self.assertFalse(requests)
        self.click(self.point(media, 70))
        self.assertEqual(requests, [media])
        self.rows.check_paths({self.store.tree.by_id[media].path})
        self.click(self.point(media, 180))
        self.assertEqual(requests, [media])

    def test_focus_outline_follows_keyboard_navigation_and_not_mouse_selection(self):
        group = self.create("section", "", "Group")
        (media,) = self.add_images()
        view = self.tree_view()
        self.click(self.point(media, 180))
        self.assertTrue(view.hasActiveFocus())
        self.assertFalse(self.row(media).property("focused"))
        self.key(Qt.Key.Key_Up)
        self.assertEqual(view.property("focusedGroup"), group)
        self.key(Qt.Key.Key_Down)
        self.assertTrue(self.row(media).property("focused"))
        self.click(self.point(media))
        self.assertFalse(self.row(media).property("focused"))
        self.key(Qt.Key.Key_End)
        self.assertTrue(self.row(media).property("focused"))
        self.click(self.point(media, 180))
        self.assertFalse(self.row(media).property("focused"))
        self.click(self.point(group, 170))
        wait_for_signal(self.store.saved)
        self.assertFalse(view.property("focusedGroup"))
        self.click(QPoint(350, 520))
        view.forceActiveFocus(Qt.FocusReason.BacktabFocusReason)
        self.assertEqual(view.property("focusedGroup"), group)

    def test_delegate_focus_clears_on_blank_viewport_and_header(self):
        group = self.create("section", "", "Group")
        view = self.tree_view()
        for point in (QPoint(350, 520), QPoint(410, 60)):
            self.click(self.point(group, 160))
            if self.store.saving:
                wait_for_signal(self.store.saved)
            self.assertTrue(view.hasActiveFocus())
            self.click(point)
            self.assertFalse(view.hasActiveFocus())
            self.assertEqual(view.property("currentIndex"), 0)

    def test_lifting_a_branch_keeps_all_visible_rows_and_the_next_section_in_place(self):
        first = self.create("section", "", "A")
        child = self.create("subsection", first, "Child")
        marker = self.create("marker", child, "Marker")
        last = self.create("section", "", "B")
        self.assert_branch_preview(first, last, [first, child, marker])
        for key in (first, child):
            # A visible control can still be painted over by a restored opaque band.
            # Follow the topmost hit path, independent of the number of layout wrappers.
            center = QPointF(self.point(key))
            path = [self.row(key)]
            while path[-1].property("glyph") != "grip":
                local = path[-1].mapFromScene(center)
                path.append(require_type(path[-1].childAt(local.x(), local.y()), QQuickItem))

        # The last subsection still owns the same padding after its children disappear.
        height = self.row(child).height()
        self.click(self.point(child, 160))
        wait_for_signal(self.store.saved)
        self.assertTrue(self.store.tree.by_id[child].collapsed)
        self.assertEqual(self.row(child).height(), height)
        self.assert_branch_preview(first, last, [first, child])

    def assert_branch_preview(self, first: str, last: str, expected: list[str]) -> None:
        start = self.point(first)
        below = self.point(last)
        view = self.tree_view()
        height = view.property("contentHeight")
        mouse = Qt.MouseButton.LeftButton
        no = Qt.KeyboardModifier.NoModifier
        QTest.mousePress(self.window, mouse, no, start)
        try:
            QTest.mouseMove(self.window, start + QPoint(32, 0))
            self.assertIsNotNone(self.rows.drag)
            qml(view).forceLayout()
            self.assertEqual(view.property("contentHeight"), height)
            self.assertEqual(self.point(last), below)
            preview = [
                i
                for i in self.visual_items(self.workspace)
                if i.isVisible() and i.property("entry") and i.property("preview")
            ]
            preview.sort(key=lambda item: item.y())
            self.assertEqual([i.property("entry")["key"] for i in preview], expected)
            self.assertEqual(sum(i.height() for i in preview), below.y() - start.y())
        finally:
            self.key(Qt.Key.Key_Escape)
            QTest.mouseRelease(self.window, mouse, no, start)

    def test_grip_cursor_covers_the_icon_and_closes_before_reordering(self):
        section = self.create("section", "", "Group")
        media = self.add_images()[0]
        for key in (section, media):
            center = self.point(key)
            for point in (center, center + QPoint(0, 20)):
                QTest.mouseMove(self.window, point)
                self.assertEqual(self.window.cursor().shape(), Qt.CursorShape.OpenHandCursor)
                QTest.mousePress(self.window, Qt.MouseButton.LeftButton, pos=point)
                try:
                    self.assertEqual(self.window.cursor().shape(), Qt.CursorShape.ClosedHandCursor)
                    self.assertIsNone(self.rows.drag)
                finally:
                    QTest.mouseRelease(self.window, Qt.MouseButton.LeftButton, pos=point)
                self.assertEqual(self.window.cursor().shape(), Qt.CursorShape.OpenHandCursor)
        self.assertFalse(self.store.saving)

    def test_grip_owns_drag_until_escape_or_commit_even_after_source_disappears(self):
        a = self.create("section", "", "A")
        part = self.create("subsection", a, "Part")
        b = self.create("section", "", "B")
        mouse = Qt.MouseButton.LeftButton
        no = Qt.KeyboardModifier.NoModifier
        start, end = self.point(part), self.point(b, 180)
        QTest.mousePress(self.window, mouse, no, start)
        QTest.mouseMove(self.window, end)
        self.assertIsNotNone(self.rows.drag)
        self.key(Qt.Key.Key_Escape)
        QTest.mouseRelease(self.window, mouse, no, end)
        self.assertFalse(self.store.saving)
        self.assertIsNone(self.rows.drag)
        self.assertEqual(self.store.tree.by_id[part].parent, a)
        start = self.point(part)
        QTest.mousePress(self.window, mouse, no, start)
        QTest.mouseMove(self.window, end)
        QTest.mouseRelease(self.window, mouse, no, end)
        self.assertTrue(self.store.saving)
        wait_for_signal(self.store.saved)
        self.assertEqual(self.store.tree.by_id[part].parent, b)
        self.assertIsNone(self.rows.drag)

    def test_returning_to_the_placeholder_after_overshooting_recovers_the_drop(self):
        a = self.create("section", "", "A")
        part = self.create("subsection", a, "Part")
        self.create("marker", part, "Hidden")
        self.store.toggle(part)
        wait_for_signal(self.store.saved)
        b = self.create("section", "", "B")
        start, end = self.point(part), self.point(b, 170)
        mouse = Qt.MouseButton.LeftButton
        no = Qt.KeyboardModifier.NoModifier
        QTest.mousePress(self.window, mouse, no, start)
        QTest.mouseMove(self.window, end)
        try:
            self.assertEqual(self.rows.ghostEntry(0)["key"], part)
            self.assertFalse(self.rows.ghostEntry(1))
            QTest.mouseMove(self.window, QPoint(end.x(), 520))
            view = self.tree_view()
            qml(view).forceLayout()
            gap = next(i for i in self.visual_items(view) if (i.property("entry") or {}).get("gap"))
            end.setY(gap.mapToScene(QPointF(0, gap.height() / 2)).toPoint().y())
            QTest.mouseMove(self.window, end)
        finally:
            QTest.mouseRelease(self.window, mouse, no, end)
        self.assertTrue(self.store.saving)
        wait_for_signal(self.store.saved)
        self.assertEqual(self.store.tree.by_id[part].parent, b)
        self.assertTrue(self.store.tree.by_id[part].collapsed)

    def test_empty_group_reserves_a_slot_and_handles_follow_the_hierarchy(self):
        a = self.create("section", "", "A")
        child = self.create("subsection", a, "Child")
        b = self.create("section", "", "B")
        below = self.point(b)
        self.assertEqual(self.point(a).x(), self.point(b).x())
        self.assertGreater(self.point(child).x(), self.point(a).x())
        self.store.toggle(child)
        wait_for_signal(self.store.saved)
        self.assertLess(self.point(b).y(), below.y())

    def test_small_pointer_motion_inside_an_empty_slot_keeps_the_destination(self):
        (media,) = self.add_images()
        group = self.create("section", "", "Group")
        start = self.point(media)
        end = self.point(group, 150) + QPoint(0, 62)
        mouse = Qt.MouseButton.LeftButton
        no = Qt.KeyboardModifier.NoModifier
        QTest.mousePress(self.window, mouse, no, start)
        QTest.mouseMove(self.window, end)
        view = self.tree_view()
        qml(view).forceLayout()
        end += QPoint(1, 2)
        QTest.mouseMove(self.window, end)
        QTest.mouseRelease(self.window, mouse, no, end)
        wait_for_signal(self.store.saved)
        self.assertEqual(self.store.tree.by_id[media].parent, group)

    def test_external_batch_drops_into_section_and_survives_session_switch(self):
        key = self.create("section", "", "A")
        point = QPointF(self.point(key, 150)) + QPointF(0, 62)
        mime = QMimeData()
        mime.setUrls(self.image_files(2))
        args = (Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        for event_type in (QDragEnterEvent, QDragMoveEvent, QDropEvent):
            event = event_type(point, *args)
            self.app.sendEvent(self.window, event)
            self.assertTrue(event.isAccepted())
        wait_for_signal(self.store.saved)
        expected = self.store.tree.nodes
        self.assertEqual(len(self.store.tree.children[key]), 2)
        page = next(i for i in self.visual_items(self.workspace) if i.isVisible() and i.property("subtitle"))
        qml(self.workspace).languageChosen.emit("en_US")
        summary = page.property("subtitle")
        self.assertTrue(summary)
        qml(self.workspace).languageChosen.emit("pt_BR")
        self.assertNotEqual(summary, page.property("subtitle"))
        profile = self.profiles.property("activeId")
        context = self.store.context
        self.profiles.leave()
        self.wait_for_profiles()
        self.profiles.activate(profile)
        self.wait_for_profiles()
        tree = open_playlist(self, context)
        self.assertEqual(tree.tree.nodes, expected)

    def test_keyboard_navigation_and_body_drag_do_not_reorder(self):
        group = self.create("section", "", "Group")
        child = self.create("subsection", group, "Child")
        first, second = self.point(group, 130), self.point(child, 130)
        mouse = Qt.MouseButton.LeftButton
        no = Qt.KeyboardModifier.NoModifier
        QTest.mousePress(self.window, mouse, no, first)
        QTest.mouseMove(self.window, second)
        self.assertIsNone(self.rows.drag)
        QTest.mouseRelease(self.window, mouse, no, second)
        view = self.tree_view()
        view.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Home)
        self.key(Qt.Key.Key_Right)
        self.assertEqual(view.property("currentIndex"), 1)
        self.key(Qt.Key.Key_Left)
        self.assertTrue(self.store.saving)
        wait_for_signal(self.store.saved)
        self.key(Qt.Key.Key_Left)
        self.assertEqual(view.property("currentIndex"), 0)
        self.key(Qt.Key.Key_Left)
        wait_for_signal(self.store.saved)
        self.assertEqual(self.rows.rowCount(), 1)
        self.key(Qt.Key.Key_Right)
        wait_for_signal(self.store.saved)
        self.assertEqual(self.rows.rowCount(), 2)
