"""Exercise the local worker API with generated media, independent of playback."""

import tempfile
import unittest
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import ThreadingMock, patch

from PySide6.QtCore import QBuffer, QIODevice, QSize
from PySide6.QtGui import QColor, QImage, QImageWriter

from solin.core.media.extraction import process
from solin.core.media.extraction.protocol import ImagePolicy, SilenceWindow, TerminalSilence
from solin.core.media.probe import probe_media, read_artwork


def _tagged_mp3(cover: bytes) -> bytes:
    def frame(name: bytes, content: bytes) -> bytes:
        return name + len(content).to_bytes(4) + bytes(2) + content

    # ID3v2.3 with a UTF-16 title and a front cover, followed by five silent
    # MPEG-1 Layer III frames at 128 kbps / 44.1 kHz.
    tags = frame(b"TIT2", b"\x01" + "  Canção  ".encode("utf-16"))
    tags += frame(b"APIC", b"\x00image/png\x00\x03\x00" + cover)
    size = bytes((len(tags) >> shift) & 0x7F for shift in (21, 14, 7, 0))
    return b"ID3\x03\x00\x00" + size + tags + (b"\xff\xfb\x90\x00" + bytes(413)) * 5


class MediaProbeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.worker = self.enterContext(ThreadPoolExecutor(max_workers=1))
        self.cancelled = Event()

    def artwork(self, path: Path, media_type: str) -> QImage:
        return self.worker.submit(read_artwork, path, media_type, self.cancelled.is_set).result(timeout=5)

    @unittest.skipUnless(process.executable().is_file(), "Requires the prepared FFmpeg runtime")
    def test_embedded_art_is_optional_and_does_not_turn_audio_into_video(self) -> None:
        path = self.folder / "Café #1.mp3"
        color = QColor(200, 31, 7)
        image = QImage(3, 2, QImage.Format.Format_ARGB32)
        image.fill(color)
        buffer = QBuffer()
        self.assertTrue(buffer.open(QIODevice.OpenModeFlag.WriteOnly))
        self.assertTrue(QImageWriter(buffer, b"PNG").write(image))
        path.write_bytes(_tagged_mp3(bytes(buffer.data().data())))

        info = self.worker.submit(probe_media, path).result(timeout=5)
        assert info is not None
        self.assertEqual(info.title, "Canção")
        self.assertGreater(info.duration, 0)
        self.assertFalse(info.has_video)

        decoded = self.artwork(path, "audio")
        self.assertEqual(decoded.size(), image.size())
        self.assertEqual(decoded.pixelColor(0, 0), color)

    @unittest.skipUnless(process.executable().is_file(), "Requires the prepared FFmpeg runtime")
    def test_video_frame_preserves_channels_and_is_never_an_audio_cover(self) -> None:
        path = Path(__file__).parents[1] / "fixtures/media_extract/video.mp4"
        info = self.worker.submit(probe_media, path).result(timeout=5)
        assert info is not None
        self.assertTrue(info.has_video)
        self.assertEqual(info.duration, 2000)
        self.assertTrue(self.artwork(path, "audio").isNull())
        frame = self.artwork(path, "video")
        self.assertEqual(frame.size(), QSize(32, 24))
        center = frame.pixelColor(frame.rect().center())
        self.assertGreater(center.red(), 230)
        self.assertLess(max(center.green(), center.blue()), 20)
        self.assertEqual(center.alpha(), 255)

    @unittest.skipUnless(process.executable().is_file(), "Requires the prepared FFmpeg runtime")
    def test_terminal_analysis_respects_the_window_and_missing_audio_stream(self):
        path = self.folder / "quiet ending.wav"
        with wave.open(str(path), "wb") as output:
            output.setparams((2, 2, 8000, 0, "NONE", ""))
            tone = b"\x00\x00\x00\x10"
            output.writeframes(tone * 4000 + bytes(32000) + tone * 2000 + bytes(8000))

        def analyze(source, start, end, to_eof):
            result = self.worker.submit(
                process.extract,
                source,
                policy=ImagePolicy.NONE,
                cancelled=self.cancelled.is_set,
                window=SilenceWindow(start, end, to_eof, -60),
            ).result(timeout=5)
            assert result is not None
            return result.terminal_silence

        self.assertEqual(analyze(path, 0, 2000, True), TerminalSilence(1_750_000))
        self.assertEqual(analyze(path, 0, 1200, False), TerminalSilence(500_000))
        self.assertEqual(analyze(path, 0, 1700, False), TerminalSilence(None))
        self.assertEqual(analyze(path, 1800, 2000, True), TerminalSilence(1_800_000))
        video = Path(__file__).parents[1] / "fixtures/media_extract/video.mp4"
        self.assertEqual(analyze(video, 0, 2000, True), TerminalSilence(0))

    def test_image_fits_display_bounds_after_exif_rotation(self) -> None:
        path = self.folder / "rotated.jpg"
        source = QImage(1200, 600, QImage.Format.Format_RGB32)
        source.fill(0)
        self.assertTrue(source.save(str(path)))
        self.assertEqual(self.artwork(path, "image").size(), QSize(640, 320))
        # JPEG APP1 with one little-endian TIFF orientation tag (6, 90 degrees clockwise).
        exif = bytes.fromhex(
            "FFE1 0022 457869660000 4949 2A00 08000000 0100 1201 0300 01000000 06000000 00000000"
        )
        jpeg = path.read_bytes()
        path.write_bytes(jpeg[:2] + exif + jpeg[2:])
        self.assertEqual(self.artwork(path, "image").size(), QSize(180, 360))

    def test_image_does_not_upscale_or_drop_extreme_aspect_ratios(self) -> None:
        path = self.folder / "image.png"
        for size, expected in ((QSize(7, 5), QSize(7, 5)), (QSize(1, 2000), QSize(1, 360))):
            with self.subTest(size=size):
                source = QImage(size, QImage.Format.Format_ARGB32)
                source.fill(QColor(10, 20, 30, 0))
                self.assertTrue(source.save(str(path)))
                result = self.artwork(path, "image")
                self.assertEqual(result.size(), expected)
                self.assertEqual(result.pixelColor(0, 0).alpha(), 0)

    def test_invalid_unknown_and_cancelled_artwork_is_null(self) -> None:
        path = self.folder / "invalid.jpg"
        path.write_bytes(b"broken")
        with patch.object(process, "Popen") as start:
            self.assertTrue(self.artwork(path, "image").isNull())
            self.assertTrue(self.artwork(path, "unknown").isNull())
            self.cancelled.set()
            for kind in ("image", "video", "audio"):
                self.assertTrue(self.artwork(path, kind).isNull())
            start.assert_not_called()

    def test_cancel_while_waiting_for_a_shared_slot_does_not_start_decode(self) -> None:
        path = self.folder / "image.png"
        source = QImage(8, 8, QImage.Format.Format_RGB32)
        source.fill(0)
        self.assertTrue(source.save(str(path)))
        with (
            process.extraction_slot(path, self.cancelled.is_set) as first,
            process.extraction_slot(path, self.cancelled.is_set) as second,
            patch.object(process, "Popen") as start,
        ):
            self.assertIsNotNone(first)
            self.assertIsNotNone(second)
            for kind in ("image", "audio", "video"):
                cancel = Event()
                acquire = ThreadingMock(wraps=process._SLOTS.acquire, timeout=5)
                with self.subTest(kind=kind), patch.object(process._SLOTS, "acquire", acquire):
                    task = self.worker.submit(read_artwork, path, kind, cancel.is_set)
                    try:
                        acquire.wait_until_called()
                    finally:
                        cancel.set()
                    self.assertTrue(task.result(timeout=5).isNull())
            start.assert_not_called()
        self.assertEqual(self.artwork(path, "image").size(), source.size())

    def test_missing_file_or_runtime_is_a_failed_probe(self) -> None:
        path = self.folder / "missing.wav"
        with patch.object(process, "Popen") as start:
            self.assertIsNone(self.worker.submit(probe_media, path).result(timeout=5))
            start.assert_not_called()
        path.touch()
        with patch.object(process, "runtime_root", return_value=self.folder):
            self.assertIsNone(self.worker.submit(probe_media, path).result(timeout=5))
            self.assertTrue(self.artwork(path, "video").isNull())
