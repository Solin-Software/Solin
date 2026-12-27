"""Generated images use the session's destination, placement and managed media lifecycle."""

import unittest
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, get_ident
from unittest.mock import patch

from PySide6.QtCore import QObject, QUrl
from PySide6.QtGui import QGuiApplication, QImage
from PySide6.QtTest import QSignalSpy

from solin.core.jw.language_catalog import LanguageCatalog
from solin.core.media.pages import SingleImage
from solin.features.ingest.assets import collect, promote_asset
from solin.features.ingest.controller import Ingest
from solin.features.ingest.publication import PublicationController
from solin.features.linked_folders.presenter import LinkedFolders
from solin.features.media_tree.controller import MediaTree
from solin.features.media_tree.domain import Node
from solin.features.media_tree.repository import TreeCommand
from solin.features.meetings import publication
from solin.features.playlists.presenter import Playlists
from solin.features.profiles.model import ProfileData
from solin.features.profiles.repository import ProfileRepository
from solin.features.profiles.session import ProfileSession
from solin.features.profiles.worker import StorageWorker
from tests.support.playback import simulate_playback
from tests.support.qml import require_type
from tests.support.qt import owned
from tests.support.signals import wait_for_signal, wait_until


def slide(index: int) -> QImage:
    image = QImage(32, 18, QImage.Format.Format_ARGB32)
    image.fill(0xFF000000 + index)
    return image


@dataclass(frozen=True)
class Pages:
    count: int
    draw: Callable[[int], QImage] = slide

    def title(self, index: int) -> str:
        return f"Page {index + 1}"

    def render(self, index: int) -> QImage:
        return self.draw(index)


class ImageIngestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        simulate_playback(self)
        self.database = Path(self.enterContext(TemporaryDirectory())).resolve() / "profiles.db"
        with closing(ProfileRepository(self.database)) as store:
            self.profile = store.create("Test")
        owner = owned(self, QObject())
        worker = StorageWorker(self.database, owner)
        worker.start()
        self.addCleanup(worker.finish)
        languages = LanguageCatalog(worker.database.parent / "cache", owner)
        self.addCleanup(languages.tasks.shutdown)
        self.session = ProfileSession(self.profile, ProfileData(), worker, owner, languages)
        self.addCleanup(self.session.shutdown)
        self.ingest = require_type(self.session.ingest, Ingest)
        self.playlists = require_type(self.session.playlists, Playlists)
        self.image = QImage(32, 18, QImage.Format.Format_ARGB32)
        self.image.fill(0x804080FF)

    def playlist(self) -> MediaTree:
        self.playlists.create("Slides", (Node("intro", "section", "Intro"), Node("end", "section", "End")))
        wait_for_signal(self.playlists.saved)
        tree = require_type(self.playlists.current, MediaTree)
        self.assertTrue(wait_until(tree.stateChanged, lambda: bool(tree.ready)))
        return tree

    def test_snapshot_survives_reopening_and_is_placed_in_the_selected_section(self):
        tree = self.playlist()
        destination = QSignalSpy(self.ingest.chooseDestination)
        position = QSignalSpy(self.ingest.choosePosition)
        expected = self.image.copy()
        title = "Opening / closing: 2026"
        self.ingest.offer_images(SingleImage(self.image, title))
        self.image.fill(0)
        self.assertEqual(destination.count(), 1)
        self.ingest.send(tree.context, "")
        self.assertEqual(position.count(), 1)
        self.ingest.insert("end", False)
        wait_for_signal(tree.saved)
        self.assertFalse(self.ingest.busy)
        with closing(ProfileRepository(self.database)) as store:
            saved = store.tree(TreeCommand(self.profile, tree.context))
        (node,) = (node for node in saved.nodes if node.kind == "media")
        self.assertEqual((node.parent, node.title, node.media_type), ("end", title, "image"))
        path = Path(node.path)
        self.assertEqual(path.parent, self.database.parent / "playlist_media" / "assets")
        self.assertEqual(path.suffix, ".png")
        collect(self.database)
        self.assertEqual(QImage(node.path), expected)

    def test_batch_waits_for_one_position_then_inserts_in_order_with_tree_duplicate_policy(self):
        tree = self.playlist()
        destination = QSignalSpy(self.ingest.chooseDestination)
        position = QSignalSpy(self.ingest.choosePosition)
        imported = QSignalSpy(tree.imported)
        calls: list[tuple[int, int]] = []

        def draw(index: int) -> QImage:
            calls.append((index, get_ident()))
            return slide((3, 1, 3, 2)[index])

        self.ingest.offer_images(Pages(4, draw))
        self.ingest.send(tree.context, "")
        self.ingest.send("", "Stale")
        self.assertFalse(calls)
        self.assertFalse(self.ingest.working)
        self.ingest.insert("end", False)
        self.ingest.insert("intro", False)
        wait_for_signal(tree.saved)
        self.assertEqual((destination.count(), position.count(), imported.count()), (1, 1, 1))
        self.assertEqual(imported.at(0), [3, 1, 0])
        self.assertEqual([index for index, _ in calls], list(range(4)))
        self.assertTrue(all(thread != get_ident() for _, thread in calls))
        nodes = [n for n in tree.tree.nodes if n.kind == "media"]
        self.assertEqual([n.title for n in nodes], ["Page 1", "Page 2", "Page 4"])
        self.assertTrue(all(n.parent == "end" for n in nodes))
        self.assertEqual([QImage(n.path) for n in nodes], [slide(i) for i in (3, 1, 2)])
        self.ingest.offer_images(Pages(2, lambda index: slide(index + 1)))
        self.ingest.send(tree.context, "")
        self.ingest.insert("intro", False)
        wait_for_signal(tree.saved)
        self.assertEqual(imported.at(1), [0, 2, 0])
        self.assertEqual([n for n in tree.tree.nodes if n.kind == "media"], nodes)

    def test_new_playlist_deduplicates_and_ignores_reentrant_destination_confirmation(self):
        self.ingest.offer_images(Pages(3, lambda index: slide(index % 2)))

        def resend():
            if self.ingest.busy and not self.ingest.working:
                self.ingest.send("", "Stale")

        self.ingest.changed.connect(resend)
        self.ingest.send("", "Slides")
        wait_for_signal(self.playlists.saved)
        (entry,) = self.playlists.items.values()
        self.assertEqual((entry.name, entry.count), ("Slides", 2))
        self.assertFalse(self.ingest.busy)

    def test_rejected_playlist_write_never_replaces_the_existing_playlist(self):
        tree = self.playlist()
        saved = QSignalSpy(self.playlists.saved)
        self.ingest.offer_images(Pages(2))
        self.ingest.send("", "Slides")
        wait_for_signal(self.playlists.saved)
        self.assertEqual(saved.at(0), [False])
        self.assertFalse(self.ingest.busy)
        self.assertEqual(list(self.playlists.items), [tree.context])
        self.assertFalse(tree.tree.paths)

    def test_cancelling_either_choice_leaves_no_media(self):
        tree = self.playlist()
        self.ingest.offer_images(SingleImage(self.image, "First"))
        self.ingest.cancel()
        self.ingest.offer_images(SingleImage(self.image, "Second"))
        self.ingest.send(tree.context, "")
        self.ingest.cancel()
        self.assertFalse(self.ingest.busy)
        self.assertFalse(tree.tree.paths)
        self.assertFalse((self.database.parent / "playlist_media").exists())

    def test_late_publication_selection_cannot_start_an_image_offer(self):
        self.ingest.offer_images(Pages(2))
        self.ingest.selectPublication(QUrl.fromLocalFile(str(self.database.with_suffix(".jwpub"))))
        self.assertFalse(require_type(self.ingest.publication, PublicationController).active)
        self.assertFalse(self.ingest.working)
        self.ingest.send("", "Slides")
        wait_for_signal(self.playlists.saved)
        (entry,) = self.playlists.items.values()
        self.assertEqual(entry.count, 2)

    def test_position_confirmed_after_session_freeze_cannot_start_rendering(self):
        tree = self.playlist()
        self.ingest.offer_images(Pages(2))
        self.ingest.send(tree.context, "")
        self.session.freeze(True)
        self.ingest.insert("end", False)
        self.assertFalse(self.ingest.busy)
        self.assertFalse(self.ingest.running)
        self.assertFalse(tree.tree.paths)

    def test_cancel_from_progress_does_not_resolve_a_stale_destination(self):
        failed = QSignalSpy(self.ingest.failed)

        def cancel_on_start():
            if self.ingest.working:
                self.ingest.cancel()
                self.ingest.offer_images(SingleImage(self.image, "Next"))

        self.ingest.changed.connect(cancel_on_start)
        self.ingest.offer_images(SingleImage(self.image, "First"))
        self.ingest.send("removed", "")
        self.assertTrue(self.ingest.busy)
        self.assertFalse(failed.count())

    def test_cancel_during_publication_discards_the_write_and_allows_a_new_offer(self):
        started, release = Event(), Event()

        def blocked(path: str, stage: Path, stop: Event) -> str:
            started.set()
            if not release.wait(5):
                raise TimeoutError
            return promote_asset(path, stage, stop)

        with patch("solin.features.ingest.pipeline.promote_asset", blocked):
            self.ingest.offer_images(SingleImage(self.image, "First"))
            self.ingest.send("", "Cancelled")
            try:
                self.assertTrue(started.wait(5))
                self.ingest.cancel()
                self.ingest.offer_images(SingleImage(self.image, "Second"))
            finally:
                release.set()
            self.assertTrue(wait_until(self.ingest.idle, lambda: not self.ingest.running))
        self.assertFalse(self.playlists.items)
        self.assertFalse(list((self.database.parent / "playlist_media").rglob("*.png")))
        self.ingest.send("", "Saved")
        wait_for_signal(self.playlists.saved)
        (entry,) = self.playlists.items.values()
        self.assertEqual(entry.name, "Saved")
        self.assertEqual(require_type(entry.cover, Node).title, "Second")

    def test_retiring_during_render_stops_the_batch_and_removes_staged_pages(self):
        started, release = Event(), Event()
        calls: list[int] = []

        def draw(index: int) -> QImage:
            calls.append(index)
            if index == 1:
                started.set()
                if not release.wait(5):
                    raise TimeoutError
            return slide(index)

        self.ingest.offer_images(Pages(3, draw))
        self.ingest.send("", "Slides")
        try:
            self.assertTrue(started.wait(5))
            self.ingest.close()
        finally:
            release.set()
        self.assertTrue(wait_until(self.ingest.idle, lambda: not self.ingest.running))
        self.assertEqual(calls, [0, 1])
        self.assertFalse(self.playlists.items)
        self.assertFalse(list((self.database.parent / "playlist_media").iterdir()))
        self.ingest.offer_images(SingleImage(self.image, "Late"))
        self.assertFalse(self.ingest.busy)

    def test_failed_middle_page_never_commits_a_partial_batch(self):
        tree = self.playlist()
        saved = QSignalSpy(tree.saved)

        def draw(index: int) -> QImage:
            if index == 1:
                raise ValueError("Invalid page")
            return slide(index)

        self.ingest.offer_images(Pages(3, draw))
        self.ingest.send(tree.context, "")
        self.ingest.insert("end", False)
        wait_for_signal(self.ingest.failed)
        self.assertFalse(self.ingest.busy)
        self.assertFalse(saved.count())
        self.assertFalse(tree.tree.paths)
        self.assertFalse(list((self.database.parent / "playlist_media").iterdir()))

    def test_rejected_images_and_failed_encoding_leave_the_destination_unchanged(self):
        failed = QSignalSpy(self.ingest.failed)
        self.ingest.offer_images(SingleImage(QImage(), "Invalid"))
        self.assertFalse(self.ingest.busy)
        self.assertEqual(failed.count(), 1)
        self.ingest.offer_images(SingleImage(self.image, "Slide"))
        with patch.object(QImage, "save", return_value=False):
            self.ingest.send("", "Slides")
            wait_for_signal(self.ingest.failed)
        self.assertFalse(self.ingest.busy)
        self.assertFalse(self.playlists.items)
        self.assertFalse(list((self.database.parent / "playlist_media").iterdir()))

    def test_image_waits_for_unprepared_meeting(self):
        meetings = self.session.coordinator
        self.assertTrue(wait_until(meetings.cardsChanged, lambda: bool(meetings.destination_weeks())))
        key = next(key for week in meetings.destination_weeks().values() for key in week if key.kind == "wt")
        edition = publication.Publication("ready", title="Meeting")
        with patch.object(publication, "fetch", return_value=edition):
            self.ingest.offer_images(SingleImage(self.image, "Slide"))
            self.ingest.send(key.context, "")
            wait_for_signal(self.session.editSaved)
        tree = require_type(meetings.destination(key.context), MediaTree)
        (node,) = tree.tree.nodes
        self.assertEqual(node.title, "Slide")
        self.assertEqual(QImage(node.path), self.image)
        self.assertFalse(self.playlists.items)

    def test_linked_destination_owns_a_copy(self):
        folders = require_type(self.playlists.folders, LinkedFolders)
        folder = self.database.parent / "Shared" / "Slides"
        folder.mkdir(parents=True)
        folders.start()
        self.session.settings.selectLinkedFolder(QUrl.fromLocalFile(str(folder.parent)))
        self.assertTrue(wait_until(folders.changed, lambda: bool(folders.items)))
        (context,) = folders.items
        self.ingest.offer_images(SingleImage(self.image, "Slide"))
        self.ingest.send(context, "")
        self.assertTrue(wait_until(folders.changed, lambda: folders.items[context].count == 1))
        (path,) = folder.glob("*.png")
        self.assertEqual(QImage(str(path)), self.image)
        self.assertFalse(self.playlists.items)
