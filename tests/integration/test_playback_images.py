"""Generated stills use the normal player lifecycle without retaining a rendered queue."""

from threading import Event, get_ident
from unittest import TestCase

from PySide6.QtCore import QObject, QSize, QUrl
from PySide6.QtGui import QGuiApplication, QImage
from PySide6.QtTest import QSignalSpy

from solin.core.media.assets.service import MediaAssetService
from solin.features.playback.presenter import Playback
from solin.features.profiles.model import ProfileData
from solin.features.profiles.preferences import Preferences
from tests.support.playback import Transport, simulate_playback, start_playback
from tests.support.qml import require_type
from tests.support.qt import owned
from tests.support.signals import wait_for_signal, wait_until


def frame(index: int) -> QImage:
    image = QImage(320, 180, QImage.Format.Format_RGB32)
    image.fill(0xFF000000 | index)
    return image


class Pages:
    def __init__(self, count: int, *, block: int = -1):
        self.count = count
        self.block = block
        self.started = Event()
        self.release = Event()
        self.calls: list[int] = []
        self.workers: set[int] = set()

    def title(self, index: int) -> str:
        return f"Page {index + 1}"

    def render(self, index: int) -> QImage:
        self.workers.add(get_ident())
        self.calls.append(index)
        if index == self.block:
            self.started.set()
            self.release.wait(5)
        return frame(index)


