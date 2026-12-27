"""Public import paths routed through a live workspace and disposable profile."""

from pathlib import Path
from threading import Event
from unittest.mock import patch

from PySide6.QtCore import QObject, Qt, QUrl
from PySide6.QtGui import QImage

from solin.core.media.pages import ImagePages, SingleImage
from solin.features.browser.media import BrowserMedia
from solin.features.browser.presenter import Browser
from solin.features.ingest.controller import Ingest
from solin.features.ingest.publication import PublicationController
from solin.features.media_tree.controller import MediaTree
from solin.features.media_tree.trim import TrimEditor
from solin.features.playlists.presenter import Playlists
from solin.features.profiles.session import ProfileSession
from tests.support.local_publication import build_catalog_jwpub
from tests.support.media_http import Resource, origin
from tests.support.playback import Transport, audio_file, simulate_playback, start_playback
from tests.support.qml import qml, require_type
from tests.support.signals import wait_for_signal, wait_until
from tests.support.window_case import ShellCase
from tests.ui.playlist import open_playlist


class IngestTests(ShellCase):
    def setUp(self):
        simulate_playback(self)
        super().setUp()
        self.session = require_type(self.workspace.property("session"), ProfileSession)
        self.catalog = require_type(self.session.property("playlists"), Playlists)
        self.ingest = require_type(self.session.property("ingest"), Ingest)

    def send_to_new_playlist(self, pages: ImagePages) -> None:
        dialog = qml(require_type(self.window.findChild(QObject, "destinationDialog"), QObject))
        name = require_type(self.window.findChild(QObject, "destinationName"), QObject)
        self.ingest.offer_images(pages)
        self.assertTrue(wait_until(dialog.opened, lambda: dialog.property("opened")))
        name.setProperty("text", "Slides")
        dialog.accept()
        self.assertTrue(wait_until(dialog.closed, lambda: not dialog.property("visible")))

    def test_new_playlist_opens_after_single_image_destination_confirmation(self):
        image = QImage(32, 18, QImage.Format.Format_RGB32)
        image.fill(0xFF000000)
        self.send_to_new_playlist(SingleImage(image, "Slide"))
        self.assertTrue(wait_until(self.catalog.opened, lambda: self.catalog.current is not None))
        tree = require_type(self.catalog.current, MediaTree)
        self.wait_for_stack(self.stack())
        self.assertIs(self.stack().property("currentItem").property("store"), tree)

    def test_new_playlist_opens_after_batch_progress_releases_navigation(self):
        release = Event()

        class Slides:
            count = 2

            def title(self, index: int) -> str:
                return f"Slide {index + 1}"

            def render(self, index: int) -> QImage:
                if not release.wait(10):
                    raise TimeoutError
                image = QImage(32, 18, QImage.Format.Format_RGB32)
                image.fill(0xFF000000 + index)
                return image

        blocking_changed = qml(self.window).popupBlockingChanged
        try:
            self.send_to_new_playlist(Slides())
            self.assertTrue(wait_until(blocking_changed, lambda: self.window.property("popupBlocking")))
            self.assertTrue(self.ingest.working)
        finally:
            release.set()
        wait_for_signal(self.catalog.saved)
        tree = require_type(self.catalog.current, MediaTree)
        self.assertTrue(wait_until(tree.stateChanged, lambda: bool(tree.ready)))
        self.assertEqual(len(tree.tree.paths), 2)
        self.assertTrue(wait_until(blocking_changed, lambda: not self.window.property("popupBlocking")))
        self.wait_for_stack(self.stack())
        self.assertIs(self.stack().property("currentItem").property("store"), tree)

    def test_external_files_make_a_saveable_playlist_without_interrupting_playback(self):
        open_playlist(self)
        self.open_section("library")
        start_playback(self.session.player)
        old = self.session.player.epoch
        paths = tuple(audio_file(self.database.with_name(f"source{n}.wav")).toLocalFile() for n in (1, 2))
        self.session.open_files(paths)
        self.assertTrue(wait_until(self.catalog.opened, lambda: bool(self.catalog.temporary)))
        tree = require_type(self.catalog.current, MediaTree)
        self.assertTrue(wait_until(tree.stateChanged, lambda: bool(tree.ready)))
        self.assertEqual(tuple(map(Path, tree.tree.paths)), tuple(map(Path, paths)))
        self.assertEqual(self.session.player.epoch, old)
        self.catalog.change("save", "", "Saved")
        self.assertTrue(wait_until(self.catalog.saved, lambda: not self.catalog.temporary))
        self.assertTrue(all(Path(path).exists() for path in paths))
        self.wait_for_stack(self.stack())
        self.assertIs(self.stack().property("currentItem").property("store"), tree)
        self.back(Qt.FocusReason.ShortcutFocusReason)
        self.wait_for_stack(self.stack())
        self.assertFalse(self.workspace.property("hasHistory"))

    def test_publication_selection_and_offline_reference_keep_authored_order(self):
        store = open_playlist(self)
        path = build_catalog_jwpub(self.database.with_name("input.jwpub"))
        controller = require_type(self.ingest.property("publication"), PublicationController)
        with patch("solin.features.ingest.pipeline.resolve", side_effect=lambda node, _: node):
            self.assertTrue(store.addFiles([QUrl.fromLocalFile(str(path))], "", ""))
            self.assertTrue(
                wait_until(controller.changed, lambda: bool(controller.active and not controller.busy))
            )
            controller.toggle("10", "1")
            controller.toggle("10", "4")
            controller.confirm()
            self.assertTrue(wait_until(store.saved, lambda: len(store.tree.nodes) == 2))
        image = next(n for n in store.tree.nodes if n.media_type == "image")
        pending = next(n for n in store.tree.nodes if n.media_type == "video")
        self.assertTrue(Path(image.path).is_file())
        self.assertTrue(pending.pending)
        self.assertEqual(pending.details.track, 4)
        self.assertFalse(self.ingest.busy)
        self.assertTrue(path.is_file())

    def test_browser_publication_uses_destination_then_selection_then_section(self):
        store = open_playlist(self)
        for title in ("Opening", "End"):
            store.saveName("", "section", "", title, "")
            wait_for_signal(store.saved)
        source = build_catalog_jwpub(self.database.with_name("input.jwpub"))
        host = self.enterContext(origin({"/book.jwpub": Resource(source.read_bytes())}))
        browser = require_type(self.session.property("browser"), Browser)
        media = require_type(browser.property("media"), BrowserMedia)
        self.assertTrue(media.offer(host + "/book.jwpub", "", ""))
        media.saveAs(QUrl.fromLocalFile(str(self.database.with_name("book.jwpub"))), True)

        dialog = qml(require_type(self.window.findChild(QObject, "destinationDialog"), QObject))
        self.assertTrue(wait_until(dialog.opened, lambda: dialog.property("opened")))
        dialog.setProperty("playlistKey", store.context)
        dialog.accept()
        publication = require_type(self.ingest.property("publication"), PublicationController)
        self.assertTrue(
            wait_until(publication.changed, lambda: bool(publication.active and not publication.busy))
        )
        publication.toggle("10", "1")
        publication.confirm()
        place = qml(require_type(self.window.findChild(QObject, "destinationPosition"), QObject))
        self.assertTrue(wait_until(place.opened, lambda: place.property("opened")))
        position = qml(require_type(place.property("contentItem"), QObject))
        section = store.tree.nodes[-1].id
        position.setProperty("currentIndex", position.indexOfValue(section))
        self.assertEqual(position.property("currentValue"), section)
        place.accept()
        self.assertTrue(wait_until(store.saved, lambda: len(store.tree.nodes) == 3))
        image = next(n for n in store.tree.nodes if n.media_type == "image")
        self.assertEqual(image.parent, section)
        self.assertTrue(Path(image.path).is_file())

    def test_external_media_opens_preview_and_lock_rejects_a_replacement(self):
        path = audio_file(self.database.with_name("input.wav")).toLocalFile()
        self.session.open_files((path,))
        self.assertTrue(
            wait_until(self.session.player.trackChanged, lambda: bool(self.session.player.hasSession))
        )
        self.wait_for_stack(self.stack())
        self.assertEqual(self.stack().property("currentItem").property("player"), self.session.player)
        require_type(self.session.player.service.engine, Transport).report("playing")
        epoch = self.session.player.epoch
        other = audio_file(self.database.with_name("other.wav")).toLocalFile()
        self.session.open_files((other,))
        self.assertTrue(wait_until(self.ingest.changed, lambda: not self.ingest.busy))
        self.assertEqual(self.session.player.epoch, epoch)

    def test_trim_preview_and_save_leave_live_playback_untouched(self):
        store = open_playlist(self)
        self.assertTrue(store.addFiles([audio_file(self.database.with_name("edit.wav"))], "", ""))
        self.assertTrue(wait_until(store.saved, lambda: bool(store.tree.nodes)))
        (node,) = store.tree.nodes
        start_playback(self.session.player)
        live = require_type(self.session.player.service.engine, Transport)
        live.report("playing")
        epoch = self.session.player.epoch
        store.trimRequested.emit(node.id)
        editor = require_type(self.session.property("trimEditor"), TrimEditor)
        preview = live.trim
        self.assertTrue(preview.commands)
        preview.report("paused")
        self.assertTrue(editor.muted)
        editor.toggleMute()
        self.assertFalse(editor.muted)
        editor.moveHandle(True, 250)
        editor.save()
        self.assertTrue(
            wait_until(store.saved, lambda: store.tree.by_id[node.id].details.start_trim_ticks == 2500000)
        )
        self.assertEqual(self.session.player.epoch, epoch)
        self.assertTrue(self.session.player.playing)

    def test_duplicate_destination_reports_error_outside_catalog_without_changing_the_tree(self):
        store = open_playlist(self)
        clip = audio_file(self.database.with_name("copy.wav"))
        self.assertTrue(store.addFiles([clip], "", ""))
        self.assertTrue(wait_until(store.saved, lambda: bool(store.tree.nodes)))
        original = store.tree.nodes
        self.catalog.create("Test", original)
        self.assertTrue(wait_until(self.catalog.saved, lambda: not self.catalog.busy))
        feedback = self.window.findChild(QObject, "playlistFailure")
        self.assertIsNotNone(feedback)
        self.assertTrue(require_type(feedback, QObject).property("visible"))
        self.assertEqual(store.tree.nodes, original)
        self.assertEqual(len(self.catalog.items), 1)

    def test_opening_archives_and_catalog_import_share_naming_and_assets(self):
        store = open_playlist(self)
        clip = audio_file(self.database.with_name("track.wav"))
        self.assertTrue(store.addFiles([clip], "", ""))
        self.assertTrue(wait_until(store.saved, lambda: bool(store.tree.nodes)))
        path = self.database.with_name("songs.solinplaylist")
        url = QUrl.fromLocalFile(str(path))
        self.catalog.exportFile(store.context, url)
        self.assertTrue(wait_until(self.ingest.changed, lambda: not self.ingest.busy))
        self.assertTrue(path.is_file())
        self.catalog.importFiles([url])
        self.assertTrue(wait_until(self.catalog.saved, lambda: len(self.catalog.items) == 2))
        self.session.open_files((str(path), str(path)))
        self.assertTrue(wait_until(self.catalog.saved, lambda: len(self.catalog.items) == 4))
        entries = tuple(self.catalog.items.values())
        self.assertEqual(len({e.name for e in entries}), len(entries))
        self.assertFalse(any(e.temporary for e in entries))
        self.assertTrue(all(e.count == 1 and e.cover for e in entries))
        assets = {Path(e.cover.path) for e in entries if e.context != store.context and e.cover}
        self.assertEqual(len(assets), 1)
        self.assertNotIn(Path(clip.toLocalFile()), assets)
        self.assertEqual(assets.pop().read_bytes(), Path(clip.toLocalFile()).read_bytes())

    def test_filtered_send_keeps_the_origin_out_and_adds_only_to_the_confirmed_playlist(self):
        self.catalog.import_lists((("Música", ()), ("Archive", ())))
        self.assertTrue(wait_until(self.catalog.saved, lambda: len(self.catalog.items) == 2))
        origin = open_playlist(self)
        clip = audio_file(self.database.with_name("transfer.wav"))
        self.assertTrue(origin.addFiles([clip], "", ""))
        self.assertTrue(wait_until(origin.saved, lambda: bool(origin.tree.nodes)))
        origin.copyRequested.emit(origin.tree.nodes[0].id)
        dialog = qml(require_type(self.window.findChild(QObject, "destinationDialog"), QObject))
        self.assertTrue(wait_until(dialog.opened, lambda: dialog.property("opened")))
        search = require_type(self.window.findChild(QObject, "destinationSearch"), QObject)
        choices = require_type(self.window.findChild(QObject, "destinationPlaylists"), QObject)
        self.assertEqual(choices.property("count"), 2)
        search.setProperty("text", "musica")
        self.assertEqual(choices.property("count"), 1)
        self.engine.incubationController().incubateFor(1000)
        for item in self.visual_items(self.window.contentItem()):
            item.ensurePolished()
        qml(choices).forceLayout()
        choice = qml(require_type(choices.property("currentItem"), QObject))
        choice.click()
        self.assertTrue(dialog.property("canSave"))
        target = next(e for e in self.catalog.items.values() if e.name == "Música")
        self.assertEqual(dialog.property("playlistKey"), target.context)
        dialog.accept()
        self.assertTrue(
            wait_until(self.catalog.changed, lambda: self.catalog.items[target.context].count == 1)
        )
        self.assertEqual(sum(e.count for e in self.catalog.items.values()), 2)
        self.assertIs(self.catalog.current, origin)
