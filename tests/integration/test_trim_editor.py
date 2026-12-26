import os
import sys
import tempfile
import unittest
import wave
from pathlib import Path

from PySide6.QtCore import QObject
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QSignalSpy

from solin.core.media.cache import delete_cached_media, list_cached_media
from solin.core.media.catalog import MediaCatalog, download_path
from solin.core.media.engine import PlaybackEngine
from solin.core.media.paths import runtime_root
from solin.features.media_tree.trim import TrimEditor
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

    def open(self, **offsets: int) -> TrimTransport:
        self.editor.open("item", "Track", "track.mp4", "video", **offsets)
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
        first = self.open()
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
        first.report("playing", position=75, video=True)
        self.assertEqual(self.editor.positionMs, 1575)
        first.report("ended", position=6500)
        self.editor.togglePlay()
        self.assertGreater(first.epoch, clip["epoch"])
        self.assertFalse({"output", "program"} & {c["operation"] for c in first.commands})
        old_epoch = first.epoch
        second = self.open()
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

    def test_cached_audio_is_pinned_through_preview_and_released_on_close(self):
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
        self.assertFalse(delete_cached_media(catalog.database, item))
        engine.command(1, "stop")
        self.assertTrue(wait_until(engine.stateChanged, lambda: live[-1]["state"] == "stopped"))
        self.assertTrue(delete_cached_media(catalog.database, item))
