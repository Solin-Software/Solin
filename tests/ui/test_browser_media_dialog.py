"""Keyboard confirmation and dismissal of offers from an untrusted page."""

import tempfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QObject, Qt, QUrl
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickWindow

from solin.bootstrap import UI
from solin.core.jw.language_catalog import LanguageCatalog
from solin.core.tasks import Tasks
from solin.features.browser.downloads import Result
from solin.features.browser.media import BrowserMedia
from solin.features.profiles.model import ProfileData
from solin.features.profiles.repository import ProfileRepository
from solin.features.profiles.session import ProfileSession
from solin.features.profiles.worker import StorageWorker
from tests.support.qml import qml, require_type
from tests.support.signals import wait_for_signal
from tests.support.window_case import WindowTestCase


class BrowserMediaDialogTests(WindowTestCase):
    def setUp(self):
        engine = QQmlApplicationEngine()
        self.addCleanup(self.dispose_engine, engine)
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        database = folder / "profiles.db"
        with closing(ProfileRepository(database)) as store:
            profile = store.create("Test")
        worker = StorageWorker(database, engine)
        languages = LanguageCatalog(worker.database.parent / "cache", engine)
        self.addCleanup(languages.tasks.shutdown)
        session = ProfileSession(profile, ProfileData(), worker, engine, languages)
        self.addCleanup(session.shutdown)
        tasks = Tasks(session)
        self.addCleanup(tasks.shutdown)
        service = BrowserMedia(session, tasks)
        self.addCleanup(service.close)
        engine.setInitialProperties({"service": service})
        engine.loadData(
            b"""
            import QtQuick
            import "browser"
            import "design"
            InteractionWindow {
                id: host
                width: 640
                height: 480
                required property var service
                property var dialog: BrowserMediaDialog { service: host.service }
            }
            """,
            QUrl.fromLocalFile(UI.as_posix() + "/"),
        )
        (root,) = engine.rootObjects()
        self.window = require_type(root, QQuickWindow)
        dialog = qml(require_type(root.property("dialog"), QObject))
        self.session, self.tasks, self.service, self.dialog = session, tasks, service, dialog
        self.folder = folder

    def test_save_and_add_releases_modal_overlay_before_destination_selection(self):
        self.assertTrue(self.service.offer("https://example.org/book.jwpub", "Book", ""))
        if not self.dialog.property("opened"):
            wait_for_signal(self.dialog.opened)
        self.assertTrue(self.window.property("popupBlocking"))
        action = require_type(self.dialog.findChild(QObject, "browserSaveAndAdd"), QObject)
        self.assertTrue(action.property("visible"))
        path = self.folder / "book.jwpub"
        calls = []

        def offered(saved: Path):
            calls.append((saved, self.dialog.property("visible"), self.window.property("popupBlocking")))

        with (
            patch("solin.features.browser.media.transfer", return_value=Result()),
            patch.object(self.session.ingest, "offer_file", offered),
        ):
            self.service.saveAs(QUrl.fromLocalFile(str(path)), True)
            wait_for_signal(self.tasks.idle)
        self.assertEqual(calls, [(path, False, False)])

    def test_confirmation_is_never_the_default_action(self):
        service, tasks, dialog = self.service, self.tasks, self.dialog
        with patch.object(self.session.player, "request") as request:
            for key in (Qt.Key.Key_Escape, Qt.Key.Key_Return, Qt.Key.Key_Tab):
                self.assertTrue(service.offer("https://example.org/media.mp4", "Video", ""))
                if not dialog.property("opened"):
                    wait_for_signal(dialog.opened)
                self.assertTrue(self.window.property("popupBlocking"))
                self.key(key)
                if key == Qt.Key.Key_Tab:
                    self.key(Qt.Key.Key_Return)
                    request.assert_called_once()
                else:
                    request.assert_not_called()
                if dialog.property("visible"):
                    wait_for_signal(dialog.closed)
                self.assertFalse(service.active)
                self.assertFalse(self.window.property("popupBlocking"))
                self.assertFalse(tasks.running)
