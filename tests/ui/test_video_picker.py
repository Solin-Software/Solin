"""Video selection with a private profile and deterministic provider replies."""

from threading import Event
from unittest.mock import patch

from PySide6.QtCore import QPointF, Qt
from PySide6.QtQuick import QQuickItem

from solin.core.jw import videos
from solin.features.profiles.session import ProfileSession
from tests.support.jw_videos import Provider, media
from tests.support.playback import simulate_playback
from tests.support.qml import qml, require_type
from tests.support.signals import wait_until
from tests.support.window_case import ShellCase


class VideoPickerTests(ShellCase):
    def setUp(self):
        simulate_playback(self)
        # Family videos alternate with the others and also include the newest one.
        self.provider = Provider(
            {
                "VODStudio": [media(2 * n) for n in range(1, 41)],
                "VODFamily": [media(2 * n + 1) for n in range(1, 42)],
            }
        )
        self.held = Event()
        self.held.set()
        self.addCleanup(self.held.set)
        self.enterContext(patch.object(videos, "read_json", side_effect=self.reply))
        super().setUp()
        session = require_type(self.workspace.property("session"), ProfileSession)
        self.picker = qml(session.property("videoPicker"))
        self.ingest = qml(session.property("ingest"))
        playlists = qml(session.property("playlists"))
        playlists.create("Videos", ())
        self.assertTrue(wait_until(playlists.opened, lambda: playlists.current is not None))
        self.tree = playlists.current
        self.assertTrue(wait_until(self.tree.stateChanged, lambda: self.tree.ready))

    def reply(self, url: str) -> dict:
        if "VODFamily" in url:
            self.held.wait(5)
        return self.provider(url)

    def polish(self):
        self.app.processEvents()
        self.engine.incubationController().incubateFor(1000)
        for item in self.visual_items(self.window.contentItem()):
            item.ensurePolished()

    def item(self, name: str) -> QQuickItem:
        return next(
            i
            for i in self.visual_items(self.window.contentItem())
            if i.objectName() == name and i.isVisible()
        )

    def open(self, count: int):
        self.ingest.videos(self.tree)
        self.assertTrue(wait_until(self.picker.changed, lambda: self.picker.count == count))
        # The search receives focus only when the opening transition ends.
        search = self.item("videoSearch")
        self.assertTrue(wait_until(search.activeFocusChanged, search.hasActiveFocus))
        self.polish()

    def finish(self):
        self.held.set()
        self.assertTrue(wait_until(self.picker.changed, lambda: not self.picker.refreshing))
        self.polish()

    def cards(self) -> dict[str, float]:
        """Visible titles and their vertical position inside the grid."""
        grid = self.item("videoGrid")
        return {
            card.property("videoTitle"): card.mapToItem(grid, QPointF()).y()
            for card in self.visual_items(grid)
            if card.property("videoKey") and card.isVisible() and not card.property("pooled")
        }

    def test_first_page_follows_newer_videos_until_the_user_scrolls_away(self):
        self.held.clear()
        self.open(40)
        self.assertTrue(self.item("videoProgress").isVisible())
        self.assertIn("Video 80", self.cards())
        self.finish()
        self.assertEqual(self.picker.count, 81)
        self.assertEqual(self.cards()["Video 83"], 0)
        self.assertTrue(self.item("videoGrid").property("atYBeginning"))

    def test_arriving_videos_do_not_move_the_row_being_read(self):
        self.held.clear()
        self.open(40)
        grid = self.item("videoGrid")
        # A partly hidden row keeps the same fraction visible.
        grid.setProperty("contentY", 3 * grid.property("cellHeight") + 30)
        self.polish()
        top = min(self.cards().values(), key=lambda y: abs(y + 30))
        (first, *_) = sorted((t for t, y in self.cards().items() if y == top), reverse=True)
        self.finish()
        self.assertEqual(self.picker.count, 81)
        self.assertAlmostEqual(self.cards()[first], top)
        self.assertFalse(grid.property("atYBeginning"))

    def focus_row(self, row: int) -> str:
        self.held.clear()
        self.open(40)
        self.item("videoSearch").forceActiveFocus(Qt.FocusReason.TabFocusReason)
        card = self.key(Qt.Key.Key_Down)
        for _ in range(row):
            card = self.key(Qt.Key.Key_Down)
        self.polish()
        return card.property("videoTitle")

    def assert_focused(self, title: str):
        focused = require_type(self.window.activeFocusItem(), QQuickItem)
        self.assertEqual(focused.property("videoTitle"), title)

    def test_arriving_videos_do_not_move_the_focused_card(self):
        title = self.focus_row(1)
        before = self.cards()[title]
        self.finish()
        self.assertAlmostEqual(self.cards()[title], before)
        self.assert_focused(title)

    def test_videos_arriving_during_keyboard_scrolling_keep_the_focused_card_visible(self):
        title = self.focus_row(6)
        self.finish()
        grid = self.item("videoGrid")
        top = self.cards()[title]
        self.assertGreaterEqual(round(top), 0)
        self.assertLessEqual(round(top + grid.property("cellHeight")), round(grid.height()))
        self.assert_focused(title)

    def test_keyboard_searches_and_adds_the_highlighted_video_once(self):
        self.open(81)
        search = self.item("videoSearch")
        search.setProperty("text", "video 8")
        self.polish()
        # Newest first: 83, 81, 80, 78, 68 and so on
        self.assertEqual(self.picker.count, 11)
        search.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Down)
        card = self.key(Qt.Key.Key_Right)
        self.assertTrue(card.property("outlined"))
        self.assertEqual(card.property("videoTitle"), "Video 81")
        self.key(Qt.Key.Key_Return)
        self.assertTrue(
            wait_until(self.tree.stateChanged, lambda: bool(self.tree.tree.nodes) and self.tree.ready)
        )
        (node,) = self.tree.tree.nodes
        self.assertEqual((node.title, node.media_type), ("Video 81", "video"))
        self.assertFalse(self.ingest.busy)

    def test_cancel_releases_the_request_and_the_next_opening_starts_clean(self):
        self.open(81)
        self.item("videoSearch").setProperty("text", "no such title")
        self.polish()
        self.assertTrue(self.item("videoMessage").isVisible())
        self.assertFalse(any(self.cards()))
        self.key(Qt.Key.Key_Escape)
        self.assertEqual(self.item("videoSearch").property("text"), "")
        self.assertTrue(self.ingest.busy)
        self.key(Qt.Key.Key_Escape)
        self.assertTrue(wait_until(self.ingest.changed, lambda: not self.ingest.busy))
        self.provider.requested()
        self.open(81)
        self.assertEqual(self.item("videoSearch").property("text"), "")
        self.assertFalse(self.provider.requested())
        self.assertFalse(self.tree.tree.nodes)

    def test_unavailable_catalog_offers_a_retry_in_place(self):
        self.provider.failing = {"VideoOnDemand", "LatestVideos"}
        self.ingest.videos(self.tree)
        self.assertTrue(self.item("videoGrid").property("loading"))
        self.finish()
        self.assertFalse(self.item("videoGrid").property("loading"))
        self.provider.failing = set()
        qml(self.item("retryVideos")).click()
        self.finish()
        self.assertEqual(self.picker.count, 81)
        with self.assertRaises(StopIteration):
            self.item("retryVideos")

    def test_category_choice_filters_and_survives_a_refresh(self):
        self.open(81)
        box = self.item("videoCategory")
        self.assertEqual(box.property("count"), 3)
        box.setProperty("currentIndex", 2)
        qml(box).activated.emit(2)
        self.polish()
        self.assertEqual((self.picker.section, self.picker.count), ("VODFamily", 41))
        qml(self.item("refreshVideos")).click()
        self.finish()
        self.assertEqual((box.property("currentIndex"), self.picker.count), (2, 41))
