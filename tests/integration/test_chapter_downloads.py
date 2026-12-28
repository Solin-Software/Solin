"""Repeated chapter occurrences share verified downloads across profiles and destinations."""

import tempfile
import unittest
from dataclasses import replace
from hashlib import md5
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QObject
from PySide6.QtGui import QGuiApplication

from solin.core.jw.language_catalog import LanguageCatalog
from solin.core.media.assets.service import MediaAssetService
from solin.core.media.cache import delete_cached_media, published_download
from solin.core.media.catalog import MediaCatalog
from solin.core.media.downloads import DownloadService
from solin.features.library.downloads import SharedDownloads
from solin.features.media_tree.controller import MediaTree
from solin.features.media_tree.details import MediaDetails
from solin.features.media_tree.domain import Node, Policy
from solin.features.media_tree.operations import perform
from solin.features.media_tree.repository import TreeResult
from solin.features.media_tree.rows import TreeRows
from solin.features.meetings.mapping import sources
from solin.features.meetings.preparation import Prepared
from solin.features.meetings.presenter import Meetings
from solin.features.meetings.records import MeetingKey, Snapshot
from solin.features.meetings.storage import MeetingResult
from solin.features.meetings.weeks import MeetingWeeks
from solin.features.playlists.presenter import Playlists
from solin.features.playlists.repository import Entry
from solin.features.profiles.model import Options, ProfileData
from solin.features.profiles.preferences import Preferences
from tests.support.media_http import Resource, origin
from tests.support.qml import require_type
from tests.support.qt import owned
from tests.support.signals import wait_until
from tests.support.storage import create_database


