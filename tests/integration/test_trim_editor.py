import os
import sys
import tempfile
import unittest
import wave
from hashlib import md5
from pathlib import Path
from threading import Semaphore
from unittest.mock import patch

from PySide6.QtCore import QObject
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QSignalSpy

from solin.core.media.cache import PlaybackLease, delete_cached_media, list_cached_media
from solin.core.media.catalog import MediaCatalog, download_path
from solin.core.media.engine import PlaybackEngine
from solin.core.media.paths import runtime_root
from solin.core.media.protocol import fixed_end_ms
from solin.features.media_tree.details import MediaDetails
from solin.features.media_tree.domain import Node
from solin.features.media_tree.trim import TrimEditor
from solin.features.playback.service import PlaybackService
from solin.features.playback.tree import tree_tracks
from solin.features.profiles.model import ProfileData
from solin.features.profiles.preferences import Preferences
from tests.support.media_http import Resource, origin
from tests.support.playback import TrimTransport, audio_file
from tests.support.qt import owned
from tests.support.signals import wait_until
from tests.support.storage import create_database


class TrimTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        parent = owned(self, QObject())
        self.transport = TrimTransport(parent)
        self.editor = TrimEditor(parent, self.transport)
        self.addCleanup(self.editor.shutdown)
        self.saved = QSignalSpy(self.editor.saveRequested)

    def open(self, *, checksum: str = "", **offsets: int) -> TrimTransport:
        self.editor.open("item", "Track", "track.mp4", "video", checksum=checksum, **offsets)
        return self.transport

    def test_preserves_untouched_ticks_and_saves_offsets_once(self):
        engine = self.open(start_trim_ticks=3_000_000_001)
        self.editor.save()
        self.assertEqual(self.saved.count(), 0)
        engine.stateChanged.emit(
            dict(
                epoch=engine.epoch,
                state="paused",
                position=300001,
                duration=4000000,
                videoWidth=640,
                videoHeight=360,
            )
        )
        self.assertFalse(self.editor.canSave)
        self.assertTrue(self.editor.setTime(False, "01:02:03.456"))
        self.editor.save()
        self.editor.save()
        self.assertEqual(self.saved.count(), 1)
        self.assertEqual(self.saved.at(0), ["item", 3_000_000_001, 2_765_440_000, 40_000_000_000])
        self.assertFalse(self.editor.active)

    def test_rebase_keeps_the_selected_endpoint_in_preview_and_after_a_start_edit(self):
        engine = self.open(
            base_duration_ticks=40_000_123, start_trim_ticks=2_500_000, end_trim_ticks=22_500_001
        )
        engine.report("paused")
        self.assertEqual(self.editor.endMs, 1750.0122)
        self.assertFalse(self.editor.canSave)
        self.editor.togglePlay()
        engine.report("ended")
        self.assertEqual(self.editor.positionMs, 1750)
        self.editor.moveHandle(True, 500)
        self.editor.save()
        self.assertEqual(self.saved.at(0), ["item", 5_000_000, 82_499_878, 100_000_000])

    def open_at_fixed_end(self) -> TrimTransport:
        engine = self.open(base_duration_ticks=100_000_000, end_trim_ticks=20_000_000)
        engine.stateChanged.emit(
            dict(epoch=engine.epoch, state="paused", position=0, duration=8000, videoWidth=0, videoHeight=0)
        )
        return engine

    def test_start_only_edit_preserves_a_fixed_end_at_decoded_eof_on_longer_reopen(self):
        engine = self.open_at_fixed_end()
        self.assertEqual((self.editor.durationMs, self.editor.endMs), (8000, 8000))
        self.assertFalse(self.editor.canSave)
        self.assertFalse(self.editor.validTime(False, "00:08.001"))
        self.assertTrue(self.editor.setTime(True, "00:01"))
        self.editor.togglePlay()
        preview = next(c for c in reversed(engine.commands) if c["operation"] == "open")
        self.assertEqual(fixed_end_ms(preview["baseDurationTicks"], preview["endTrimTicks"]), 8000)
        self.editor.save()
        _, start, tail, base = self.saved.at(0)
        self.assertEqual(start, 10_000_000)
        self.assertEqual(fixed_end_ms(base, tail), 8000)
        self.open(base_duration_ticks=base, start_trim_ticks=start, end_trim_ticks=tail).report("paused")
        self.assertEqual((self.editor.durationMs, self.editor.endMs), (10000, 8000))

    def test_end_edit_uses_the_decoded_duration_and_can_return_to_free_end(self):
        self.open_at_fixed_end()
        self.editor.moveHandle(False, 9000)
        self.assertFalse(self.editor.canSave)
        self.assertTrue(self.editor.setTime(False, "00:06"))
        self.assertTrue(self.editor.canSave)
        self.assertEqual(self.editor.endMs, 6000)
        self.editor.moveHandle(False, 8000)
        self.editor.save()
        self.assertEqual(self.saved.at(0), ["item", 0, 0, 80_000_000])

    def test_reset_can_release_a_fixed_end_at_decoded_eof(self):
        self.open_at_fixed_end()
        self.editor.reset()
        self.assertTrue(self.editor.canSave)
        self.editor.save()
        self.assertEqual(self.saved.at(0), ["item", 0, 0, 80_000_000])

    def test_free_end_follows_the_decoder_and_unreachable_cuts_fail(self):
        self.open(base_duration_ticks=40_000_000, start_trim_ticks=2_500_000).report("paused")
        self.assertEqual(self.editor.endMs, 10000)
        self.assertFalse(self.editor.canSave)
        self.open(base_duration_ticks=120_000_000, end_trim_ticks=10_000_000).report("paused")
        self.assertTrue(self.editor.failed)
        self.assertFalse(self.editor.canSave)

    def test_minimum_interval_invalid_input_and_reset(self):
        engine = self.open(end_trim_ticks=1_000_000)
        engine.report("paused")
        for invalid in ("", "-1", "nan", "00:60", "00:09.8001", "00:09.801"):
            self.assertFalse(self.editor.setTime(True, invalid))
        self.assertFalse(self.editor.canSave)
        self.assertTrue(self.editor.setTime(True, "00:09.800"))
        self.assertEqual(self.editor.property("endMs") - self.editor.property("startMs"), 100)
        self.editor.reset()
        self.editor.save()
        self.assertEqual(self.saved.at(0), ["item", 0, 0, 100_000_000])

    def test_preview_is_private_and_reopening_resets_mute_and_rejects_late_events(self):
        checksum = "a" * 32
        first = self.open(checksum=checksum)
        self.assertTrue(self.editor.muted)
        first.report("paused", video=True)
        self.editor.preview("private", 320, 240)
        self.editor.toggleMute()
        self.assertEqual(first.commands[-1]["volume"], 1)
        self.editor.setTime(True, "00:01.500")
        self.editor.setTime(False, "00:08")
        self.editor.togglePlay()
        clip = [c for c in first.commands if c["operation"] == "open"][-1]
        self.assertEqual((clip["startTrimTicks"], clip["endTrimTicks"]), (15_000_000, 20_000_000))
        self.assertEqual(clip["checksum"], checksum)
        first.report("playing", position=75, video=True)
        self.assertEqual(self.editor.positionMs, 1575)
        first.report("ended", position=6500)
        self.editor.togglePlay()
        self.assertGreater(first.epoch, clip["epoch"])
        self.assertFalse({"output", "program"} & {c["operation"] for c in first.commands})
        old_epoch = first.epoch
        second = self.open()
        self.assertFalse([c for c in second.commands if c["operation"] == "open"][-1]["checksum"])
        first.report("error", epoch=old_epoch)
        self.assertTrue(self.editor.muted)
        self.assertFalse(self.editor.failed)
        second.report("paused")
        self.assertTrue(self.editor.ready)
        self.editor.close()
        second.report("playing")
        self.assertFalse(self.editor.playing)
        self.assertEqual(self.saved.count(), 0)

    def test_unavailable_non_seekable_short_or_missing_sources_cannot_save(self):
        for duration in (0, 99):
            engine = self.open()
            engine.stateChanged.emit(
                dict(
                    epoch=engine.epoch,
                    state="paused",
                    duration=duration,
                    videoWidth=0,
                    videoHeight=0,
                    position=0,
                )
            )
            self.assertTrue(self.editor.failed)
            self.assertFalse(self.editor.ready)
        self.open().report("error")
        self.assertTrue(self.editor.failed)
        self.editor.open("item", "Title", "", "audio")
        self.assertTrue(self.editor.failed)
        self.editor.save()
        self.assertEqual(self.saved.count(), 0)


