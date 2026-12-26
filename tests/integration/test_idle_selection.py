"""Session-only backgrounds, independently acknowledged by the projection engine."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from PySide6.QtCore import QObject, QUrl
from PySide6.QtGui import QGuiApplication

from solin.core.media.assets.service import MediaAssetService
from solin.core.media.cache import delete_cached_media, list_cached_media
from solin.core.media.catalog import MediaCatalog, download_path
from solin.features.monitors.idle import IdleScreen
from solin.features.playback.presenter import Playback
from solin.features.profiles.model import ProfileData
from solin.features.profiles.preferences import Preferences
from solin.features.profiles.repository import ProfileRepository
from solin.features.yeartext.presenter import YearText
from tests.support.playback import simulate_playback
from tests.support.qt import owned
from tests.support.signals import wait_for_signal


class SelectionTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        simulate_playback(self)
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.db = self.root / "solin.sqlite3"
        repository = ProfileRepository(self.db)
        try:
            key = repository.create("First")
        finally:
            repository.close()
        self.owner = owned(self, QObject())
        self.settings = Preferences(ProfileData(), self.owner)
        self.annual = YearText(key, self.settings, self.db, self.root, self.owner)
        self.addCleanup(self.annual.shutdown)
        self.frame = self.enterContext(patch.object(YearText, "preview", QUrl()))
        self.assets = MediaAssetService(None)
        self.addCleanup(self.assets.close)
        self.player = Playback(self.settings, self.owner, self.assets)
        self.addCleanup(self.player.wait_for_shutdown)
        self.send = self.enterContext(patch.object(self.player.engine, "set_idle"))
        self.idle = IdleScreen(self.db, self.assets, self.annual, self.player, self.owner)
        self.addCleanup(self.idle.shutdown)

    def render(self, name: str):
        self.frame.setUrl(QUrl.fromLocalFile(str(self.root / name)).toString())
        self.annual.previewChanged.emit()

    def confirm(self, error: str = "") -> int:
        revision = self.send.call_args.args[0]
        self.player.engine.idleApplied.emit(revision, error)
        return revision

    def test_deferred_background_coalesces_and_never_opens_player(self):
        self.render("fallback.png")
        self.send.assert_not_called()
        self.player.output("first", "target", 1920, 1080)
        self.render("official.png")
        first = self.confirm()
        self.assertEqual(Path(self.send.call_args.args[1]).name, "official.png")
        self.player.engine.idleApplied.emit(first, "stale")
        self.assertTrue(self.idle.busy)
        self.confirm()
        self.player.output("second", "target2", 640, 480)
        self.assertEqual(self.send.call_count, 2)
        self.assertFalse(self.player.hasSession)

    def test_change_waits_for_ack_and_only_a_lost_active_source_restores_annual(self):
        self.render("annual.png")
        self.player.output("first", "target", 640, 480)
        self.confirm()
        path = self.root / "video.mp4"
        path.touch()
        self.idle.choose(QUrl.fromLocalFile(str(path)))
        wait_for_signal(self.idle.activityChanged)
        self.assertFalse(self.idle.path)
        active = self.confirm()
        self.render("edition.png")
        failure = Mock()
        self.idle.select(str(path), "video", "Replacement", failure)
        wait_for_signal(self.idle.activityChanged)
        rejected = self.confirm("decoder")
        failure.assert_called_once()
        self.player.engine.idleFailed.emit(rejected, "late")
        self.assertEqual(self.idle.path, str(path))
        self.player.engine.idleFailed.emit(active, "lost")
        self.assertEqual(Path(self.send.call_args.args[1]).name, "edition.png")
        self.confirm()
        self.assertFalse(self.idle.path)

    def test_tree_url_requires_cached_file_and_pins_until_replaced(self):
        remote = "https://example.org/meeting.mp4"
        failed = Mock()
        self.idle.select(remote, "video", "Meeting", failed)
        wait_for_signal(self.idle.activityChanged)
        failed.assert_called_once()
        self.send.assert_not_called()
        catalog = MediaCatalog(self.db)
        path = download_path(catalog.downloads, remote)
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"video")
        catalog.record_download(path, 5, remote)
        (item,) = list_cached_media(self.db, lambda: False)
        self.idle.select(remote, "video", "Meeting")
        wait_for_signal(self.idle.activityChanged)
        self.assertEqual(self.send.call_args.args[1], str(path))
        self.confirm()
        self.idle.clear()
        self.assertFalse(delete_cached_media(self.db, item))
        self.confirm()
        wait_for_signal(self.idle.activityChanged)
        self.assertTrue(delete_cached_media(self.db, item))