class ChapterDownloads(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        self.db = create_database(Path(self.enterContext(tempfile.TemporaryDirectory())))
        self.catalog = MediaCatalog(self.db)
        self.owner = owned(self, QObject())
        self.assets = MediaAssetService(None)
        self.addCleanup(self.assets.close)
        self.recording = Resource(b"chapter")
        self.host = self.enterContext(origin({"/chapter.mp3": self.recording}))
        self.checksum = md5(self.recording.data, usedforsecurity=False).hexdigest()

    def playlists(self, profile):
        downloads = DownloadService(self.db, self.owner)
        self.addCleanup(downloads.shutdown)
        requests = []

        def factory(context, policy):
            tree = MediaTree(profile, context, policy, requests.append, self.owner, self.assets)
            self.addCleanup(tree.shutdown)
            return tree

        catalog = Playlists(profile, self.fail, factory, self.assets, downloads, self.catalog, self.owner)
        self.addCleanup(catalog.tasks.shutdown)
        return catalog, downloads, requests

    def playlist(self, profile, url, checksum):
        catalog, downloads, requests = self.playlists(profile)
        tree = self.open_list(catalog, requests, "list", url, checksum)
        self.assertFalse(downloads.running)
        return tree, downloads, catalog

    def open_list(self, catalog, requests, key, url, checksum, other_checksum=None):
        details = MediaDetails(key_symbol="nwt", language="T", book_number=43, track=3, checksum=checksum)
        chapter = Node("a", "media", "Chapter", path=url, media_type="audio", details=details)
        cut = replace(chapter, id="b", details=details.cut(10_000_000, 10_000_000, 60_000_000))
        if other_checksum:
            cut = replace(cut, details=replace(cut.details, checksum=other_checksum))
        catalog.items[key] = Entry(key, "Test", False, 2, chapter, 1)
        tree = catalog.destination(key)
        tree.completed(perform(requests.pop(), lambda command: TreeResult(command, 1, (chapter, cut))))
        self.assertTrue(wait_until(catalog.tasks.idle, lambda: not catalog.tasks.running))
        return tree

    def test_same_url_does_not_hide_a_different_recording_in_another_playlist(self):
        url = self.host + "/chapter.mp3"
        catalog, downloads, requests = self.playlists("p")
        first = self.open_list(catalog, requests, "first", url, self.checksum)
        first.requestDownload("a")
        self.assertTrue(wait_until(downloads.idle, lambda: not downloads.running))
        replacement = b"new recording"
        checksum = md5(replacement, usedforsecurity=False).hexdigest()
        second = self.open_list(catalog, requests, "second", url, checksum)
        old = require_type(first.property("rows"), TreeRows)
        new = require_type(second.property("rows"), TreeRows)
        self.assertEqual(new.downloadable("b"), url)
        self.assertFalse(old.downloadable("a"))

        # The server still supplies the first recording. A failed retry must keep it available.
        second.requestDownload("b")
        self.assertTrue(wait_until(downloads.idle, lambda: not downloads.running))
        self.assertEqual(new.downloadable("b"), url)
        self.assertFalse(old.downloadable("a"))
        self.assertEqual(Path(self.catalog.cached_path(url)).read_bytes(), self.recording.data)

        self.recording.data = replacement
        second.requestDownload("b")
        self.assertTrue(wait_until(downloads.idle, lambda: not downloads.running))
        self.assertFalse(new.downloadable("b"))
        self.assertEqual(old.downloadable("a"), url)
        self.assertEqual(Path(self.catalog.cached_path(url)).read_bytes(), replacement)

    def test_download_uses_the_selected_occurrence_and_only_marks_matching_rows_ready(self):
        url = self.host + "/chapter.mp3"
        catalog, downloads, requests = self.playlists("p")
        tree = self.open_list(catalog, requests, "mixed", url, "0" * 32, self.checksum)
        tree.requestDownload("b")
        self.assertTrue(wait_until(downloads.idle, lambda: not downloads.running))
        rows = require_type(tree.property("rows"), TreeRows)
        self.assertFalse(rows.downloadable("b"))
        self.assertEqual(rows.downloadable("a"), url)

        # A cold inspection must verify both versions regardless of their order in the tree.
        other, _, pending = self.playlists("other")
        reopened = self.open_list(other, pending, "mixed", url, self.checksum.upper(), "0" * 32)
        reloaded = require_type(reopened.property("rows"), TreeRows)
        self.assertFalse(reloaded.downloadable("a"))
        self.assertEqual(reloaded.downloadable("b"), url)
        self.assertEqual(len(self.recording.requests), 1)

    def test_verified_aliases_and_one_manual_transfer(self):
        url = self.host + "/chapter.mp3"
        tree, downloads, first = self.playlist("a", url, self.checksum)
        self.assertFalse(self.recording.requests)
        tree.requestDownload("b")
        tree.requestDownload("a")
        self.assertTrue(wait_until(downloads.idle, lambda: not downloads.running))
        path = self.catalog.cached_path(url)
        self.assertEqual(Path(path).read_bytes(), self.recording.data)
        self.assertEqual(len(self.recording.requests), 1)
        rotated = url + "?playlist"
        other, _, second = self.playlist("b", rotated, self.checksum)
        self.assertEqual(self.catalog.cached_path(rotated), path)
        self.assertFalse(require_type(other.property("rows"), TreeRows).downloadable("b"))
        for week in (7, 14):
            target = url + f"?week={week}"
            nodes = tuple(replace(n, path=target) for n in tree.tree.nodes)
            meeting, _, _, _ = self.meeting(nodes)
            self.assertFalse(require_type(meeting.property("rows"), TreeRows).downloadable("a"))
            self.assertEqual(self.catalog.cached_path(target), path)
        stale, _, _ = self.playlist("c", url, "0" * 32)
        self.assertEqual(require_type(stale.property("rows"), TreeRows).downloadable("a"), url)
        self.assertEqual(len(self.recording.requests), 1)
        cached = published_download(self.catalog, Path(path))
        assert cached is not None
        self.assertTrue(delete_cached_media(self.db, cached))
        for catalog, store, source in ((first, tree, url), (second, other, rotated)):
            catalog.removed(frozenset({path}))
            self.assertEqual(require_type(store.property("rows"), TreeRows).downloadable("b"), source)
            self.assertFalse(self.catalog.cached_path(source))

    def test_manual_playlist_download_rejects_changed_recording(self):
        url = self.host + "/chapter.mp3"
        tree, downloads, _ = self.playlist("a", url, "0" * 32)
        tree.requestDownload("b")
        self.assertTrue(wait_until(downloads.idle, lambda: not downloads.running))
        self.assertEqual(len(self.recording.requests), 1)
        self.assertFalse(self.catalog.cached_path(url))
        self.assertEqual(require_type(tree.property("rows"), TreeRows).downloadable("a"), url)

    def meeting(self, nodes):
        self.enterContext(
            patch("solin.features.meetings.preparation.prepare", return_value=Prepared("offline"))
        )
        prefs = Preferences(ProfileData(Options(media_language="E")), self.owner)
        weeks = MeetingWeeks(self.owner)
        downloads = DownloadService(self.db, self.owner)
        self.addCleanup(downloads.shutdown)
        shared = SharedDownloads(self.db, self.owner)
        self.addCleanup(shared.tasks.shutdown)
        languages = LanguageCatalog(self.db.parent, self.owner)
        self.addCleanup(languages.tasks.shutdown)
        commands, requests = [], []
        key = MeetingKey("mwb", weeks.current, "E", False)
        tree = MediaTree("p", key.context, Policy(), requests.append, self.owner, self.assets)
        self.addCleanup(tree.shutdown)
        meetings = Meetings(
            "p",
            prefs,
            weeks,
            self.db,
            self.db.parent,
            downloads,
            languages,
            commands.append,
            lambda _: tree,
            self.owner,
            shared_downloads=shared,
        )
        self.addCleanup(meetings.tasks.shutdown)
        self.addCleanup(meetings.close)
        meetings.start()
        snapshot = Snapshot(key, "", "", (), tuple(sources(nodes, {})), {}, 1, True)
        meetings.completed(MeetingResult(commands.pop(), (snapshot,)))
        self.assertIs(meetings.destination(key.context), tree)
        tree.completed(perform(requests.pop(), lambda command: TreeResult(command, 1, nodes)))
        self.assertTrue(wait_until(meetings.tasks.idle, lambda: not meetings.tasks.running))
        return tree, meetings, prefs, downloads

    def test_meeting_download_checks_the_selected_recording_when_the_url_is_shared(self):
        url = self.host + "/chapter.mp3"
        details = MediaDetails(key_symbol="nwt", language="T", book_number=43, track=3, checksum="0" * 32)
        first = Node("a", "media", "Chapter", path=url, media_type="audio", details=details)
        second = replace(first, id="b", details=replace(details, checksum=self.checksum))
        tree, meetings, prefs, downloads = self.meeting((first, second))
        tree.requestDownload("b")
        self.assertTrue(wait_until(downloads.idle, lambda: not downloads.running))
        rows = require_type(tree.property("rows"), TreeRows)
        self.assertFalse(rows.downloadable("b"))
        self.assertEqual(rows.downloadable("a"), url)
        with patch.object(downloads, "request") as request:
            prefs.setMeetingsAutoDownload(True)
            self.assertTrue(wait_until(meetings.tasks.idle, lambda: not meetings.tasks.running))
            request.assert_called_once_with(
                url, automatic=True, owner="meetings-auto", title=first.title, checksum=details.checksum
            )

    def test_meeting_additions_follow_profile_download_preference(self):
        url = self.host + "/chapter.mp3"
        details = MediaDetails(
            key_symbol="nwt", language="T", book_number=43, track=3, checksum=self.checksum
        )
        chapter = Node("a", "media", "Chapter", path=url, media_type="audio", details=details)
        nodes = (chapter, replace(chapter, id="b"))
        tree, meetings, prefs, downloads = self.meeting(nodes)
        self.assertFalse(self.recording.requests)
        with patch.object(downloads, "request") as request:
            tree.requestDownload("b")
            request.assert_called_once_with(url, title=chapter.title, checksum=self.checksum)
            request.reset_mock()
            prefs.setMeetingsAutoDownload(True)
            self.assertTrue(wait_until(meetings.tasks.idle, lambda: not meetings.tasks.running))
            request.assert_called_once_with(
                url, automatic=True, owner="meetings-auto", title=chapter.title, checksum=self.checksum
            )