@unittest.skipUnless((runtime_root() / "pylibobs").is_dir(), "Requires prepared media runtime")
@unittest.skipIf(sys.platform.startswith("linux") and not os.getenv("DISPLAY"), "Requires X11 EGL")
class NativeTrimTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def test_shared_transport_keeps_live_playhead_and_trim_separate(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = root / "live.wav"
        with wave.open(str(path), "wb") as audio:
            audio.setparams((1, 2, 8000, 0, "NONE", ""))
            audio.writeframes(bytes(2 * 8000 * 30))
        engine = PlaybackEngine(owned(self, QObject()))
        self.addCleanup(engine.wait_for_shutdown)
        editor = TrimEditor(engine, engine.trim)
        self.addCleanup(editor.shutdown)
        states: list[dict] = []
        engine.stateChanged.connect(states.append)
        engine.open(1, str(path), 0, 1)
        engine.command(1, "pause")
        editor.open("item", "Private", str(path), "audio")
        self.assertTrue(wait_until(editor.stateChanged, lambda: bool(editor.ready), timeout_ms=20000))
        self.assertTrue(
            wait_until(engine.stateChanged, lambda: bool(states and states[-1]["state"] == "paused"))
        )
        self.assertEqual(editor.epoch, 1)
        engine.command(1, "play")
        self.assertTrue(wait_until(engine.stateChanged, lambda: states[-1]["state"] == "playing"))
        start = states[-1]["position"]
        editor.seek(29500)
        editor.togglePlay()
        self.assertTrue(wait_until(editor.stateChanged, lambda: not editor.playing))
        self.assertTrue(wait_until(engine.stateChanged, lambda: states[-1]["position"] > start))
        self.assertLess(states[-1]["position"], 29500)
        editor.open("missing", "Missing", str(root / "missing.wav"), "audio")
        self.assertTrue(wait_until(editor.stateChanged, lambda: bool(editor.failed)))
        editor.close()
        engine.command(1, "pause")
        self.assertTrue(wait_until(engine.stateChanged, lambda: states[-1]["state"] == "paused"))
        self.assertTrue(
            all(
                s["epoch"] == 1 and s["state"] in ("opening", "buffering", "paused", "playing")
                for s in states
            )
        )

    def test_playback_and_preview_bypass_a_stale_recording_at_the_same_url(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        catalog = MediaCatalog(create_database(root))
        current = root / "current.wav"
        with wave.open(str(current), "wb") as stream:
            stream.setparams((1, 2, 8000, 0, "NONE", ""))
            stream.writeframes(bytes(32000))
        resource = Resource(current.read_bytes())
        url = self.enterContext(origin({"/clip.wav": resource})) + "/clip.wav"
        stale = download_path(catalog.downloads, url)
        stale.parent.mkdir(exist_ok=True)
        audio_file(stale)
        old = md5(stale.read_bytes(), usedforsecurity=False).hexdigest()
        catalog.record_download(stale, stale.stat().st_size, url, checksum=old)
        details = MediaDetails(checksum=md5(resource.data, usedforsecurity=False).hexdigest())
        node = Node("clip", "media", "Clip", path=url, media_type="audio", details=details)
        owner = owned(self, QObject())
        player = PlaybackService(Preferences(ProfileData(), owner), owner, downloads=catalog)
        self.addCleanup(player.wait_for_shutdown)
        editor = TrimEditor(owner, player.engine.trim, downloads=catalog)
        self.addCleanup(editor.shutdown)
        player.request(tree_tracks((node,), frozenset(), "playlist", {}), node.id, start_paused=True)
        self.assertTrue(wait_until(player.stateChanged, lambda: player.state == "paused", timeout_ms=20000))
        self.assertEqual(player.duration, 2000)
        editor.open(node.id, node.title, url, node.media_type, checksum=details.checksum)
        self.assertTrue(wait_until(editor.stateChanged, lambda: bool(editor.ready)))
        self.assertEqual(editor.durationMs, 2000)
        (item,) = list_cached_media(catalog.database, lambda: False)
        self.assertTrue(delete_cached_media(catalog.database, item))

    def test_cached_audio_is_pinned_through_preview_and_released_on_close(self):
        # The supervisor can process a decoder's release before or after its stopped state.
        releases = Semaphore(0)

        class ObservedLease(PlaybackLease):
            def release(self) -> None:
                super().release()
                releases.release()

        self.enterContext(patch("solin.core.media.engine.PlaybackLease", ObservedLease))
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        catalog = MediaCatalog(create_database(root))
        url = "https://example.invalid/audio.wav"
        path = download_path(catalog.downloads, url)
        path.parent.mkdir(exist_ok=True)
        audio_file(path)
        catalog.record_download(path, path.stat().st_size, url, title="Audio")
        (item,) = list_cached_media(catalog.database, lambda: False)
        engine = PlaybackEngine(owned(self, QObject()), downloads=catalog)
        self.addCleanup(engine.wait_for_shutdown)
        editor = TrimEditor(engine, engine.trim, downloads=catalog)
        self.addCleanup(editor.shutdown)
        editor.open("track", "Audio", url, "audio")
        self.assertTrue(
            wait_until(editor.stateChanged, lambda: bool(editor.ready or editor.failed), timeout_ms=20000)
        )
        self.assertEqual(editor.durationMs, 1000)
        self.assertFalse(delete_cached_media(catalog.database, item))
        live: list[dict] = []
        engine.stateChanged.connect(live.append)
        engine.open(1, url, 0, 1)
        engine.command(1, "pause")
        self.assertTrue(wait_until(engine.stateChanged, lambda: bool(live and live[-1]["state"] == "paused")))
        events: list[dict] = []
        engine.trim.stateChanged.connect(events.append)
        editor.close()
        self.assertTrue(
            wait_until(engine.trim.stateChanged, lambda: bool(events and events[-1]["state"] == "stopped"))
        )
        self.assertTrue(releases.acquire(timeout=5), "Trim preview did not release its cached audio")
        self.assertFalse(delete_cached_media(catalog.database, item))
        engine.command(1, "stop")
        self.assertTrue(wait_until(engine.stateChanged, lambda: live[-1]["state"] == "stopped"))
        self.assertTrue(releases.acquire(timeout=5), "Playback did not release its cached audio")
        self.assertTrue(delete_cached_media(catalog.database, item))
