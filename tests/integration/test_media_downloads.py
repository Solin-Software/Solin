"""Exercise HTTP streaming and publication with temporary offline storage."""

import tempfile
import unittest
from hashlib import md5
from pathlib import Path
from threading import Event

from PySide6.QtCore import QObject
from PySide6.QtGui import QGuiApplication

from solin.core.media.cache import list_cached_media
from solin.core.media.catalog import MediaCatalog
from solin.core.media.downloads import DownloadItem, DownloadService
from tests.support.media_http import Resource, origin
from tests.support.qt import owned
from tests.support.signals import wait_for_signal
from tests.support.storage import create_database


class DownloadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        self.database = create_database(Path(self.enterContext(tempfile.TemporaryDirectory())))
        self.catalog = MediaCatalog(self.database)
        self.root = self.catalog.downloads
        self.files: dict[str, Resource] = {}
        self.host = self.enterContext(origin(self.files))
        self.owner = owned(self, QObject())
        self.service = DownloadService(self.database, self.owner)
        self.addCleanup(self.service.shutdown)
        self.events = []
        self.service.changed.connect(self.record)
        self.items = []
        self.service.itemChanged.connect(self.record_item)
        self.batches = {}
        self.service.batchChanged.connect(self.batches.__setitem__)

    def record(self, url, state, progress, path, checksum):
        self.events.append((url, state, progress, path))

    def record_item(self, *args):
        self.items.append(args)

    def wait_for_data(self, url):
        while not any(
            key == url and state == "downloading" and progress > 0 for key, state, progress, _ in self.events
        ):
            wait_for_signal(self.service.changed)

    def test_invalid_inputs_fail_without_starting_io(self):
        for url in ("", "file:///media.mp4", "https://user@example.invalid", "https://bad host"):
            self.service.request(url)
            self.assertEqual(self.events[-1], (url, "error", 0.0, ""))
            self.assertFalse(self.service.running)
            self.assertEqual(self.catalog.cached_path(url), "")
        self.assertFalse(self.root.exists())

    def test_publish_once_and_reopen_from_disk(self):
        data = b"video" * 130000
        hold = Event()
        resource = self.files["/movie.mp4?id=1"] = Resource(data, hold)
        url = self.host + "/movie.mp4?id=1"
        self.service.request(url)
        self.service.request(url, automatic=True, owner="auto")
        self.wait_for_data(url)
        self.assertEqual(self.catalog.cached_path(url), "")
        hold.set()
        wait_for_signal(self.service.idle)
        self.assertFalse(self.service.running)
        path = self.catalog.cached_path(url)
        self.assertEqual(Path(path).read_bytes(), data)
        (entry,) = list_cached_media(self.database, Event().is_set)
        self.assertEqual(
            (entry.url, entry.title, entry.size, entry.media_type), (url, "movie.mp4", len(data), "video")
        )
        self.assertEqual(self.events[-1], (url, "ready", 1.0, path))
        self.assertEqual(self.catalog.cached_path(self.host + "/movie.mp4?id=2"), "")
        self.assertTrue(all(0 <= n <= 1 for _, _, n, _ in self.events))
        # A new activation has an independent queue but the same durable cache.
        other = DownloadService(self.database, self.owner)
        self.addCleanup(other.shutdown)
        other.changed.connect(self.record)
        other.request(url)
        wait_for_signal(other.idle)
        self.assertEqual(len(resource.requests), 1)
        self.assertEqual(self.events[-1][1], "ready")
        self.assertEqual(self.events[-1][-1], path)

    def test_automatic_batch_reserves_capacity_for_manual_and_preserves_promoted_download(self):
        hold = Event()
        urls = [self.host + f"/{i}" for i in range(6)]
        for i, url in enumerate(urls):
            self.files[f"/{i}"] = Resource(b"audio", Event() if i == 1 else hold)
            self.service.request(url, automatic=True, owner="auto")
        self.wait_for_data(urls[0])
        self.wait_for_data(urls[1])
        self.service.request(urls[0])
        self.service.request(urls[-1])
        self.wait_for_data(urls[-1])
        self.service.cancel("auto")
        self.assertTrue(self.service.running)
        hold.set()
        wait_for_signal(self.service.idle)
        final = {key: state for key, state, _, _ in self.events}
        self.assertEqual([final[url] for url in urls], ["ready", *["remote"] * 4, "ready"])
        self.assertEqual(len(self.files["/0"].requests), 1)
        self.assertFalse(self.files["/3"].requests)
        self.assertFalse(self.catalog.cached_path(urls[1]))

    def test_cancel_and_immediate_manual_retry_ignore_the_retired_job(self):
        gate = Event()
        self.files["/retry"] = Resource(b"audio", gate)
        url = self.host + "/retry"
        self.service.request(url, automatic=True, owner="auto")
        self.wait_for_data(url)
        self.service.cancel("auto")
        self.events.clear()
        self.service.request(url)
        gate.set()
        wait_for_signal(self.service.idle)
        self.assertEqual(self.events[-1][1], "ready")
        self.assertFalse(any(state in ("remote", "error") for _, state, _, _ in self.events))
        self.assertEqual(Path(self.catalog.cached_path(url)).read_bytes(), b"audio")

    def test_switching_automation_back_on_can_resubmit_before_the_worker_acknowledges_abort(self):
        gate = Event()
        self.files["/toggle"] = Resource(b"file", gate)
        url = self.host + "/toggle"
        self.service.request(url, automatic=True, owner="auto")
        self.wait_for_data(url)
        self.service.cancel("auto")
        self.assertEqual(self.events[-1][1], "remote")
        self.service.request(url, automatic=True, owner="auto")
        gate.set()
        wait_for_signal(self.service.idle)
        self.assertEqual(self.events[-1][1], "ready")

    def test_shutdown_does_not_need_gui_event_delivery(self):
        self.files["/slow"] = Resource(b"slow", Event())
        url = self.host + "/slow"
        self.service.request(url, automatic=True, owner="auto")
        self.wait_for_data(url)
        self.service.shutdown()
        self.assertFalse(self.service.running)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_failed_transfers_leave_no_file_and_can_retry(self):
        self.files["/short"] = Resource(b"short", extra_length=42)
        self.files["/empty"] = Resource(b"")
        for name in ("short", "missing", "empty"):
            url = self.host + "/" + name
            self.service.request(url)
            wait_for_signal(self.service.idle)
            self.assertEqual(self.events[-1], (url, "error", 0.0, ""))
            self.assertEqual(self.catalog.cached_path(url), "")
        self.files["/short"] = Resource(b"complete")
        self.service.request(self.host + "/short")
        wait_for_signal(self.service.idle)
        self.assertEqual(self.events[-1][1], "ready")

    def test_close_aborts_active_transfer_without_waiting_for_server(self):
        self.files["/slow"] = Resource(b"slow", Event())
        url = self.host + "/slow"
        self.service.request(url)
        self.wait_for_data(url)
        self.service.close()
        wait_for_signal(self.service.idle)
        self.assertFalse(self.service.running)
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertFalse(any(state == "ready" for _, state, _, _ in self.events))

    def test_batch_cancellation_detaches_active_and_queued_items_without_interrupting_other_owners(self):
        hold = Event()
        items = tuple(DownloadItem(self.host + f"/{i}") for i in range(4))
        for i in range(4):
            self.files[f"/{i}"] = Resource(b"music", hold)
        self.service.request_batch("first", items)
        self.wait_for_data(items[0].url)
        self.wait_for_data(items[1].url)
        self.service.request_batch("second", (items[0], items[2], items[2]))
        self.assertGreater(self.batches["second"].progress, 0)
        self.service.cancel("first")
        first = self.batches["first"]
        self.assertTrue(first.finished)
        self.assertEqual(first.cancelled, 4)
        self.assertEqual(self.batches["second"].total, 2)
        self.assertEqual(
            {url for url, state, *_ in self.events if state == "remote"}, {items[1].url, items[3].url}
        )
        self.wait_for_data(items[2].url)
        hold.set()
        wait_for_signal(self.service.idle)
        self.assertEqual(self.batches["first"], first)
        second = self.batches["second"]
        self.assertTrue(second.finished)
        self.assertEqual((second.ready, second.failed, second.cancelled, second.progress), (2, 0, 0, 1.0))
        self.assertEqual(len(self.files["/0"].requests), 1)
        self.assertFalse(self.files["/3"].requests)
        self.assertEqual(
            [state for owner, _, state, *_ in self.items if owner == "first"][-4:], ["cancelled"] * 4
        )

    def test_batch_reports_invalid_missing_and_successful_urls_and_releases_owner(self):
        self.files["/ok"] = Resource(b"ok")
        items = tuple(DownloadItem(self.host + path) for path in ("/ok", "/missing"))
        self.service.request_batch("list", (*items, DownloadItem("file:///bad.mp3")))
        wait_for_signal(self.service.idle)
        summary = self.batches["list"]
        self.assertTrue(summary.finished)
        self.assertEqual((summary.total, summary.ready, summary.failed), (3, 1, 2))
        self.service.request_batch("list", ())
        self.assertTrue(self.batches["list"].finished)
        self.assertEqual(self.batches["list"].total, 0)

    def test_priority_reserves_manual_slot_and_demotes_queued_work_when_owner_leaves(self):
        urls = [self.host + f"/{i}" for i in range(6)]
        gates = [Event() for _ in urls]
        for i, gate in enumerate(gates):
            self.files[f"/{i}"] = Resource(b"music", gate)
        for url in urls[:4]:
            self.service.request(url, automatic=True, owner="auto")
        self.wait_for_data(urls[0])
        self.wait_for_data(urls[1])
        self.service.request_batch("list", (DownloadItem(urls[4]),))
        self.service.request(urls[5])
        self.wait_for_data(urls[5])
        self.service.request(urls[3], owner="temporary")
        self.service.cancel("temporary")
        gates[0].set()
        gates[1].set()
        self.wait_for_data(urls[4])
        self.assertFalse(self.files["/2"].requests)
        self.assertFalse(self.files["/3"].requests)
        self.service.cancel("auto")
        gates[4].set()
        gates[5].set()
        wait_for_signal(self.service.idle)
        self.assertEqual(self.batches["list"].ready, 1)

    def test_checksum_and_title_join_an_active_request_and_resolve_an_alternate_url_offline(self):
        hold = Event()
        data = b"audio"
        self.files["/original.mp3"] = Resource(data, hold)
        url = self.host + "/original.mp3"
        checksum = md5(data, usedforsecurity=False).hexdigest()
        self.service.request(url, owner="background", automatic=True)
        self.wait_for_data(url)
        self.service.request(url, title="Concert", checksum=checksum.upper())
        self.service.cancel("background")
        hold.set()
        wait_for_signal(self.service.idle)
        path = self.catalog.cached_path(url)
        self.assertEqual(Path(path).read_bytes(), data)
        (entry,) = list_cached_media(self.database, Event().is_set)
        self.assertEqual(entry.title, "Concert")
        self.assertEqual(len(self.files["/original.mp3"].requests), 1)
        alternate = self.host + "/unavailable.mp3"
        self.service.request(alternate, checksum=checksum, title="Concert")
        wait_for_signal(self.service.idle)
        self.assertEqual(self.events[-1], (alternate, "ready", 1.0, path))

    def test_simultaneous_aliases_wait_for_verified_bytes_without_blocking_unrelated_media(self):
        data = b"chapter" * 100000
        checksum = md5(data, usedforsecurity=False).hexdigest()
        hold = Event()
        self.addCleanup(hold.set)
        first = self.files["/one.mp3"] = Resource(data, hold)
        alias = self.files["/two.mp3"] = Resource(data)
        self.files["/other.mp3"] = Resource(b"other")
        url, rotated, other = (self.host + f"/{name}.mp3" for name in ("one", "two", "other"))
        self.service.request(url, checksum=checksum, owner="playlist")
        self.wait_for_data(url)
        self.service.request(rotated, checksum=checksum.upper(), owner="meeting")
        self.service.request(other)
        while not any(key == other and state == "ready" for key, state, _, _ in self.events):
            wait_for_signal(self.service.changed)
        hold.set()
        wait_for_signal(self.service.idle)
        self.assertEqual(len(first.requests) + len(alias.requests), 1)
        path = self.catalog.cached_path(url)
        self.assertTrue(path)
        self.assertEqual(self.catalog.cached_path(rotated), path)

    def test_queued_alias_gets_its_own_attempt_after_a_failed_verification(self):
        data = b"correct"
        self.files["/old.mp3"] = Resource(b"wrong")
        self.files["/new.mp3"] = Resource(data)
        checksum = md5(data, usedforsecurity=False).hexdigest()
        old, new = self.host + "/old.mp3", self.host + "/new.mp3"
        self.service.request_batch(
            "list", (DownloadItem(old, checksum=checksum), DownloadItem(new, checksum=checksum))
        )
        wait_for_signal(self.service.idle)
        batch = self.batches["list"]
        self.assertTrue(batch.finished)
        self.assertEqual((batch.failed, batch.ready), (1, 1))
        self.assertFalse(self.catalog.cached_path(old))
        self.assertEqual(Path(self.catalog.cached_path(new)).read_bytes(), data)

    def test_mismatched_checksum_does_not_publish_or_register_a_file(self):
        self.files["/wrong.mp3"] = Resource(b"audio")
        url = self.host + "/wrong.mp3"
        self.service.request(url, checksum="0" * 32)
        wait_for_signal(self.service.idle)
        self.assertEqual(self.events[-1], (url, "error", 0.0, ""))
        self.assertFalse(self.catalog.cached_path(url))
        self.assertFalse(list_cached_media(self.database, Event().is_set))
        self.service.request(url, checksum="bad")
        self.assertFalse(self.service.running)
        self.assertEqual(len(self.files["/wrong.mp3"].requests), 1)

    def test_alternate_url_supplies_missing_title_for_a_download_without_an_expected_digest(self):
        data = b"song"
        self.files["/track.mp3"] = Resource(data)
        url = self.host + "/track.mp3"
        self.service.request(url)
        wait_for_signal(self.service.idle)
        alias = self.host + "/alias.mp3"
        self.service.request(alias, checksum=md5(data, usedforsecurity=False).hexdigest(), title="Music")
        wait_for_signal(self.service.idle)
        self.assertEqual(self.events[-1], (alias, "ready", 1.0, self.catalog.cached_path(url)))
        (entry,) = list_cached_media(self.database, Event().is_set)
        self.assertEqual(entry.title, "Music")

    def test_conflicting_digest_fails_only_the_new_interest(self):
        hold = Event()
        data = b"music"
        self.files["/track"] = Resource(data, hold)
        url = self.host + "/track"
        self.service.request(url, checksum=md5(data, usedforsecurity=False).hexdigest())
        self.wait_for_data(url)
        self.service.request_batch("stale", (DownloadItem(url, checksum="0" * 32),))
        self.assertEqual(self.batches["stale"].failed, 1)
        self.assertEqual(self.items[-1][:3], ("stale", url, "error"))
        self.assertEqual(self.events[-1][1], "downloading")
        hold.set()
        wait_for_signal(self.service.idle)
        self.assertEqual(self.events[-1][1], "ready")

    def test_cancellation_from_a_queue_notification_can_resubmit_without_starting_retired_work(self):
        url = self.host + "/again"
        self.files["/again"] = Resource(b"song")
        service = self.service

        def retry(owner, _url, state, *_):
            if owner == "old" and state == "queued":
                service.cancel(owner)
                service.request(url, owner="new")

        service.itemChanged.connect(retry)
        service.request_batch("old", (DownloadItem(url),))
        wait_for_signal(service.idle)
        self.assertEqual(self.batches["old"].cancelled, 1)
        self.assertEqual(self.items[-1][:3], ("new", url, "ready"))
        self.assertEqual(len(self.files["/again"].requests), 1)

    def test_close_finalizes_all_interests_and_rejects_late_work(self):
        items = tuple(DownloadItem(self.host + f"/{i}") for i in range(3))
        for i in range(3):
            self.files[f"/{i}"] = Resource(b"music", Event())
        self.service.request_batch("list", items)
        self.wait_for_data(items[0].url)
        self.service.close()
        self.service.request_batch("late", items)
        wait_for_signal(self.service.idle)
        self.assertNotIn("late", self.batches)
        self.assertEqual(self.batches["list"].cancelled, 3)
        self.assertEqual(
            {url for _, url, state, *_ in self.items if state == "cancelled"}, {item.url for item in items}
        )
        self.assertFalse(self.files["/2"].requests)
