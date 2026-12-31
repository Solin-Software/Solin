"""Browser offers are inert until an operator chooses a destination."""

import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from threading import Event
from unittest.mock import patch

from PySide6.QtCore import QObject, QUrl
from PySide6.QtGui import QGuiApplication, QImage
from PySide6.QtTest import QSignalSpy

from solin.core.jw.language_catalog import LanguageCatalog
from solin.core.tasks import Tasks
from solin.features.browser.media import BrowserMedia
from solin.features.ingest.controller import Ingest
from solin.features.profiles.model import ProfileData
from solin.features.profiles.repository import ProfileRepository
from solin.features.profiles.session import ProfileSession
from solin.features.profiles.worker import StorageWorker
from tests.support.media_http import Resource, origin
from tests.support.qml import require_type
from tests.support.qt import owned
from tests.support.signals import wait_for_signal


class BrowserMediaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        database = self.folder / "profiles.db"
        with closing(ProfileRepository(database)) as store:
            store.load_catalog()
            profile = store.create("Test")
        self.owner = owned(self, QObject())
        worker = StorageWorker(database, self.owner)
        worker.start()
        self.addCleanup(worker.finish)
        languages = LanguageCatalog(worker.database.parent / "cache", self.owner)
        self.addCleanup(languages.tasks.shutdown)
        self.session = ProfileSession(profile, ProfileData(), worker, self.owner, languages)
        self.addCleanup(self.session.shutdown)
        self.tasks = Tasks(self.session)
        self.addCleanup(self.tasks.shutdown)
        self.media = BrowserMedia(self.session, self.tasks)
        self.addCleanup(self.media.close)
        self.files: dict[str, Resource] = {}
        self.host = self.enterContext(origin(self.files))
        self.images = QSignalSpy(self.media.imageReady)

    def target(self, name):
        return QUrl.fromLocalFile(str(self.folder / name))

    def picture(self):
        path = self.folder / "original.png"
        image = QImage(32, 16, QImage.Format.Format_RGB32)
        image.fill(0)
        self.assertTrue(image.save(str(path)))
        return path.read_bytes()

    def test_rejects_untrusted_sources_and_unsupported_downloads(self):
        for value in (
            "file:///tmp/photo.png",
            "javascript:alert(1)",
            "data:image/png,image",
            "https://user@example.org/x.mp4",
            "https://host:0/a.mp3",
            "http://bad host/a.pdf",
            "https://host/a\n.png",
            "https://host/a.exe?name=photo.png",
            "https://host/x.svg",
        ):
            self.assertFalse(self.media.offer(value, "file.mp4", ""))
        self.assertFalse(self.media.offer(self.host + "/a.pdf", "file", "video"))
        self.assertFalse(self.media.offer(self.host + "/a", "file", "other"))
        self.assertFalse(self.tasks.running)
        self.assertFalse(self.media.active)

    def test_only_explicit_project_requests_playback_and_preserves_signed_url(self):
        with patch.object(self.session.player, "request") as request:
            for kind, path in (("audio", "/song.MP3?sig=A%2Fb"), ("video", "/watch?id=1")):
                url = self.host + path
                self.assertTrue(self.media.offer(url, "Song", "" if kind == "audio" else kind))
                self.assertFalse(self.media.offer(self.host + "/other.mp4", "", ""))
                request.assert_not_called()
                self.assertFalse(self.tasks.running)
                self.media.project()
                self.media.project()
                request.assert_called_once()
                (track,), key = request.call_args.args
                self.assertEqual(
                    (track.key, track.path, track.title, track.media_type), (key, url, "Song", kind)
                )
                request.reset_mock()

    def test_direct_projection_never_offers_a_dialog_unless_the_download_fails(self):
        states = []
        self.media.changed.connect(lambda: states.append(self.media.active))
        with patch.object(self.session.player, "request") as request:
            self.media.projectDirect(self.host + "/clip.mp4", "Clip", "video")
            request.assert_called_once()
            self.media.projectDirect(self.host + "/file.pdf", "Book", "video")
            self.media.projectDirect(self.host + "/song.mp3", "Song", "audio")
            request.assert_called_once()
        self.files["/photo.jpg"] = Resource(self.picture())
        self.media.projectDirect(self.host + "/photo.jpg", "Photo", "image")
        self.assertTrue(self.media.busy)
        wait_for_signal(self.tasks.idle)
        self.assertEqual(self.images.count(), 1)
        self.assertFalse(any(states))
        self.media.projectDirect(self.host + "/missing.jpg", "Missing", "image")
        wait_for_signal(self.tasks.idle)
        self.assertTrue(self.media.active)
        self.assertTrue(self.media.error)
        self.assertEqual(self.images.count(), 1)

    def test_lock_blocks_projection_and_retires_only_the_pending_direct_image(self):
        lock = self.session.player.service.set_automation_locked
        gate = Event()
        self.addCleanup(gate.set)
        url = self.host + "/slow.png"
        self.files["/slow.png"] = Resource(self.picture(), gate)
        self.media.projectDirect(url, "Photo", "image")
        self.assertTrue(self.media.busy)
        lock(True)
        self.assertFalse(self.media.busy)
        self.media.projectDirect(url, "Photo", "image")
        self.assertFalse(self.media.busy)
        self.assertTrue(self.media.offer(url, "Photo", "image"))
        self.media.project()
        self.assertFalse(self.media.busy)
        self.media.saveAs(self.target("saved.png"), False)
        lock(False)
        lock(True)
        gate.set()
        wait_for_signal(self.tasks.idle)
        self.assertEqual(self.images.count(), 0)
        self.assertTrue((self.folder / "saved.png").is_file())

    def test_retiring_a_direct_request_preserves_a_later_offer(self):
        gate = Event()
        self.files["/slow.png"] = Resource(self.picture(), gate)
        self.media.projectDirect(self.host + "/slow.png", "Slow", "image")
        self.media.cancelDirect()
        gate.set()
        self.assertTrue(self.media.offer(self.host + "/next.mp4", "Next", "video"))
        self.media.cancelDirect()
        wait_for_signal(self.tasks.idle)
        self.assertFalse(self.images.count())
        self.assertTrue(self.media.active)
        self.assertEqual(self.media.title, "Next")

    def test_retiring_a_direct_request_does_not_interrupt_a_later_download(self):
        gate = Event()
        self.addCleanup(gate.set)
        self.files["/slow.png"] = Resource(self.picture(), gate)
        video = Resource(b"movie", gate)
        self.files["/next.mp4"] = video
        self.media.projectDirect(self.host + "/slow.png", "Slow", "image")
        self.media.cancelDirect()
        self.assertTrue(self.media.offer(self.host + "/next.mp4", "Next", "video"))
        self.media.saveAs(self.target("next.mp4"), False)
        self.assertTrue(self.media.busy)
        self.media.cancelDirect()
        self.assertTrue(self.media.busy)
        gate.set()
        wait_for_signal(self.tasks.idle)
        self.assertFalse(self.media.busy)
        self.assertEqual((self.folder / "next.mp4").read_bytes(), video.data)
        self.assertFalse(self.images.count())

    def test_image_projection_reuses_verified_bytes_offline_and_is_scoped_to_full_url(self):
        self.files["/image?id=1"] = Resource(self.picture())
        url = self.host + "/image?id=1"
        for _ in range(2):
            self.assertTrue(self.media.offer(url, "Slide", "image"))
            self.media.project()
            wait_for_signal(self.tasks.idle)
            self.files.clear()
        self.assertEqual(self.images.count(), 2)
        image, title = self.images.at(0)
        self.assertEqual((image.width(), image.height(), title), (32, 16, "Slide"))
        self.media.offer(self.host + "/image?id=2", "", "image")
        self.media.project()
        wait_for_signal(self.tasks.idle)
        self.assertTrue(self.media.error)
        self.assertEqual(self.images.count(), 2)

    def test_save_and_add_offers_only_the_completed_local_copy_after_dismissal(self):
        data = self.picture()
        self.files["/image.png"] = Resource(data)
        self.media.offer(self.host + "/image.png", "", "")
        target = self.target("copy.png")
        calls = []

        def offered(path: Path):
            calls.append((path, self.media.active, self.media.busy, path.read_bytes()))

        with patch.object(self.session.ingest, "offer_file", offered):
            self.media.saveAs(target, True)
            wait_for_signal(self.tasks.idle)
        self.assertEqual(calls, [(Path(target.toLocalFile()), False, False, data)])
        self.assertFalse(self.images.count())

    def test_documents_can_be_added_only_from_a_saved_local_copy(self):
        for ext, data in (
            ("pdf", b"%PDF-1.5\n"),
            ("jwpub", b"PK\x03\x04content"),
            ("jwlplaylist", b"PK\x03\x04playlist"),
        ):
            path = f"/a%2Fb%3Abad%2E{ext.upper()}?v=1"
            self.files[path] = Resource(data)
            self.assertTrue(self.media.offer(self.host + path, "", ""))
            self.assertFalse(self.media.canProject)
            self.assertTrue(self.media.canAdd)
            self.media.project()
            for target, add in (
                (QUrl("file://server/share/x.pdf"), False),
                (self.target("bad.exe"), False),
                (QUrl("file://server/share/x." + ext), True),
            ):
                self.media.saveAs(target, add)
                self.assertFalse(self.tasks.running)
            with patch.object(self.session.ingest, "offer_file") as offer:
                self.media.saveAs(self.target("result." + ext), True)
                wait_for_signal(self.tasks.idle)
                offer.assert_called_once_with(self.folder / ("result." + ext))
            self.assertEqual((self.folder / ("result." + ext)).read_bytes(), data)
            self.assertFalse(self.media.active)

    def test_office_requires_a_converter_to_import_and_matching_bytes_to_save(self):
        ingest = require_type(self.session.ingest, Ingest)
        self.assertTrue(self.media.offer(self.host + "/slides.pptx", "", ""))
        self.assertFalse(self.media.canProject)
        self.assertFalse(self.media.canAdd)
        target = self.target("slides.pptx")
        self.media.saveAs(target, True)
        self.assertFalse(self.tasks.running)
        with patch("solin.features.ingest.controller.office_available", return_value=True):
            ingest.start()
            wait_for_signal(ingest.officeChanged)
        self.assertTrue(self.media.canAdd)
        with patch.object(ingest, "offer_file") as offer:
            self.files["/slides.pptx"] = Resource(b"<html>error</html>")
            self.media.saveAs(target, True)
            wait_for_signal(self.tasks.idle)
            self.assertFalse((self.folder / "slides.pptx").exists())
            offer.assert_not_called()
            self.files["/slides.pptx"] = Resource(b"PK\x03\x04slides")
            self.media.saveAs(target, True)
            wait_for_signal(self.tasks.idle)
            offer.assert_called_once_with(self.folder / "slides.pptx")

    def test_failure_preserves_original_and_allows_retry(self):
        path = self.folder / "book.pdf"
        path.write_bytes(b"original")
        self.media.offer(self.host + "/book.pdf", "", "")
        for bad in (Resource(b""), Resource(b"<html>"), Resource(b"%PDF-data", extra_length=3)):
            self.files["/book.pdf"] = bad
            self.media.saveAs(self.target(path.name), False)
            wait_for_signal(self.tasks.idle)
            self.assertTrue(self.media.error)
            self.assertEqual(path.read_bytes(), b"original")
        self.files["/book.pdf"] = Resource(b"%PDF-data")
        self.media.saveAs(self.target(path.name), False)
        wait_for_signal(self.tasks.idle)
        self.assertEqual(path.read_bytes(), b"%PDF-data")

    def test_invalid_picture_and_cancelled_save_leave_no_output(self):
        self.files["/bad.png"] = Resource(b"<svg/>")
        self.media.offer(self.host + "/bad.png", "", "")
        self.media.saveAs(self.target("bad.png"), False)
        wait_for_signal(self.tasks.idle)
        self.assertTrue(self.media.error)
        self.assertFalse((self.folder / "bad.png").exists())
        self.media.cancel()
        gate = Event()
        self.files["/clip.mp4"] = Resource(b"movie", gate)
        self.media.offer(self.host + "/clip.mp4", "", "")
        self.media.saveAs(self.target("clip.mp4"), False)
        self.media.cancel()
        self.assertTrue(self.media.offer(self.host + "/next.mp3", "Next", ""))
        gate.set()
        wait_for_signal(self.tasks.idle)
        self.assertFalse((self.folder / "clip.mp4").exists())
        self.assertEqual(self.media.title, "Next")
        self.assertFalse(self.media.error)

    def test_save_only_cancellation_and_failure_never_offer_a_destination(self):
        self.files["/image.png"] = Resource(self.picture())
        url = self.host + "/image.png"
        with patch.object(self.session.ingest, "offer_file") as offer:
            self.media.offer(url, "", "")
            self.media.saveAs(self.target("saved.png"), False)
            wait_for_signal(self.tasks.idle)
            self.media.offer(url, "", "")
            self.media.saveAs(self.target("cancelled.png"), True)
            self.media.cancel()
            wait_for_signal(self.tasks.idle)
            self.media.offer(self.host + "/missing.png", "", "")
            self.media.saveAs(self.target("failed.png"), True)
            wait_for_signal(self.tasks.idle)
            self.assertTrue(self.media.error)
            offer.assert_not_called()
        self.assertTrue((self.folder / "saved.png").is_file())

    def test_close_retires_only_this_services_work(self):
        gate = Event()
        self.files["/image.png"] = Resource(self.picture(), gate)
        self.media.offer(self.host + "/image.png", "", "")
        self.media.project()
        other = []
        self.tasks.start(lambda _: 1, other.append)
        self.media.close()
        gate.set()
        wait_for_signal(self.tasks.idle)
        self.assertEqual(other, [1])
        self.assertFalse(self.images.count())
        self.assertFalse(self.media.offer(self.host + "/image.png", "", ""))
