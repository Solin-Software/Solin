# pyright: strict
"""Exercise local use through the Qt supervisor, trim channel and still worker."""

import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from PySide6.QtCore import QObject
from PySide6.QtGui import QGuiApplication, QImage

from solin.core.media.cache import PlaybackLease, delete_cached_media, list_cached_media
from solin.core.media.catalog import MediaCatalog, download_path
from solin.core.media.deletion import MediaInUseError, delete_file, deletion_guard
from solin.core.media.engine import PlaybackEngine
from solin.core.media.publication_assets import PublicationAssetStore
from solin.features.media_tree.trim import TrimEditor
from solin.features.playback.queue import Track
from solin.features.playback.service import PlaybackService
from solin.features.profiles.model import ProfileData
from solin.features.profiles.preferences import Preferences
from tests.support.playback import simulate_playback
from tests.support.qt import owned
from tests.support.signals import wait_for_signal, wait_until
from tests.support.storage import create_database

# A decoder can stay paused indefinitely. Only a real release acknowledgement
# authorizes physical removal, even after stop or replacement.
_SIDECAR = """
import sys
from solin.core.media.protocol import VERSION, read_message, write_message
def send(**fields):
    write_message(sys.stdout.buffer, fields)
send(type="hello", version=VERSION, available=True)
while msg := read_message(sys.stdin.buffer):
    kind = msg["type"]
    if kind == "shutdown":
        break
    if kind == "ping":
        send(type="pong")
        continue
    if kind == "background_open":
        send(type="background_state", serial=msg["serial"], state="playing")
        continue
    epoch = msg["epoch"]
    action = msg.get("operation", kind)
    prefix = "trim_" if kind == "trim" else ""
    if action == "stop":
        send(type=prefix+"released", epoch=epoch)
    if action in ("pause", "stop", "open"):
        send(type=prefix+"state", state={"pause":"paused", "stop":"stopped", "open":"opening"}[action],
             epoch=epoch, position=0, duration=1200, videoWidth=0, videoHeight=0,
             error="", audioSilent=False)
"""


