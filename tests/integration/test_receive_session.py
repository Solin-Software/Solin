"""Uploads become session items and reach destinations through the shared import flow."""

import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from PySide6.QtCore import QObject
from PySide6.QtGui import QGuiApplication, QPainter, QPdfWriter
from PySide6.QtTest import QSignalSpy

from solin.core.jw.language_catalog import LanguageCatalog
from solin.features.ingest import pipeline
from solin.features.ingest.assets import collect
from solin.features.ingest.controller import Ingest
from solin.features.ingest.publication import PublicationController
from solin.features.media_tree.controller import MediaTree
from solin.features.media_tree.domain import Node
from solin.features.playlists import transfer
from solin.features.playlists.presenter import Playlists
from solin.features.profiles.model import ProfileData
from solin.features.profiles.repository import ProfileRepository
from solin.features.profiles.session import ProfileSession
from solin.features.profiles.worker import StorageWorker
from solin.features.receive.presenter import Receive
from tests.support.local_publication import build_catalog_jwpub
from tests.support.playback import audio_file, simulate_playback
from tests.support.qml import require_type
from tests.support.qt import owned
from tests.support.receive import Device, network, png
from tests.support.signals import wait_for_signal, wait_until

HOST = "127.0.0.1"


class ReceiveSessionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        simulate_playback(self)
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.database = self.root / "profiles.db"
        self.found = self.enterContext(network(HOST))
        with closing(ProfileRepository(self.database)) as store:
            profile = store.create("Test")
        owner = owned(self, QObject())
        worker = StorageWorker(self.database, owner)
        worker.start()
        self.addCleanup(worker.finish)
        languages = LanguageCatalog(self.root / "cache", owner)
        self.addCleanup(languages.tasks.shutdown)
        self.session = ProfileSession(profile, ProfileData(), worker, owner, languages)
        self.addCleanup(self.session.shutdown)
        self.receive = require_type(self.session.receive, Receive)
        self.ingest = require_type(self.session.ingest, Ingest)
        self.playlists = require_type(self.session.playlists, Playlists)

    @property
    def items(self):
        return self.receive._rows.items

    def titles(self) -> list[str]:
        return [item.title for item in self.items]

    def start(self) -> Device:
        self.receive.start()
        self.assertTrue(wait_until(self.receive.changed, lambda: self.receive.state == "receiving"))
        return Device(str(self.receive.address))

    def stop(self) -> None:
        self.receive.stop()
        self.assertTrue(wait_until(self.receive.changed, lambda: self.receive.state == "idle"))

    def send(self, device: Device, name: str, data: bytes, count: int = 1) -> None:
        expected = len(self.items) + count
        self.assertEqual(device.send(name, data), 201)
        self.assertTrue(wait_until(self.receive.itemsChanged, lambda: len(self.items) == expected))

    def stages(self) -> list[Path]:
        return list((self.root / "playlist_media").glob("receive-*"))

    def test_media_becomes_a_managed_asset_that_outlives_the_link(self):
        device = self.start()
        self.assertTrue(str(self.receive.qr).startswith("data:image/png"))
        self.send(device, "Foto da congregação.png", png())
        self.send(device, "Song.wav", Path(audio_file(self.root / "a.wav").toLocalFile()).read_bytes())
        self.stop()
        self.assertEqual((self.receive.address, self.receive.qr), ("", ""))
        self.assertEqual(self.titles(), ["Foto da congregação", "Song"])
        for item in self.items:
            assert item.node
            path = Path(item.node.path)
            self.assertEqual(path.parent, self.root / "playlist_media" / "assets")
            self.assertTrue(path.is_file())
        self.assertFalse(self.stages())
        self.assertFalse(self.receive.running)

    def test_pages_and_playlists_become_individual_items(self):
        source = self.root / "Outline.pdf"
        writer = QPdfWriter(str(source))
        painter = QPainter(writer)
        painter.drawText(100, 100, "One")
        writer.newPage()
        painter.drawText(100, 100, "Two")
        painter.end()
        device = self.start()
        self.send(device, "Outline.pdf", source.read_bytes(), 2)
        picture = self.root / "picture.png"
        picture.write_bytes(png())
        document = dict(
            name="List",
            sections=[dict(id="s", title="Section", color="#336699")],
            markers=[],
            items=[
                dict(id=key, title=key, type="image", url=str(picture), section_id="s") for key in ("a", "b")
            ],
        )
        path = self.root / "List.solinplaylist"
        transfer.export_native_playlist(document, path)
        self.send(device, "List.solinplaylist", path.read_bytes(), 2)
        self.assertEqual(self.titles(), ["Outline · 1", "Outline · 2", "a", "b"])
        self.assertFalse(self.stages())

    def test_unreadable_file_is_reported_without_an_item(self):
        device = self.start()
        self.assertEqual(device.send("broken.png", b"not a picture"), 201)
        self.assertTrue(wait_until(self.receive.itemsChanged, lambda: bool(self.receive.rejected)))
        self.assertEqual(self.receive.rejected, ["broken.png"])
        self.assertFalse(self.items or self.stages())
        self.receive.dismissRejected()
        self.assertFalse(self.receive.rejected)

    def test_publication_waits_for_a_choice_and_is_replaced_by_the_chosen_media(self):
        device = self.start()
        data = build_catalog_jwpub(self.root / "source.jwpub").read_bytes()
        self.send(device, "a.png", png())
        self.send(device, "Workbook.jwpub", data)
        self.send(device, "b.png", png(0xFF000000))
        self.assertFalse(self.ingest.busy)
        self.assertEqual(self.receive.addable, 2)
        key = self.items[1].key
        publication = require_type(self.ingest.publication, PublicationController)
        self.receive.open(key)
        self.assertTrue(wait_until(publication.changed, lambda: not bool(publication.busy)))
        self.assertEqual(publication.error, "")
        publication.cancel()
        self.assertFalse(self.ingest.busy)
        self.assertEqual(self.titles(), ["a", "Workbook", "b"])
        self.receive.open(key)
        self.assertTrue(wait_until(publication.changed, lambda: not bool(publication.busy)))
        publication.selectAll(True)
        publication.confirm()
        self.assertTrue(wait_until(self.receive.itemsChanged, lambda: "Workbook" not in self.titles()))
        self.assertEqual((self.titles()[0], self.titles()[-1]), ("a", "b"))
        self.assertGreater(len(self.items), 2)
        self.assertTrue(wait_until(self.receive.idle, lambda: not self.stages()))

    def test_items_are_marked_added_only_after_the_destination_saves(self):
        device = self.start()
        self.send(device, "a.png", png())
        self.send(device, "b.png", png(0xFF000000))
        self.playlists.create("Existing", ())
        wait_for_signal(self.playlists.saved)
        tree = require_type(self.playlists.current, MediaTree)
        self.assertTrue(wait_until(tree.stateChanged, lambda: bool(tree.ready)))

        self.receive.add(self.items[0].key)
        self.ingest.cancel()
        self.receive.add(self.items[0].key)
        self.ingest.send(tree.context, "")
        self.assertFalse(self.items[0].added)
        self.assertTrue(wait_until(self.receive.itemsChanged, lambda: self.items[0].added))
        self.assertEqual([node.title for node in tree.tree.nodes], ["a"])
        self.assertEqual(self.receive.addable, 1)

        self.receive.addAll()
        self.ingest.send("", "New")
        self.assertTrue(wait_until(self.receive.itemsChanged, lambda: self.items[1].added))
        created = require_type(self.playlists.current, MediaTree)
        self.assertTrue(wait_until(created.stateChanged, lambda: bool(created.ready)))
        self.assertEqual([node.title for node in created.tree.nodes], ["b"])
        self.receive.addAll()
        self.assertFalse(self.ingest.busy)

    def test_failed_save_leaves_the_item_available(self):
        device = self.start()
        self.send(device, "a.png", png())
        self.receive.add(self.items[0].key)
        self.ingest.send("", " ")
        self.assertTrue(wait_until(self.playlists.changed, lambda: not self.playlists.busy))
        self.assertFalse(self.items[0].added)

    def test_remove_can_be_undone_in_place(self):
        device = self.start()
        for index in range(3):
            self.send(device, f"{index}.png", png(0xFF000000 + index))
        key = self.items[1].key
        self.receive.remove(key)
        self.assertEqual(self.titles(), ["0", "2"])
        self.assertEqual(self.receive.removedTitle, "1")
        self.assertEqual(self.receive.undo(), key)
        self.assertEqual(self.titles(), ["0", "1", "2"])
        self.assertEqual(self.receive.undo(), "")

    def test_item_is_projected_without_a_destination(self):
        device = self.start()
        self.send(device, "a.png", png())
        spy = QSignalSpy(self.receive.presented)
        self.receive.open(self.items[0].key)
        self.assertEqual(spy.count(), 1)
        player = self.session.player
        self.assertTrue(wait_until(player.trackChanged, lambda: player.service.current is not None))
        current = player.service.current
        assert current
        self.assertEqual(current.title, "a")

    def test_arrivals_are_unseen_until_the_page_is_open(self):
        device = self.start()
        self.send(device, "a.png", png())
        self.assertTrue(self.receive.unseen)
        self.receive.setVisible(True)
        self.assertFalse(self.receive.unseen)
        self.send(device, "b.png", png())
        self.assertFalse(self.receive.unseen)

    def test_inactivity_counts_only_while_nobody_is_looking_or_sending(self):
        timer = self.receive._inactivity
        self.receive.setVisible(True)
        device = self.start()
        self.assertFalse(timer.isActive())
        self.receive.setVisible(False)
        self.assertTrue(timer.isActive())
        connection = device.begin("a.png", 100, b"x")
        self.assertTrue(wait_until(self.receive.progressChanged, lambda: self.receive.uploading == 1))
        self.assertEqual(self.receive.fileName, "a.png")
        self.assertFalse(timer.isActive())
        self.assertIn("receive", self.session.interruptionReasons())
        connection.close()
        self.assertTrue(wait_until(self.receive.progressChanged, lambda: not self.receive.uploading))
        self.assertTrue(timer.isActive())
        self.assertNotIn("receive", self.session.interruptionReasons())
        timer.setInterval(0)
        timer.start()
        self.assertTrue(wait_until(self.receive.changed, lambda: self.receive.state == "idle"))
        self.assertEqual(self.receive.notice, "inactive")

    def test_lost_network_stops_instead_of_moving_the_link(self):
        # Only the selected address is bound: macOS has no second loopback address.
        with network("127.0.0.2", HOST) as found:
            other, chosen = found
            self.receive.setVisible(True)
            self.assertTrue(wait_until(self.receive.changed, lambda: len(self.receive._networks) == 2))
            self.assertEqual(self.receive.network, other.selection_key)
            self.receive.selectNetwork(chosen.selection_key)
            self.assertEqual(self.start().host, HOST)
            self.receive.selectNetwork(other.selection_key)
            self.assertEqual(self.receive.network, chosen.selection_key)
            found.remove(chosen)
            self.receive._refresh()
            self.assertTrue(wait_until(self.receive.changed, lambda: self.receive.state == "idle"))
            self.assertEqual(self.receive.notice, "network")
            found.append(chosen)
            self.start()
            self.assertEqual(self.receive.notice, "")

    def test_start_reports_a_missing_network_and_can_be_retried(self):
        interface = self.found.pop()
        with patch("solin.features.receive.presenter._networks", lambda: ((), "")):
            self.receive.start()
            self.assertTrue(wait_until(self.receive.changed, lambda: self.receive.state == "idle"))
        self.assertEqual(self.receive.notice, "offline")
        with patch("solin.features.receive.presenter._networks", lambda: ((interface,), "")):
            self.start()

    def test_leaving_the_profile_during_an_upload_or_a_start_releases_everything(self):
        device = self.start()
        connection = device.begin("a.png", 10_000, b"x")
        self.assertTrue(wait_until(self.receive.progressChanged, lambda: self.receive.uploading == 1))
        self.session.retire()
        self.assertTrue(wait_until(self.session.activityChanged, lambda: not self.receive.running))
        connection.close()
        self.assertFalse(self.stages())
        self.receive.start()
        self.assertFalse(self.receive.running)

    def test_startup_removes_uploads_left_by_a_crash(self):
        device = self.start()
        self.send(device, "Workbook.jwpub", b"PK\x03\x04")
        self.send(device, "a.png", png())
        self.session.shutdown()
        self.assertEqual(len(self.stages()), 1)
        other = self.root / "playlist_media" / "other"
        other.mkdir()
        collect(self.database)
        self.assertFalse(self.stages())
        self.assertFalse(list((self.root / "playlist_media" / "assets").iterdir()))
        self.assertTrue(other.is_dir())

    def test_cancelled_preparation_leaves_no_stage(self):
        entered, release = Event(), Event()
        real = pipeline.prepare

        def slow(*args):
            entered.set()
            release.wait(5)
            return real(*args)

        device = self.start()
        with patch.object(pipeline, "prepare", slow):
            self.assertEqual(device.send("a.png", png()), 201)
            self.assertTrue(wait_until(self.receive.progressChanged, lambda: bool(self.receive.transferring)))
            # The upload itself may still count as a transfer while its result is queued.
            self.assertTrue(wait_until(self.receive.progressChanged, lambda: not self.receive.uploading))
            self.assertTrue(entered.wait(5))
            self.receive.close()
            release.set()
            self.receive.shutdown()
        self.assertFalse(self.items or self.stages())

    def test_unsupported_playlist_entries_are_left_out(self):
        node = Node("x", "media", "Unknown")
        with patch.object(pipeline, "prepare", lambda *_: pipeline.Batch("x", (node,), False)):
            device = self.start()
            device.send("x.jwlplaylist", b"x")
            self.assertTrue(wait_until(self.receive.itemsChanged, lambda: bool(self.receive.rejected)))
        self.assertFalse(self.items)
