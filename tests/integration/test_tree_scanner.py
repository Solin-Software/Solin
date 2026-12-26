import subprocess
import sys
import tempfile
import unittest
import wave
from collections.abc import Callable
from pathlib import Path
from threading import Event
from unittest.mock import patch

from PySide6.QtCore import QObject, QThread
from PySide6.QtGui import QGuiApplication, QImage
from PySide6.QtTest import QSignalSpy

from solin.core.media import probe
from solin.core.media.extraction import process
from solin.core.media.extraction.protocol import ImagePolicy, Metadata
from solin.features.media_tree import scanner
from solin.features.media_tree.scanner import ScannedFile, TreeScanner
from tests.support.qml import require_type
from tests.support.qt import dispose, owned
from tests.support.signals import wait_for_signal


class TreeScannerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self) -> None:
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.owner = owned(self, QObject())
        self.scanner = TreeScanner(self.owner)
        self.addCleanup(self.scanner.shutdown)
        self.scanned = QSignalSpy(self.scanner.finished)
        self.checked = QSignalSpy(self.scanner.checked)
        self.states: list[bool] = []
        self.scanner.busyChanged.connect(self.record_state)

    def record_state(self) -> None:
        self.states.append(require_type(self.scanner.busy, bool))

    @unittest.skipUnless(process.executable().is_file(), "Requires the prepared FFmpeg runtime")
    def test_mixed_batch_preserves_original_paths_order_duplicates_and_milliseconds(self) -> None:
        image = self.folder / "Café #1.png"
        pixels = QImage(16, 16, QImage.Format.Format_RGB32)
        pixels.fill(0)
        self.assertTrue(pixels.save(str(image)))
        audio = self.folder / "short.wav"
        with wave.open(str(audio), "wb") as stream:
            stream.setparams((1, 2, 8000, 0, "NONE", ""))
            stream.writeframes(bytes(4000))
        video = self.folder / "silent.y4m"
        # Five 16x16 YUV420 frames at four frames per second.
        video.write_bytes(b"YUV4MPEG2 W16 H16 F4:1 Ip A1:1 C420jpeg\n" + (b"FRAME\n" + bytes(384)) * 5)
        broken = self.folder / "broken.png"
        broken.write_bytes(b"invalid")
        truncated = self.folder / "partial.png"
        truncated.write_bytes(image.read_bytes()[:36])
        subtitle = self.folder / "captions.srt"
        subtitle.write_bytes(b"1\n00:00:01,000 --> 00:00:02,000\nHello world\n\n")
        nested = self.folder / "nested"
        nested.mkdir()
        paths = (
            str(nested / ".." / image.name),
            str(broken),
            str(audio),
            str(truncated),
            str(nested),
            "https://example.invalid/file.mp4",
            str(video),
            str(subtitle),
            str(self.folder / "missing"),
            str(image),
        )
        self.scanner.start(paths)
        self.assertTrue(self.scanner.busy)
        wait_for_signal(self.scanner.finished)
        picture = ScannedFile(str(image), image.stem, "image")
        self.assertEqual(
            self.scanned.at(0),
            [
                (
                    picture,
                    ScannedFile(str(audio), audio.stem, "audio", 250),
                    ScannedFile(str(video), video.stem, "video", 1250),
                    picture,
                ),
                6,
            ],
        )
        self.assertEqual(self.states, [True, False])
        self.assertEqual(self.checked.count(), 0)

    def test_scans_metadata_only_on_worker_and_keeps_embedded_titles(self) -> None:
        paths = (self.folder / "song.wav", self.folder / "silent.mp4")
        for path in paths:
            path.touch()
        requests: list[tuple[Path, ImagePolicy, QThread]] = []

        def extract(path: Path, *, policy: ImagePolicy, cancelled: Callable[[], bool]) -> Metadata:
            requests.append((path, policy, QThread.currentThread()))
            return Metadata("Title", 2150, path == paths[1], None)

        with patch.object(probe, "extract", extract):
            self.scanner.start(tuple(map(str, paths)))
            wait_for_signal(self.scanner.finished)
        self.assertEqual(
            [(path, policy) for path, policy, _ in requests], [(p, ImagePolicy.NONE) for p in paths]
        )
        self.assertNotIn(self.scanner.thread(), [thread for _, _, thread in requests])
        self.assertEqual(
            self.scanned.at(0),
            [
                (
                    ScannedFile(str(paths[0]), "Title", "audio", 2150),
                    ScannedFile(str(paths[1]), "Title", "video", 2150),
                ),
                0,
            ],
        )

    def test_check_tracks_file_revisions_off_thread_and_preserves_keys(self) -> None:
        present = self.folder / "empty.mp4"
        present.touch()
        missing = str(self.folder / "absent" / ".." / "missing.png")
        threads: list[QThread] = []
        revision = scanner.revision

        def version(path: str) -> str | None:
            threads.append(QThread.currentThread())
            return revision(path)

        with patch.object(scanner, "revision", version):
            self.scanner.check((missing, str(present), str(self.folder), missing))
            self.scanner.start((str(present),))
            wait_for_signal(self.scanner.checked)
        self.assertTrue(threads)
        self.assertNotIn(self.scanner.thread(), threads)
        absent, versions = self.checked.at(0)
        self.assertEqual(absent, {missing, str(self.folder)})
        self.assertEqual(versions[str(present)].signature, revision(str(present)))
        self.assertEqual(self.states, [True, False])
        self.assertEqual(self.scanned.count(), 0)

    def test_cancel_in_flight_discards_batch_and_allows_reuse(self) -> None:
        reading, release = Event(), Event()
        self.addCleanup(release.set)

        def read(path: str) -> ScannedFile:
            reading.set()
            if not release.wait(5):
                raise AssertionError("Scanner blocked the caller")
            return ScannedFile(path, "image", "image")

        with patch.object(scanner, "read_file", read):
            self.scanner.start(("one", "two"))
            self.assertTrue(reading.wait(5))
            self.scanner.cancel()
            self.scanner.cancel()
            self.scanner.check(("missing",))
            self.assertTrue(self.scanner.busy)
            release.set()
            wait_for_signal(self.scanner.busyChanged)
        self.assertEqual(self.scanned.count(), 0)
        self.assertEqual(self.checked.count(), 0)
        self.scanner.check(())
        wait_for_signal(self.scanner.checked)
        self.assertEqual(self.checked.at(0), [set(), {}])
        self.assertEqual(self.states, [True, False, True, False])

    def stall_extractor(self) -> tuple[Event, list[subprocess.Popen[bytes]]]:
        ready = Event()
        children: list[subprocess.Popen[bytes]] = []

        def start(command: list[str], **kwargs) -> subprocess.Popen[bytes]:
            child = subprocess.Popen[bytes](
                [sys.executable, "-I", "-c", "import sys; sys.stdin.read()"], **kwargs
            )
            children.append(child)
            ready.set()
            return child

        self.enterContext(patch.object(process, "Popen", start))
        return ready, children

    def test_probe_timeout_rejects_only_the_stalled_file(self) -> None:
        stalled = self.folder / "stalled.mp4"
        stalled.touch()
        image = self.folder / "next.png"
        pixels = QImage(8, 8, QImage.Format.Format_RGB32)
        pixels.fill(0)
        self.assertTrue(pixels.save(str(image)))
        _, children = self.stall_extractor()
        with patch.object(process, "_TIMEOUT", 0.5):
            self.scanner.start((str(stalled), str(image)))
            wait_for_signal(self.scanner.finished)
        self.assertEqual(len(children), 1)
        self.assertIsNotNone(children[0].returncode)
        self.assertEqual(self.scanned.at(0), [(ScannedFile(str(image), image.stem, "image"),), 1])

    def test_cancel_reaps_the_helper_before_the_probe_deadline(self) -> None:
        ready, children = self.stall_extractor()
        stalled = self.folder / "stalled.mp4"
        stalled.touch()
        self.scanner.start((str(stalled), str(stalled)))
        self.assertTrue(ready.wait(5))
        self.scanner.cancel()
        wait_for_signal(self.scanner.busyChanged)
        self.assertEqual(len(children), 1)
        self.assertIsNotNone(children[0].returncode)
        self.assertEqual(self.scanned.count(), 0)

    def test_owner_destruction_wakes_probe_and_joins_worker_without_publication(self) -> None:
        owner = QObject()
        service = TreeScanner(owner)
        done = QSignalSpy(service.finished)
        ready, children = self.stall_extractor()
        stalled = self.folder / "stalled.mp4"
        stalled.touch()

        service.start((str(stalled),))
        worker = service._scan
        assert worker is not None
        try:
            self.assertTrue(ready.wait(5))
        finally:
            dispose(owner)
        self.assertIsNotNone(children[0].returncode)
        self.assertTrue(worker.isFinished())
        self.app.processEvents()
        self.assertEqual(done.count(), 0)

    def test_cancel_during_idle_notification_vetoes_pending_result(self) -> None:
        def retire() -> None:
            if not self.scanner.busy:
                self.scanner.busyChanged.disconnect(retire)
                self.scanner.cancel()
                self.scanner.start(())

        self.scanner.busyChanged.connect(retire)
        self.scanner.check(("missing",))
        wait_for_signal(self.scanner.finished)
        self.assertEqual(self.checked.count(), 0)
        self.assertEqual(self.scanned.at(0), [(), 0])
        self.assertEqual(self.states, [True, False, True, False])

    def test_cancel_vetoes_queued_check_and_shutdown_vetoes_queued_scan(self) -> None:
        self.scanner.check(("missing",))
        worker = self.scanner._scan
        assert worker is not None
        self.assertTrue(worker.wait(5000))
        self.scanner.cancel()
        wait_for_signal(self.scanner.busyChanged)
        self.scanner.start(())
        worker = self.scanner._scan
        assert worker is not None
        self.assertTrue(worker.wait(5000))
        self.scanner.shutdown()
        self.scanner.shutdown()
        self.scanner.start(("file",))
        self.scanner.check(("missing",))
        self.app.processEvents()
        self.assertEqual(self.states, [True, False, True, False])
        self.assertEqual(self.scanned.count(), 0)
        self.assertEqual(self.checked.count(), 0)