class LocalMediaTests(TestCase):
    def setUp(self) -> None:
        self.app = QGuiApplication.instance() or QGuiApplication([])
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / "source.wav"
        self.path.write_bytes(b"source")
        self.owner = owned(self, QObject())

    def engine(self) -> PlaybackEngine:
        engine = PlaybackEngine(self.owner, launch=(sys.executable, "-c", _SIDECAR))
        self.addCleanup(engine.wait_for_shutdown)
        return engine

    def test_paused_foreground_and_trim_own_independent_leases_without_a_catalog(self) -> None:
        engine = self.engine()
        states: list[str] = []

        def observed(event: dict[str, str]) -> None:
            states.append(event["state"])

        engine.stateChanged.connect(observed)
        editor = TrimEditor(self.owner, engine.trim)
        self.addCleanup(editor.shutdown)
        engine.open(1, str(self.path), 0, 1)
        engine.command(1, "pause")
        editor.open("clip", "Clip", str(self.path), "audio")
        self.assertTrue(wait_until(editor.stateChanged, lambda: bool(editor.ready)))
        self.assertTrue(wait_until(engine.stateChanged, lambda: "paused" in states))
        with self.assertRaises(MediaInUseError), deletion_guard(self.root):
            self.fail("Admitted a folder deletion during paused playback")
        engine.command(1, "stop")
        self.assertTrue(wait_until(engine.stateChanged, lambda: "stopped" in states))
        with self.assertRaises(MediaInUseError):
            delete_file(self.path)
        editor.close()
        wait_for_signal(engine.trim.stateChanged)
        delete_file(self.path)

    def test_reserved_folder_rejects_opens_and_allows_explicit_retry(self) -> None:
        engine = self.engine()
        states: list[str] = []
        music: list[str] = []

        def observed(event: dict[str, str]) -> None:
            states.append(event["state"])

        engine.stateChanged.connect(observed)

        def background(_serial: int, state: str) -> None:
            music.append(state)

        engine.backgroundChanged.connect(background)
        editor = TrimEditor(self.owner, engine.trim)
        self.addCleanup(editor.shutdown)
        with deletion_guard(self.root):
            engine.open(1, str(self.path), 0, 1)
            editor.open("clip", "Clip", str(self.path), "audio")
            engine.background_open(1, str(self.path), 0, True)
            self.assertTrue(wait_until(engine.stateChanged, lambda: bool(states)))
            self.assertTrue(wait_until(engine.backgroundChanged, lambda: bool(music)))
            self.assertTrue(wait_until(editor.stateChanged, lambda: bool(editor.failed)))
            self.assertEqual(states, ["error"])
            self.assertEqual(music, ["error"])
        engine.open(2, str(self.path), 0, 1)
        wait_for_signal(engine.stateChanged)
        self.assertEqual(states[-1], "opening")
        with self.assertRaises(MediaInUseError):
            delete_file(self.path)
        engine.shutdown()
        wait_for_signal(engine.finished)
        delete_file(self.path)

    def test_rejected_replacement_retires_previous_decoder_and_preserves_trim(self) -> None:
        engine = self.engine()
        editor = TrimEditor(self.owner, engine.trim)
        self.addCleanup(editor.shutdown)
        replacement = self.root / "reserved.wav"
        replacement.touch()
        preview = self.root / "preview.wav"
        preview.touch()
        editor.open("clip", "Clip", str(preview), "audio")
        self.assertTrue(wait_until(editor.stateChanged, lambda: bool(editor.ready)))
        engine.open(1, str(self.path), 0, 1)
        wait_for_signal(engine.stateChanged)
        with deletion_guard(replacement):
            engine.open(2, str(replacement), 0, 1)
            wait_for_signal(engine.stateChanged)
        # A subsequent state on the same pipe follows the previous decoder's release.
        engine.open(3, str(replacement), 0, 1)
        wait_for_signal(engine.stateChanged)
        delete_file(self.path)
        with self.assertRaises(MediaInUseError):
            delete_file(preview)
        self.assertTrue(editor.ready)

    def test_projected_image_survives_eviction_until_stopped(self) -> None:
        simulate_playback(self)
        service = PlaybackService(Preferences(ProfileData(), self.owner), self.owner)
        self.addCleanup(service.wait_for_shutdown)
        image = QImage(8, 8, QImage.Format.Format_RGB32)
        image.fill(0)
        source = self.root / "source.png"
        self.assertTrue(image.save(str(source)))
        store = PublicationAssetStore(create_database(self.root))
        path, _ = store.publish(source.name, source.read_bytes())
        track = Track("slide", path, "Slide", 0, "image")
        service.request((track,), track.key)
        wait_for_signal(service.stillLoaded)
        with self.assertRaises(MediaInUseError):
            store.remove(path)
        self.assertEqual(store.collect(set), [])
        service.stop()
        with deletion_guard(Path(path)):
            service.request((track,), track.key)
            self.assertTrue(wait_until(service.stateChanged, lambda: service.failed))
        self.assertTrue(store.remove(path))

    def test_direct_and_remote_download_paths_share_the_same_reservation(self) -> None:
        catalog = MediaCatalog(create_database(self.root))
        url = "https://example.invalid/music.wav"
        local = download_path(catalog.downloads, url)
        local.parent.mkdir(exist_ok=True)
        local.write_bytes(b"music")
        catalog.record_download(local, local.stat().st_size, url)
        (item,) = list_cached_media(catalog.database, lambda: False)
        lease = PlaybackLease()
        self.addCleanup(lease.release)
        with deletion_guard(local):
            for source in (url, str(local)):
                with self.assertRaises(MediaInUseError):
                    lease.acquire(catalog, source)
            self.assertFalse(delete_cached_media(catalog.database, item))
        self.assertTrue(delete_cached_media(catalog.database, item))