class PlaybackImagesTests(TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self) -> None:
        simulate_playback(self)
        owner = owned(self, QObject())
        self.assets = MediaAssetService(None)
        self.addCleanup(self.assets.shutdown)
        self.player = Playback(Preferences(ProfileData(), owner), owner, self.assets)
        self.addCleanup(self.player.wait_for_shutdown)
        self.engine = require_type(self.player.engine, Transport)
        self.frames = QSignalSpy(self.engine.frameSubmitted)
        self.rows = self.player.property("rows")
        self.role = next(role for role, name in self.rows.roleNames().items() if name == b"track")

    def thumbnail(self, row: int) -> QUrl:
        return self.rows.data(self.rows.index(row), self.role)["thumbnail"]

    def select_during_thumbnail(self, *, fail_thumbnail: bool = False) -> tuple[Event, Event]:
        thumbnail_started, release_thumbnail = Event(), Event()
        frame_started, release_frame = Event(), Event()
        self.addCleanup(release_thumbnail.set)
        self.addCleanup(release_frame.set)

        class ControlledPages(Pages):
            def render(self, index: int) -> QImage:
                if index != 1:
                    return frame(index)
                # Selection waits for the list request to enter render() first.
                if not thumbnail_started.is_set():
                    thumbnail_started.set()
                    release_thumbnail.wait()
                    if fail_thumbnail:
                        raise ValueError
                else:
                    frame_started.set()
                    release_frame.wait()
                return frame(index)

        self.player.request_images(ControlledPages(3), 0)
        wait_for_signal(self.engine.frameSubmitted)
        self.assertTrue(self.thumbnail(1).isEmpty())
        self.assertTrue(thumbnail_started.wait(5))
        self.player.skip(1)
        self.assertTrue(frame_started.wait(5))
        return release_thumbnail, release_frame

    def test_thumbnail_completed_while_current_survives_skip_before_full_frame(self):
        thumbnail, full = self.select_during_thumbnail()
        changed = QSignalSpy(self.rows.dataChanged)
        thumbnail.set()
        wait_for_signal(self.rows.tasks.idle)
        self.player.skip(1)
        full.set()
        wait_for_signal(self.engine.frameSubmitted)
        self.assertEqual(self.frames.at(1)[1], frame(2))
        self.assertIn(1, [changed.at(i)[0].row() for i in range(changed.count())])
        url = self.thumbnail(1)
        self.assertFalse(url.isEmpty())
        self.assertEqual(self.assets.request(url).result(timeout=5).pixel(0, 0), frame(1).pixel(0, 0))

    def test_late_thumbnail_cannot_replace_artwork_from_the_full_frame_after_skip(self):
        for fail in (False, True):
            with self.subTest(fail_thumbnail=fail):
                thumbnail, full = self.select_during_thumbnail(fail_thumbnail=fail)
                full.set()
                wait_for_signal(self.engine.frameSubmitted)
                original = self.thumbnail(1)
                self.assertFalse(original.isEmpty())
                self.player.skip(1)
                wait_for_signal(self.engine.frameSubmitted)
                thumbnail.set()
                wait_for_signal(self.rows.tasks.idle)
                self.assertEqual(self.thumbnail(1), original)
                self.assertFalse(self.assets.request(original).result(timeout=5).isNull())

    def test_full_order_and_navigation_render_only_the_selected_pages(self):
        pages = Pages(1000)
        self.player.request_images(pages, 997)
        wait_for_signal(self.engine.frameSubmitted)
        self.assertEqual(self.player.count, pages.count)
        self.assertEqual(self.player.index, 997)
        self.assertEqual(self.player.property("current")["title"], pages.title(997))
        self.assertTrue(self.player.isImage)
        self.assertFalse(self.player.timed)
        self.assertEqual(self.rows.data(self.rows.index(0)), pages.title(0))
        self.assertEqual(self.frames.at(0)[1], frame(997))
        self.assertEqual(pages.calls, [997])
        self.player.editor.magnify(2)
        self.assertTrue(self.player.editor.dirty)
        self.player.toggle(0)
        wait_for_signal(self.engine.frameSubmitted)
        self.assertFalse(self.player.editor.dirty)
        self.player.skip(-1)
        wait_for_signal(self.engine.frameSubmitted)
        self.assertEqual(self.player.index, 999)
        self.player.skip(1)
        wait_for_signal(self.engine.frameSubmitted)
        self.assertEqual(self.player.index, 0)
        self.assertEqual(pages.calls, [997, 0, 999, 0])
        self.assertNotIn(get_ident(), pages.workers)
        self.player.stop()
        self.assertFalse(self.player.hasSession)
        self.assertEqual(self.rows.rowCount(), 0)

    def test_active_and_demanded_artwork_share_work_and_release_on_close(self):
        pages = Pages(100)
        self.player.request_images(pages, 1)
        wait_for_signal(self.engine.frameSubmitted)
        current = self.player.property("current")["thumbnail"]
        active = self.thumbnail(1)
        self.assertFalse(current.isEmpty())
        self.assertFalse(active.isEmpty())
        for _ in range(5):
            self.thumbnail(70)
        self.assertTrue(wait_until(self.rows.dataChanged, lambda: not self.thumbnail(70).isEmpty()))
        other = self.thumbnail(70)
        for url, index in ((active, 1), (current, 1), (other, 70)):
            image = self.assets.request(url, 96).result(timeout=5)
            self.assertEqual(image.size(), QSize(96, 54))
            self.assertEqual(image.pixel(0, 0), frame(index).pixel(0, 0))
        self.assertEqual(pages.calls, [1, 70])
        self.assertNotIn(get_ident(), pages.workers)
        self.player.closeSession()
        self.assertTrue(self.assets.request(other).cancelled())

    def test_invalid_protected_and_cancelled_selections_keep_the_active_queue(self):
        start_playback(self.player)
        previous = self.player.epoch
        pages = Pages(3)
        for sequence, start in ((Pages(0), 0), (pages, -1), (pages, 3)):
            self.player.request_images(sequence, start)
            self.assertFalse(self.player.selecting)
        self.engine.report("playing")
        blocked = QSignalSpy(self.player.manualChangeBlocked)
        self.player.request_images(pages, 1)
        self.assertEqual(blocked.count(), 1)
        self.engine.report("paused")
        self.player.request_images(pages, 1)
        self.engine.report("playing")
        wait_for_signal(self.player.selectionChanged)
        self.assertEqual(blocked.count(), 2)
        self.engine.report("paused")
        self.player.request_images(pages, 1)
        self.player.cancel_selection()
        wait_for_signal(self.player.selectionChanged)
        self.assertEqual(self.player.epoch, previous)
        self.assertFalse(pages.calls)

    def test_scrolling_evicts_old_thumbnails_but_keeps_the_active_one(self):
        pages = Pages(101)
        self.player.request_images(pages, 0)
        wait_for_signal(self.engine.frameSubmitted)
        active = self.player.property("current")["thumbnail"]
        self.thumbnail(1)
        wait_for_signal(self.rows.dataChanged)
        first = self.thumbnail(1)
        self.assertFalse(first.isEmpty())
        for row in range(2, pages.count):
            self.thumbnail(row)
            wait_for_signal(self.rows.dataChanged)
        self.assertTrue(self.assets.request(first).cancelled())
        self.assertFalse(self.assets.request(active).result(timeout=5).isNull())
        self.assertTrue(self.thumbnail(1).isEmpty())
        wait_for_signal(self.rows.dataChanged)
        self.assertFalse(self.thumbnail(1).isEmpty())

    def test_thumbnail_failure_does_not_stop_playback_or_prevent_a_full_render(self):
        class Unavailable(Pages):
            def render(self, index: int) -> QImage:
                if index == 1 and self.calls == [0]:
                    self.calls.append(index)
                    raise ValueError
                return super().render(index)

        pages = Unavailable(2)
        self.player.request_images(pages, 0)
        wait_for_signal(self.engine.frameSubmitted)
        self.thumbnail(1)
        wait_for_signal(self.rows.dataChanged)
        self.assertTrue(self.thumbnail(1).isEmpty())
        self.assertFalse(self.player.failed)
        self.player.skip(1)
        wait_for_signal(self.engine.frameSubmitted)
        self.assertEqual(self.frames.at(1)[1], frame(1))
        self.assertFalse(self.thumbnail(1).isEmpty())

    def test_skips_coalesce_while_the_previous_page_is_rendering(self):
        pages = Pages(5, block=0)
        self.addCleanup(pages.release.set)
        self.player.request_images(pages, 0)
        wait_for_signal(self.player.trackChanged)
        self.assertTrue(pages.started.wait(5))
        self.player.skip(1)
        self.player.skip(1)
        pages.release.set()
        wait_for_signal(self.engine.frameSubmitted)
        self.assertEqual(pages.calls, [0, 2])
        self.assertEqual(self.frames.count(), 1)
        self.assertEqual(self.frames.at(0), [self.player.epoch, frame(2)])

    def test_close_during_frame_delivery_does_not_repopulate_the_editor(self):
        self.engine.frameSubmitted.connect(self.player.closeSession)
        self.player.request_images(Pages(3), 1)
        wait_for_signal(self.engine.frameSubmitted)
        self.assertFalse(self.player.hasSession)
        self.player.editor.magnify(2)
        self.assertFalse(self.player.editor.dirty)

    def test_late_render_cannot_replace_a_live_presentation(self):
        pages = Pages(3, block=0)
        self.addCleanup(pages.release.set)
        self.player.request_images(pages, 0)
        wait_for_signal(self.player.trackChanged)
        self.assertTrue(pages.started.wait(5))
        self.player.skip(1)
        epoch = self.player.present("Live", frame(10), source="browser")
        pages.release.set()
        wait_for_signal(self.player.activityChanged)
        self.assertEqual(pages.calls, [0])
        self.assertEqual(self.frames.count(), 1)
        self.assertEqual(self.frames.at(0), [epoch, frame(10)])
        self.assertEqual(self.player.count, 0)

    def test_queue_switch_discards_pending_artwork_and_preserves_the_single_capture(self):
        pages = Pages(5, block=1)
        self.addCleanup(pages.release.set)
        self.player.request_images(pages, 0)
        wait_for_signal(self.engine.frameSubmitted)
        self.thumbnail(1)
        self.assertTrue(pages.started.wait(5))
        self.thumbnail(2)
        image = frame(10)
        self.player.request_image(image, "Capture")
        image.fill(0)
        wait_for_signal(self.player.trackChanged)
        current = self.player.property("current")
        self.assertEqual(current["format"], "PNG")
        self.assertFalse(current["thumbnail"].isEmpty())
        self.assertEqual(self.frames.at(1)[1], frame(10))
        self.player.request_image(QImage(), "Empty")
        self.assertFalse(self.player.selecting)
        self.player.shutdown()
        self.engine.finish()
        self.assertTrue(self.player.running)
        pages.release.set()
        self.assertTrue(wait_until(self.player.activityChanged, lambda: not self.player.running))
        self.assertEqual(pages.calls, [0, 1])
        self.assertFalse(self.player.hasSession)

    def test_render_errors_stop_the_epoch_and_allow_navigation_and_retry(self):
        class BrokenPages(Pages):
            def render(self, index: int) -> QImage:
                if index == 0:
                    raise OSError
                if index == 1:
                    raise ValueError
                if index == 2:
                    return QImage()
                return frame(index)

        self.player.request_images(BrokenPages(4), 0)
        for next_index in (0, 1, 2, 3):
            self.assertTrue(wait_until(self.player.stateChanged, lambda: bool(self.player.failed)))
            self.assertEqual(self.engine.commands[-1]["action"], "stop")
            self.engine.report("playing", video=True)
            self.assertTrue(self.player.failed)
            self.player.toggle(next_index)
            self.assertFalse(self.player.failed)
        wait_for_signal(self.engine.frameSubmitted)
        self.assertFalse(self.player.failed)
        self.assertEqual(self.frames.at(0)[1], frame(3))
