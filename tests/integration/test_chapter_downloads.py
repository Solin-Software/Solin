"""Repeated chapter occurrences share verified downloads across profiles and destinations."""

import tempfile
import unittest
from dataclasses import replace
from datetime import date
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
from solin.features.meetings.preparation import Prepared, available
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

    def playlist(self, profile, url, checksum):
        downloads = DownloadService(self.db, self.owner)
        self.addCleanup(downloads.shutdown)
        requests = []

        def factory(context, policy):
            tree = MediaTree(profile, context, policy, requests.append, self.owner, self.assets)
            self.addCleanup(tree.shutdown)
            return tree

        catalog = Playlists(profile, self.fail, factory, self.assets, downloads, self.catalog, self.owner)
        self.addCleanup(catalog.tasks.shutdown)
        details = MediaDetails(key_symbol="nwt", language="T", book_number=43, track=3, checksum=checksum)
        chapter = Node("a", "media", "Chapter", path=url, media_type="audio", details=details)
        cut = replace(chapter, id="b", details=details.cut(10_000_000, 10_000_000, 60_000_000))
        catalog.items["list"] = Entry("list", "Test", False, 2, chapter, 1)
        tree = catalog.destination("list")
        tree.completed(perform(requests.pop(), lambda command: TreeResult(command, 1, (chapter, cut))))
        self.assertTrue(wait_until(catalog.tasks.idle, lambda: not catalog.tasks.running))
        self.assertFalse(downloads.running)
        return tree, downloads, catalog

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
            key = MeetingKey("mwb", date(2026, 12, week), "E", False)
            nodes = tuple(replace(n, path=target) for n in tree.tree.nodes)
            snapshot = Snapshot(key, "", "", (), tuple(sources(nodes, {})), {}, 1, True)
            self.assertEqual(available(self.catalog, snapshot), {target: path})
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

    def test_meeting_additions_follow_profile_download_preference(self):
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
        url = self.host + "/chapter.mp3"
        details = MediaDetails(
            key_symbol="nwt", language="T", book_number=43, track=3, checksum=self.checksum
        )
        chapter = Node("a", "media", "Chapter", path=url, media_type="audio", details=details)
        nodes = (chapter, replace(chapter, id="b"))
        snapshot = Snapshot(key, "", "", (), tuple(sources(nodes, {})), {}, 1, True)
        with patch.object(downloads, "request") as request:
            meetings.completed(MeetingResult(commands.pop(), (snapshot,)))
            self.assertIs(meetings.destination(key.context), tree)
            tree.completed(perform(requests.pop(), lambda command: TreeResult(command, 1, nodes)))
            self.assertTrue(wait_until(meetings.tasks.idle, lambda: not meetings.tasks.running))
            request.assert_not_called()
            tree.requestDownload("b")
            request.assert_called_once_with(url, title=chapter.title, checksum=self.checksum)
            request.reset_mock()
            prefs.setMeetingsAutoDownload(True)
            self.assertTrue(wait_until(meetings.tasks.idle, lambda: not meetings.tasks.running))
            request.assert_called_once_with(
                url, automatic=True, owner="meetings-auto", title=chapter.title, checksum=self.checksum
            )
