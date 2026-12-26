"""Offline coverage of annual projection artwork, immutable frames and font recovery."""

import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from threading import Event, get_ident
from unittest.mock import patch

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from PySide6.QtCore import QObject, QSize, QUrl
from PySide6.QtGui import QColor, QGuiApplication, QImage

from solin.features.yeartext import fonts, renderer
from solin.features.yeartext.fonts import YearTextFont
from solin.features.yeartext.painting import paint
from solin.features.yeartext.renderer import YearTextRenderer
from tests.support.network import Network
from tests.support.qt import owned
from tests.support.signals import wait_for_signal


def _woff() -> bytes:
    # A solid rectangular A makes switching typefaces observable without shipping a font.
    builder = FontBuilder(1024, isTTF=True)
    builder.setupGlyphOrder([".notdef", "A"])
    builder.setupCharacterMap({65: "A"})
    pen = TTGlyphPen(None)
    pen.moveTo((50, 0))
    pen.lineTo((50, 800))
    pen.lineTo((450, 800))
    pen.lineTo((450, 0))
    pen.closePath()
    builder.setupGlyf({".notdef": TTGlyphPen(None).glyph(), "A": pen.glyph()})
    builder.setupHorizontalMetrics({".notdef": (500, 0), "A": (500, 50)})
    builder.setupHorizontalHeader(ascent=800, descent=-200)
    builder.setupNameTable(
        {"familyName": "YearTextFixture", "styleName": "Regular", "psName": "YearTextFixture"}
    )
    builder.setupOS2()
    builder.setupPost()
    output = BytesIO()
    builder.font.flavor = "woff2"
    builder.save(output)
    return output.getvalue()


class RendererTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "Á #1"
        self.network = owned(self, Network())
        self.owner = owned(self, QObject())
        self.enterContext(patch.object(fonts, "QNetworkAccessManager", return_value=self.network))
        self.live, self.frames = self.open_renderer()

    def open_renderer(self, font=None) -> tuple[YearTextRenderer, list[Path]]:
        service = YearTextRenderer(self.root, self.owner, font=font)
        self.addCleanup(service.shutdown)
        paths = []

        def collect(url: QUrl) -> None:
            paths.append(Path(url.toLocalFile()))

        service.ready.connect(collect)
        return service, paths

    def drain(self, service: YearTextRenderer) -> None:
        while service.running:
            wait_for_signal(service.activityChanged)

    def test_black_canvas_centered_lines_spacing_and_badge(self):
        black = paint("", "", "E", "")
        self.assertEqual(black.size(), QSize(1920, 1080))
        self.assertEqual(black.pixelColor(1610, 800), QColor("black"))
        text = paint("Annual\n \ntext", "Reference", "E", "")
        self.assertEqual(text, paint("Annual\ntext\nReference", "", "E", ""))
        self.assertNotEqual(text, paint("Annual\ntext", "Reference", "J", ""))
        self.assertNotEqual(text.copy(700, 350, 520, 380), black.copy(700, 350, 520, 380))
        badge = text.copy(1605, 789, 162, 162)
        self.assertEqual(badge.pixelColor(0, 0), QColor(51, 51, 51))
        gray = badge.convertToFormat(QImage.Format.Format_Grayscale8)
        self.assertIn(0, bytes(gray.constBits()))

    def test_one_download_both_previews_upgrade_then_offline_reopen_and_repair(self):
        draft, edits = self.open_renderer()
        self.live.render("AAA", "", "E")
        draft.render("AA", "", "E")
        while not (self.frames and edits and self.network.requests):
            wait_for_signal(
                self.live.activityChanged
                if not self.frames or not self.network.requests
                else draft.activityChanged
            )
        self.assertEqual(len(self.network.requests), 1)
        self.network.requests[0].respond(_woff())
        self.drain(self.live)
        self.drain(draft)
        for paths in (self.frames, edits):
            self.assertEqual(len(set(paths)), 2)
            self.assertNotEqual(QImage(str(paths[0])), QImage(str(paths[1])))
        (cached,) = self.root.rglob("*.ttf")
        self.assertTrue(cached.read_bytes().startswith(b"\x00\x01\x00\x00"))
        self.live.shutdown()
        draft.shutdown()
        reopened, frames = self.open_renderer()
        reopened.render("AAA", "", "E")
        self.drain(reopened)
        self.assertEqual(len(self.network.requests), 1)
        self.assertEqual(QImage(str(frames[-1])), QImage(str(self.frames[-1])))
        reopened.shutdown()
        cached.write_bytes(b"corrupt")
        repaired, frames = self.open_renderer()
        repaired.render("AAA", "", "E")
        while not (frames and len(self.network.requests) > 1):
            wait_for_signal(repaired.activityChanged)
        self.network.requests[-1].respond(_woff())
        self.drain(repaired)
        self.assertEqual(QImage(str(frames[-1])), QImage(str(self.frames[-1])))
        self.assertNotEqual(cached.read_bytes(), b"corrupt")

    def test_retry_after_unavailable_font_and_cancel_when_last_consumer_closes(self):
        self.enterContext(patch.object(fonts, "_RETRY_MS", 0))
        font = YearTextFont(self.root, self.owner, network=self.network)
        first, frames = self.open_renderer(font)
        second, _ = self.open_renderer(font)
        first.render("A", "", "E")
        while not (frames and self.network.requests):
            wait_for_signal(first.activityChanged)
        self.network.requests[0].respond(b"", 503)
        while len(self.network.requests) < 2:
            wait_for_signal(first.activityChanged)
        reply = self.network.requests[-1]
        first.close()
        self.assertFalse(reply.aborted)
        second.close()
        self.assertTrue(reply.aborted)
        self.assertFalse(second.running)

    def test_latest_edit_wins_and_shutdown_discards_late_result(self):
        entered, release = Event(), Event()
        threads = []

        def blocked(*args):
            threads.append(get_ident())
            entered.set()
            release.wait(5)
            return paint(*args)

        self.enterContext(patch.object(renderer, "paint", blocked))
        self.addCleanup(release.set)
        self.live.render("first", "", "E")
        self.assertTrue(entered.wait(5))
        self.live.render("second", "", "E")
        self.live.render("final", "ref", "J")
        release.set()
        wait_for_signal(self.live.ready)
        self.assertNotIn(get_ident(), threads)
        self.assertEqual(len(self.frames), 1)
        self.assertEqual(QImage(str(self.frames[0])), paint("final", "ref", "J", ""))
        entered.clear()
        release.clear()
        self.live.render("late", "", "E")
        self.assertTrue(entered.wait(5))
        self.live.close()
        release.set()
        self.drain(self.live)
        self.assertEqual(len(self.frames), 1)

    def test_shutdown_joins_without_needing_another_event_loop_turn(self):
        self.live.render("Quote", "Reference", "E")
        self.live.shutdown()
        self.assertFalse(self.live.running)
        self.live.render("Too late", "", "E")
        self.app.processEvents()
        self.assertFalse(self.frames)
        self.assertFalse(self.network.requests)

    def test_busy_draft_does_not_evict_projected_or_recent_frames(self):
        draft, edits = self.open_renderer()
        self.live.render("live", "", "E")
        wait_for_signal(self.live.ready)
        for n in range(renderer._LIMIT + 4):
            draft.render(str(n), "", "E")
            wait_for_signal(draft.ready)
        self.assertTrue(self.frames[-1].exists())
        self.assertTrue(all(p.exists() for p in edits[-3:]))
        self.assertLessEqual(len(list(self.root.rglob("*.png"))), renderer._LIMIT)
        self.assertFalse(edits[0].exists())

    def test_failed_output_never_announced_and_next_render_recovers(self):
        self.root.write_bytes(b"not a directory")
        self.live.render("", "", "")
        self.drain(self.live)
        self.assertFalse(self.frames)
        self.root.unlink()
        self.live.render("", "", "")
        wait_for_signal(self.live.ready)
        self.assertEqual(QImage(str(self.frames[-1])), paint("", "", "", ""))
        self.assertFalse(self.network.requests)
