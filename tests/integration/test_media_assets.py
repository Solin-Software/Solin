"""Exercise concurrent subscriptions, revision changes and retirement without a player."""

import tempfile
import unittest
from pathlib import Path
from threading import Event, get_ident
from unittest.mock import patch

from PySide6.QtGui import QColor, QImage

from solin.core.media.assets.service import MediaAssetService
from tests.support.media_http import Resource, origin


def picture(color: str) -> QImage:
    image = QImage(240, 120, QImage.Format.Format_RGB32)
    image.fill(QColor(color))
    return image


class AssetTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "Música #1.png"
        self.assertTrue(picture("red").save(str(self.path)))
        self.assets = self.open_service()

    def open_service(self, name="profile"):
        service = MediaAssetService(self.root / name)
        self.addCleanup(service.shutdown)
        return service

    def request(self, service, *, edge=192, path=None, current=False):
        url = service.url(str(path or self.path), "image", current=current)
        return service.request(url, edge)

    def test_rendered_thumbnail_is_profile_local_and_bound_to_the_source_lifetime(self):
        image = picture("blue")
        url = self.assets.frame_url(image, current=True)
        other = self.open_service("another")
        self.assertTrue(other.request(url).cancelled())
        thumbnail = self.assets.request(url, 96).result(timeout=5)
        self.assertEqual((thumbnail.width(), thumbnail.height()), (96, 48))
        self.assertEqual(thumbnail.pixelColor(10, 10), QColor("blue"))
        del image
        self.assertTrue(self.assets.request(url).cancelled())

    def test_current_track_joins_a_pending_tree_request_and_recycling_drops_only_one_ticket(self):
        entered, release = Event(), Event()
        reads = []

        def load(*_):
            reads.append(get_ident())
            entered.set()
            release.wait(5)
            return picture("red")

        with patch("solin.core.media.assets.service.read_artwork", load):
            first = self.request(self.assets)
            try:
                self.assertTrue(entered.wait(5))
                bar = self.request(self.assets, edge=96, current=True)
                queue = self.request(self.assets, edge=48)
                self.assertTrue(first.cancel())
            finally:
                release.set()
            self.assertEqual(bar.result(5).width(), 96)
            self.assertEqual(queue.result(5).width(), 48)
            self.assertEqual(self.request(self.assets).result(5).width(), 192)
        self.assertEqual(len(reads), 1)
        self.assertNotIn(get_ident(), reads)

    def test_missing_original_survives_restart_but_never_crosses_a_profile_or_a_replacement(self):
        red = self.request(self.assets).result(5)
        self.assertEqual(red.pixelColor(0, 0), QColor("red"))
        old = self.assets.url(str(self.path), "image")
        self.assets.close()
        self.path.unlink()
        reopened = self.open_service()
        self.assertTrue(reopened.request(old).cancelled())
        self.assertEqual(self.request(reopened).result(5), red)
        self.assertTrue(self.request(self.open_service("other")).result(5).isNull())
        blue = picture("blue").scaled(80, 30)
        self.assertTrue(blue.save(str(self.path)))
        self.assertEqual(self.request(reopened).result(5).pixelColor(0, 0), QColor("blue"))

    def test_remote_artwork_is_demand_loaded_shared_and_cached_without_fetching_the_stream(self):
        artwork = Resource(self.path.read_bytes())
        stream = Resource(b"not a picture")
        with origin({"/Art.png?sig=a": artwork, "/song.mp3": stream}) as host:
            url = host + "/song.mp3"
            image = host + "/Art.png?sig=a"
            self.assertTrue(self.assets.url(url, "audio").isEmpty())
            source = self.assets.url(url, "audio", artwork=image)
            self.assertNotEqual(source, self.assets.url(url, "audio", artwork=image.lower()))
            self.assertFalse(artwork.requests)
            thumb = self.assets.request(source).result(5)
            self.assertFalse(thumb.isNull())
            self.assertEqual(thumb.pixelColor(0, 0), QColor("red"))
            self.assertEqual(self.assets.url(image, "image"), source)
            self.assertEqual(len(artwork.requests), 1)
            self.assertFalse(stream.requests)
        reopened = self.open_service()
        current = reopened.url(url, "audio", artwork=image, current=True)
        self.assertEqual(reopened.request(current).result(5), thumb)

    def test_web_artwork_does_not_wait_for_local_decoding(self):
        release = Event()
        self.addCleanup(release.set)

        def load(*_):
            release.wait(5)
            return picture("blue")

        with (
            patch("solin.core.media.assets.service.read_artwork", load),
            origin({"/cover.png": Resource(self.path.read_bytes())}) as host,
        ):
            local = []
            for index in range(3):
                path = self.root / str(index)
                path.touch()
                local.append(self.request(self.assets, path=path))
            cover = self.assets.url("", "video", artwork=host + "/cover.png")
            self.assertEqual(self.assets.request(cover).result(5).pixelColor(0, 0), QColor("red"))
            self.assertFalse(any(ticket.done() for ticket in local))
            release.set()
            for ticket in local:
                self.assertEqual(ticket.result(5).pixelColor(0, 0), QColor("blue"))

    def test_unavailable_artwork_can_retry_and_does_not_replace_the_stream(self):
        files = {"/image": Resource(b"not a picture")}
        with origin(files) as host:
            source = self.assets.url(host + "/video", "video", artwork=host + "/image")
            self.assertTrue(self.assets.request(source).result(5).isNull())
            files["/image"] = Resource(self.path.read_bytes())
            self.assertFalse(self.assets.request(source).result(5).isNull())

    def test_retirement_cancels_a_running_request_and_quarantines_late_results(self):
        entered, release, stopped = Event(), Event(), Event()
        drained = Event()

        def load(path, kind, cancelled):
            entered.set()
            release.wait(5)
            if cancelled():
                stopped.set()
            return picture("red")

        with patch("solin.core.media.assets.service.read_artwork", load):
            pending = self.request(self.assets)
            try:
                self.assertTrue(entered.wait(5))
                self.assets.close(drained.set)
                self.assertTrue(pending.cancelled())
                self.assertTrue(self.assets.running)
                self.assertFalse(drained.is_set())
            finally:
                release.set()
            self.assertTrue(stopped.wait(5))
            self.assertTrue(drained.wait(5))
            self.assertFalse(self.assets.running)

    def test_retiring_the_last_consumer_drops_waiting_work_and_prioritizes_playback(self):
        entered, release = Event(), Event()
        order = []

        def load(path, *_):
            order.append(path.name)
            if len(order) == 1:
                entered.set()
            release.wait(5)
            return picture("red")

        with (
            patch("solin.core.media.assets.service.read_artwork", load),
            patch.object(self.assets._local, "limit", 1),
        ):
            tickets = []
            try:
                for index in range(5):
                    path = self.root / str(index)
                    path.touch()
                    tickets.append(self.request(self.assets, path=path))
                self.assertTrue(entered.wait(5))
                tickets[2].cancel()
                active = self.request(self.assets, path=self.root / "4", current=True)
            finally:
                release.set()
            self.assertFalse(active.result(5).isNull())
            for ticket in tickets:
                if not ticket.cancelled():
                    self.assertFalse(ticket.result(5).isNull())
        self.assertEqual(order, ["0", "4", "1", "3"])
