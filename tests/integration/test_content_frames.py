"""Application frames use the same supervised scene and native surface as decoded video."""

import os
import sys
import unittest
from pathlib import Path

from PySide6.QtCore import QSize, QUrl
from PySide6.QtGui import QColor, QGuiApplication, QImage
from PySide6.QtQuick import QQuickView

from solin.core.media.engine import PlaybackEngine
from solin.core.media.frame_channel import FrameReader
from solin.core.media.frames import FrameInbox, FramePublisher
from solin.core.media.framing import ImageTransform
from solin.core.media.paths import runtime_root
from tests.support.qml import qml
from tests.support.qt import owned
from tests.support.signals import wait_for_signal, wait_until


def _image(width: int, color: str) -> QImage:
    image = QImage(width, 24, QImage.Format.Format_RGB888)
    image.fill(QColor(color))
    return image


class FrameChannelTests(unittest.TestCase):
    def setUp(self):
        self.inbox = FrameInbox()
        self.publisher = FramePublisher(self.inbox)
        self.reader = FrameReader()
        self.addCleanup(self.publisher.close)
        self.addCleanup(self.reader.close)
        self.inbox.reset(1)
        self.publisher.reset(1)

    def test_slow_reader_keeps_a_stable_frame_and_receives_only_the_latest_next(self):
        inbox, publisher, reader = self.inbox, self.publisher, self.reader
        inbox.submit(1, _image(31, "red"))
        first = publisher.publish()
        assert first
        with reader.read(first) as pixels:
            for width in range(32, 65):
                inbox.submit(1, _image(width, "green"))
            self.assertIsNone(publisher.publish())
            self.assertEqual(pixels, bytes((0, 0, 255, 255)) * 31 * 24)

        # A producer can wrap rows with padding and reuse the image after submission.
        data = bytearray(16)
        image = QImage(data, 1, 2, 8, QImage.Format.Format_ARGB32)
        image.fill(QColor(210, 120, 35, 80))
        inbox.submit(1, image)
        image.fill(QColor("green"))
        publisher.acknowledge(1)
        latest = publisher.publish()
        assert latest
        with reader.read(latest) as pixels:
            self.assertEqual(pixels, bytes((35, 120, 210, 80)) * 2)
        publisher.acknowledge(1)
        self.assertIsNone(publisher.publish())

    def test_retired_mapping_survives_until_ack_and_rejects_invalid_extents(self):
        inbox, publisher, reader = self.inbox, self.publisher, self.reader
        inbox.submit(1, _image(32, "red"))
        old = publisher.publish()
        assert old
        inbox.reset(2)
        publisher.reset(2)
        inbox.submit(2, _image(42, "blue"))
        inbox.submit(1, _image(99, "red"))
        with self.assertRaises(ValueError):
            reader.read(old | {"width": 4096})
        with reader.read(old) as pixels:
            self.assertEqual(pixels[:4], bytes((0, 0, 255, 255)))
        reader.close()
        publisher.acknowledge(1)
        with self.assertRaises(FileNotFoundError):
            reader.read(old)
        new = publisher.publish()
        assert new
        with reader.read(new) as pixels:
            self.assertEqual(pixels, bytes((255, 0, 0, 255)) * 42 * 24)


