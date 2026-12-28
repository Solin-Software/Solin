"""Disposable session and placement targets for generated media."""

import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QObject
from PySide6.QtGui import QGuiApplication

from solin.core.jw.language_catalog import LanguageCatalog
from solin.features.ingest.controller import Ingest
from solin.features.media_tree.controller import MediaTree
from solin.features.media_tree.domain import Node
from solin.features.playlists.presenter import Playlists
from solin.features.profiles.model import ProfileData
from solin.features.profiles.repository import ProfileRepository
from solin.features.profiles.session import ProfileSession
from solin.features.profiles.worker import StorageWorker
from tests.support.playback import simulate_playback
from tests.support.qml import require_type
from tests.support.qt import owned
from tests.support.signals import wait_for_signal, wait_until


class IngestCase(unittest.TestCase):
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
        self.session.coordinator.start()
        self.ingest = require_type(self.session.ingest, Ingest)
        self.playlists = require_type(self.session.playlists, Playlists)

    def playlist(self) -> MediaTree:
        self.playlists.create("Slides", (Node("intro", "section", "Intro"), Node("end", "section", "End")))
        wait_for_signal(self.playlists.saved)
        tree = require_type(self.playlists.current, MediaTree)
        self.assertTrue(wait_until(tree.stateChanged, lambda: bool(tree.ready)))
        return tree
