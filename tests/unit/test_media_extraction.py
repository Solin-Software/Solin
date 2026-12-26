"""Validate the native metadata boundary without a Qt application or runtime."""

import json
import unittest
from pathlib import Path
from threading import Event
from time import monotonic
from unittest.mock import patch

from solin.core.media.extraction import process
from solin.core.media.extraction.protocol import ImagePolicy, Metadata, SilenceWindow, TerminalSilence, decode
from solin.core.media.extraction.silence import SilenceAnalyzer


def response(**fields: object) -> bytes:
    header = {
        "protocol": 1,
        "status": "ok",
        "title": "Canção 🎵",
        "duration_ms": 250,
        "has_video": False,
        "has_audio": True,
        "image": None,
        **fields,
    }
    return json.dumps(header, ensure_ascii=False).encode() + b"\n"


class ExtractionProtocolTests(unittest.TestCase):
    def test_metadata_and_embedded_pixels_are_owned_and_preserve_identity(self) -> None:
        image = {"width": 2, "height": 1, "stride": 8, "bytes": 8, "kind": "cover"}
        pixels = bytes((3, 2, 1, 255, 10, 13, 0, 255))
        result = decode(response(image=image) + pixels, policy=ImagePolicy.COVER)
        self.assertEqual(result.title, "Canção 🎵")
        self.assertEqual(result.duration, 250)
        self.assertFalse(result.has_video)
        assert result.image is not None
        self.assertEqual(result.image.pixels, pixels)

    def test_frame_policy_accepts_embedded_art_or_a_video_frame(self) -> None:
        image = {"width": 1, "height": 1, "stride": 4, "bytes": 4}
        pixels = bytes((10, 20, 30, 255))
        for kind in ("cover", "frame"):
            with self.subTest(kind=kind):
                payload = response(has_video=True, image=dict(image, kind=kind)) + pixels
                result = decode(payload, policy=ImagePolicy.FRAME)
                assert result.image is not None
                self.assertEqual(result.image.pixels, pixels)
        with self.assertRaises(ValueError):
            decode(response(image=dict(image, kind="other")) + pixels, policy=ImagePolicy.FRAME)

    def test_missing_artwork_is_valid_for_every_policy(self) -> None:
        for policy in ImagePolicy:
            with self.subTest(policy=policy):
                self.assertIsNone(decode(response(), policy=policy).image)

    def test_invalid_or_non_media_responses_are_rejected(self) -> None:
        for data in (
            b"",
            b"{}",
            b"{\xff}\n",
            b" " * 65537 + response(),
            response() + b"extra",
            response(protocol=True),
            response(protocol=2),
            response(status="error"),
            response(duration_ms=True),
            response(duration_ms=-1),
            response(duration_ms=2**63),
            response(title=None),
            response(has_video=1),
            response(has_audio=1),
            response(has_audio=False, has_video=False),
        ):
            with self.subTest(data=data[:150]), self.assertRaises(ValueError):
                decode(data, policy=ImagePolicy.NONE)

    def test_pixels_must_match_the_request_and_packed_bgra_layout(self) -> None:
        image = {"width": 1, "height": 1, "stride": 4, "bytes": 4, "kind": "cover"}
        pixels = bytes(4)
        with self.assertRaises(ValueError):
            decode(response(image=image) + pixels, policy=ImagePolicy.NONE)
        for change in (
            {"width": True},
            {"height": -1},
            {"stride": 3},
            {"bytes": 5},
            {"kind": "frame"},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                decode(response(image=image | change) + pixels, policy=ImagePolicy.COVER)
        with self.assertRaises(ValueError):
            decode(response(image=image) + pixels[:-1], policy=ImagePolicy.COVER)
        oversized = dict(image, height=361, bytes=361 * 4)
        with self.assertRaises(ValueError):
            decode(response(image=oversized) + pixels * 361, policy=ImagePolicy.FRAME)

    def test_analysis_disambiguates_inconclusive_sound_to_end_and_quiet_tail(self):
        window = SilenceWindow(10, 250, True, -60)

        def read(**fields):
            return decode(response(**fields), policy=ImagePolicy.NONE, window=window).terminal_silence

        self.assertIsNone(read(terminal_silence=None))
        self.assertEqual(read(terminal_silence={"start_us": None}), TerminalSilence(None))
        self.assertEqual(read(terminal_silence={"start_us": 10000}), TerminalSilence(10000))
        with self.assertRaises(ValueError):
            read()
        for value in (False, {}, {"start_us": True}, {"start_us": 9999}, {"start_us": 250000}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                read(terminal_silence=value)

    def test_analysis_deadline_includes_admission_and_rejects_image_requests(self):
        path = Path(__file__)
        window = SilenceWindow(0, 250, True, -60)
        with patch.object(process, "Popen") as launch:
            with self.assertRaises(ValueError):
                process.extract(path, policy=ImagePolicy.FRAME, cancelled=lambda: False, window=window)
            self.assertIsNone(
                process.extract(
                    path,
                    policy=ImagePolicy.NONE,
                    cancelled=lambda: False,
                    window=window,
                    deadline=monotonic(),
                )
            )
            launch.assert_not_called()


def test_analysis_cache_tracks_file_identity_window_and_conclusive_results(tmp_path):
    path = tmp_path / "media.wav"
    path.write_bytes(b"input")
    analyzer = SilenceAnalyzer()
    window = SilenceWindow(0, 2000, True, -60)
    info = Metadata("", 0, False, None, TerminalSilence(None))

    def analyze(request=window):
        return analyzer.submit(path, request, monotonic() + 5).future.result(timeout=5)

    try:
        with patch(
            "solin.core.media.extraction.silence.extract", side_effect=[None, info, info, info]
        ) as extract:
            assert analyze() is None
            assert analyze() == analyze() == TerminalSilence(None)
            assert extract.call_count == 2
            path.write_bytes(b"replacement")
            assert analyze() == TerminalSilence(None)
            assert analyze(SilenceWindow(1000, 2000, True, -60)) == TerminalSilence(None)
            assert extract.call_count == 4
    finally:
        analyzer.close()


def test_cancelled_or_replaced_analysis_does_not_publish(tmp_path):
    path = tmp_path / "media.wav"
    path.touch()
    analyzer = SilenceAnalyzer()
    window = SilenceWindow(0, 2000, True, -60)
    started, resume = Event(), Event()

    def extract(*args, **kwargs):
        started.set()
        assert resume.wait(5)
        return Metadata("", 0, False, None, TerminalSilence(0))

    try:
        with patch("solin.core.media.extraction.silence.extract", side_effect=extract):
            for cancel in (True, False):
                started.clear()
                resume.clear()
                job = analyzer.submit(path, window, monotonic() + 5)
                assert started.wait(5)
                if cancel:
                    job.cancel()
                else:
                    path.write_bytes(b"changed")
                resume.set()
                assert job.future.result(timeout=5) is None
    finally:
        resume.set()
        analyzer.close()