@unittest.skipUnless((runtime_root() / "pylibobs").is_dir(), "Requires prepared OBS runtime")
@unittest.skipIf(sys.platform.startswith("linux") and not os.getenv("DISPLAY"), "Requires X11 EGL")
class ContentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.environ.get("SOLIN_TEST_GPU") == "1" and not QGuiApplication.instance():
            from solin.bootstrap import configure_graphics

            configure_graphics()
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        self.engine = owned(self, PlaybackEngine())
        self.addCleanup(self.engine.wait_for_shutdown)
        self.events: list[dict] = []
        self.engine.stateChanged.connect(self.events.append)

    def expect(self, epoch: int, state: str, width: int) -> dict:
        def ready() -> bool:
            if not self.events or self.events[-1]["epoch"] != epoch:
                return False
            event = self.events[-1]
            self.assertFalse(event["error"], event)
            return event["state"] == state and event["videoWidth"] == width

        if not wait_until(self.engine.stateChanged, ready, timeout_ms=25000):
            self.fail(f"Missing {epoch}, {state}, {width} in {self.events}")
        event = self.events[-1]
        self.assertEqual(event["videoHeight"], 24 if width else 0)
        return event

    def test_replace_content_with_decoder_and_back_then_stop(self):
        engine = self.engine
        engine.open_content(1)
        engine.submit_frame(1, _image(31, "blue"))
        self.expect(1, "playing", 31)
        video = Path(__file__).parents[1] / "fixtures/media_extract/video.mp4"
        engine.open(2, str(video), 0, 1)
        engine.command(2, "pause")
        engine.submit_frame(1, _image(40, "red"))
        self.assertGreater(self.expect(2, "paused", 32)["duration"], 0)
        engine.open_content(3)
        self.expect(3, "opening", 0)
        engine.command(3, "play")
        engine.submit_frame(3, QImage())
        engine.submit_frame(3, _image(64, "red"))
        event = self.expect(3, "playing", 64)
        self.assertEqual((event["position"], event["duration"]), (0, 0))
        engine.command(3, "preview", endpoint="", width=0, height=0)
        engine.submit_frame(3, _image(33, "blue"))
        self.expect(3, "playing", 33)
        engine.command(3, "stop")
        engine.submit_frame(3, _image(40, "red"))
        self.expect(3, "stopped", 0)
        engine.shutdown()
        wait_for_signal(engine.finished)
        self.assertFalse(engine.running)

    def test_stop_during_startup_and_reopen_while_old_submissions_continue(self):
        self.engine.open_content(1)
        self.engine.command(1, "stop")
        self.engine.submit_frame(1, _image(40, "blue"))
        self.expect(1, "stopped", 0)
        self.engine.open_content(2)
        self.engine.open_content(1)
        self.engine.submit_frame(2, _image(33, "red"))
        self.engine.submit_frame(1, _image(40, "blue"))
        self.expect(2, "playing", 33)

    @unittest.skipUnless(os.environ.get("SOLIN_TEST_GPU") == "1", "Requires native GPU preview")
    def test_still_opens_framed_and_accepts_manual_changes_without_a_preview(self):
        from solin.bootstrap import UI

        view = owned(self, QQuickView())
        self.addCleanup(view.close)
        view.engine().addImportPath(str(runtime_root() / "qml"))
        view.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
        view.resize(320, 240)
        view.setSource(QUrl.fromLocalFile(str(UI / "playback/VideoSurface.qml")))
        surface = qml(view.rootObject())
        surface.targetChanged.connect(
            lambda endpoint, w, h: self.engine.command(1, "preview", endpoint=endpoint, width=w, height=h)
        )
        image = _image(32, "red")
        for y in range(24):
            for x in range(16, 32):
                image.setPixelColor(x, y, QColor("blue"))
        self.engine.open_content(1, framing=ImageTransform(2, 1.5, 0))
        self.expect(1, "opening", 0)
        view.show()
        surface.setProperty("sourceSize", image.size())
        surface.setProperty("epoch", 1)
        wait_for_signal(surface.targetChanged)

        def read_colors() -> tuple[QColor, QColor]:
            wait_for_signal(surface.frameReady)
            pixels = view.grabWindow()
            self.assertFalse(pixels.isNull())
            y = pixels.height() // 2
            return pixels.pixelColor(pixels.width() // 8, y), pixels.pixelColor(7 * pixels.width() // 8, y)

        # The live 4:3 target allows x=0.5. Clamping to the 16:9 canvas would leave blue on the right.
        self.engine.submit_frame(1, image)
        for pixel in read_colors():
            self.assertGreater(pixel.red(), 180, pixel.name())

        def reframe(dx: float) -> tuple[QColor, QColor]:
            surface.setProperty("epoch", 0)
            self.engine.command(1, "framing", zoom=2.0, x=dx, y=0.0, animate=False)
            surface.setProperty("epoch", 1)
            return read_colors()

        for pixel in reframe(-0.5):
            self.assertGreater(pixel.blue(), 180, pixel.name())
        # An unconstrained manual adjustment can deliberately expose the background.
        left, right = reframe(0.75)
        self.assertLess(left.value(), 65, left.name())
        self.assertGreater(right.red(), 180, right.name())

    @unittest.skipUnless(os.environ.get("SOLIN_TEST_GPU") == "1", "Requires native GPU preview")
    def test_native_surface_shows_the_latest_hidden_frame_after_reattach(self):
        from solin.bootstrap import UI

        view = owned(self, QQuickView())
        self.addCleanup(view.close)
        view.engine().addImportPath(str(runtime_root() / "qml"))
        view.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
        view.resize(320, 240)
        view.setSource(QUrl.fromLocalFile(str(UI / "playback/VideoSurface.qml")))
        self.assertEqual(view.status(), QQuickView.Status.Ready, view.errors())
        surface = qml(view.rootObject())

        def target(endpoint: str, width: int, height: int) -> None:
            self.engine.command(1, "preview", endpoint=endpoint, width=width, height=height)

        surface.targetChanged.connect(target)

        def center() -> QColor:
            pixels = view.grabWindow()
            self.assertFalse(pixels.isNull())
            return pixels.pixelColor(pixels.width() // 2, pixels.height() // 2)

        view.show()
        self.engine.open_content(1)
        for width, color in ((32, "red"), (41, "blue")):
            frame = _image(width, color)
            self.engine.submit_frame(1, frame)
            frame.fill(QColor("green"))
            self.expect(1, "playing", width)
            surface.setProperty("sourceSize", QSize(width, 24))
            surface.setProperty("epoch", 1)
            wait_for_signal(surface.frameReady)
            pixel = center()
            self.assertLess(pixel.green(), 65, pixel.name())
            self.assertGreater(pixel.red() if color == "red" else pixel.blue(), 180, pixel.name())
            if color == "red":
                # A same-size update produces no new state or attachment notification.
                self.engine.submit_frame(1, _image(width, "lime"))
                self.assertTrue(
                    wait_until(view.frameSwapped, lambda: center().green() >= 180, queued=True),
                    "The active surface did not update",
                )
            surface.setProperty("epoch", 0)
