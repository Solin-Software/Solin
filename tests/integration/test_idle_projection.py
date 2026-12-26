"""Exercise audience routing through the real sidecar and simultaneous Qt GPU receivers."""

import os
import unittest
import wave
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QObject, QSize, Qt, QUrl, SignalInstance
from PySide6.QtGui import QColor, QGuiApplication, QImage
from PySide6.QtQuick import QQuickView
from PySide6.QtTest import QSignalSpy

from solin.bootstrap import UI, configure_graphics
from solin.core.media.assets.service import MediaAssetService
from solin.core.media.paths import runtime_root
from solin.features.playback.presenter import Playback
from solin.features.playback.queue import Track
from solin.features.profiles.model import ProfileData
from solin.features.profiles.preferences import Preferences
from tests.support.qml import qml
from tests.support.qt import owned
from tests.support.signals import wait_for_signal, wait_until

_RED_VIDEO = Track(
    "clip", str(Path(__file__).parents[1] / "fixtures/media_extract/video.mp4"), "Clip", 2000, "video"
)


def _frame(color: str) -> QImage:
    image = QImage(32, 24, QImage.Format.Format_RGB32)
    image.fill(QColor(color))
    return image


def _write_idle_video(path: Path) -> None:
    # Distinct phases let us tell a restart from a resume or a natural loop.
    def phase(y: int, u: int, v: int, frames: int) -> bytes:
        planes = bytes([y]) * (32 * 24) + bytes([u]) * (16 * 12) + bytes([v]) * (16 * 12)
        return (b"FRAME\n" + planes) * frames

    path.write_bytes(
        b"YUV4MPEG2 W32 H24 F20:1 Ip A1:1 C420jpeg\n"
        + phase(81, 90, 240, 16)  # red
        + phase(41, 240, 110, 30)  # blue
        + phase(145, 54, 34, 12)  # green
    )


@unittest.skipUnless(os.environ.get("SOLIN_TEST_GPU") == "1", "Requires native GPU output")
class IdleProjectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not QGuiApplication.instance():
            configure_graphics()
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.owner = owned(self, QObject())
        assets = MediaAssetService(None)
        self.addCleanup(assets.close)
        self.player = Playback(Preferences(ProfileData(), self.owner), self.owner, assets)
        self.addCleanup(self.player.wait_for_shutdown)
        self.engine = self.player.engine
        self.states: list[dict] = []
        self.engine.stateChanged.connect(self.states.append)
        self.output_failures = QSignalSpy(self.player.outputFailed)
        self.preview_failures = QSignalSpy(self.engine.previewFailed)

    def attach(self, target: str, size: QSize) -> QQuickView:
        view = owned(self, QQuickView())
        self.addCleanup(view.close)
        view.engine().addImportPath(str(runtime_root() / "qml"))
        view.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
        view.resize(size.scaled(320, 240, Qt.AspectRatioMode.KeepAspectRatio))
        view.setSource(QUrl.fromLocalFile(str(UI / "playback/VideoSurface.qml")))
        self.assertEqual(view.status(), QQuickView.Status.Ready, view.errors())
        surface = qml(view.rootObject())
        if target:
            surface.targetChanged.connect(lambda ep, w, h: self.player.output(target, ep, w, h))
        else:
            surface.targetChanged.connect(self.player.preview)
        view.show()
        surface.setProperty("sourceSize", size)
        # The receiver needs a nonzero lifetime even before a foreground epoch exists.
        surface.setProperty("epoch", 1 if target else self.player.epoch)
        wait_for_signal(surface.frameReady)
        self.assertFalse(surface.property("error"))
        return view

    def wait_until(self, signal: SignalInstance, ready: Callable[[], bool], context: str) -> None:
        self.assertTrue(
            wait_until(signal, ready, timeout_ms=10000, queued=True),
            f"{context}, latest state: {self.states[-1:]}",
        )

    def wait_for_state(self, state: str, *, after: int = -1) -> dict:
        epoch = self.player.epoch

        def ready() -> bool:
            if not self.states or self.states[-1]["epoch"] != epoch:
                return False
            event = self.states[-1]
            self.assertFalse(event["error"], event)
            return event["state"] == state and event["position"] > after

        self.wait_until(self.engine.stateChanged, ready, f"Expected {state} in epoch {epoch}")
        return self.states[-1]

    def open_track(self, track: Track, *, pause: bool = False) -> dict:
        self.player.request([track], track.key)
        wait_for_signal(self.player.trackChanged)
        if pause:
            self.player.toggle(0)
        return self.wait_for_state("paused" if pause else "playing")

    def set_idle(self, revision: int, path: Path | None = None, kind: str = "", *, reject: bool = False):
        applied = QSignalSpy(self.engine.idleApplied)
        self.engine.set_idle(revision, str(path) if path else "", kind)
        self.wait_until(self.engine.idleApplied, lambda: applied.count() > 0, f"Idle revision {revision}")
        received, error = applied.at(0)
        self.assertEqual(received, revision)
        if reject:
            self.assertTrue(error, f"Idle revision {revision} unexpectedly succeeded")
        else:
            self.assertEqual(error, "")

    def still(self, color: str) -> Path:
        path = self.folder / f"{color}.png"
        self.assertTrue(_frame(color).save(str(path)))
        return path

    def expect_color(self, view: QQuickView, color: str, *, x: float = 0.5, forbidden: tuple[str, ...] = ()):
        def matches(pixel: QColor, name: str) -> bool:
            expected = QColor(name)
            return all(abs(c(pixel) - c(expected)) < 65 for c in (QColor.red, QColor.green, QColor.blue))

        def ready() -> bool:
            self.assertFalse(view.rootObject().property("error"))
            image = view.grabWindow()
            self.assertFalse(image.isNull())
            pixel = image.pixelColor(int(x * image.width()), image.height() // 2)
            for other in forbidden:
                self.assertFalse(matches(pixel, other), f"Unexpected {other} before {color}")
            return matches(pixel, color)

        self.wait_until(view.frameSwapped, ready, f"Expected {color} at x={x}")

    def test_audience_survives_foreground_preview_stop_and_clear(self):
        self.set_idle(1, self.still("blue"), "image")
        display = self.attach("display1", QSize(320, 240))
        wide = self.attach("windowed", QSize(320, 180))
        self.expect_color(display, "blue", x=0.05)
        self.expect_color(wide, "blue")
        self.expect_color(wide, "black", x=0.05)

        self.open_track(_RED_VIDEO, pause=True)
        preview = self.attach("", self.player.property("videoSize"))
        self.set_idle(2, self.still("lime"), "image")
        for view in (display, wide, preview):
            self.expect_color(view, "red")
        preview.close()
        self.player.stop()
        self.wait_for_state("stopped")
        for view in (display, wide):
            self.expect_color(view, "lime")
        self.set_idle(3)
        for view in (display, wide):
            self.expect_color(view, "black")
        self.assertEqual(self.output_failures.count(), 0)
        self.assertEqual(self.preview_failures.count(), 0)

    def test_idle_changes_during_audio_without_interrupting_the_clock(self):
        display = self.attach("display1", QSize(320, 240))
        self.expect_color(display, "black")
        self.set_idle(1, self.still("blue"), "image")
        self.expect_color(display, "blue")
        path = self.folder / "audio.wav"
        with wave.open(str(path), "wb") as audio:
            audio.setparams((1, 2, 8000, 0, "NONE", ""))
            audio.writeframes(bytes(16000 * 15))
        self.player.present("Slide", _frame("red"), source="slides")
        self.expect_color(display, "red")
        playing = self.open_track(Track("audio", str(path), "Audio", 15000, "audio"))
        self.assertEqual(playing["videoWidth"], 0)
        self.expect_color(display, "blue")
        self.set_idle(2, self.still("lime"), "image")
        self.expect_color(display, "lime")
        self.wait_for_state("playing", after=self.states[-1]["position"])
        self.assertEqual(self.player.epoch, playing["epoch"])
        self.assertEqual(self.output_failures.count(), 0)

    def test_bad_idle_and_failed_target_leave_live_content_and_last_good_idle_intact(self):
        self.set_idle(1, self.still("blue"), "image")
        display = self.attach("display1", QSize(320, 240))
        self.expect_color(display, "blue")
        epoch = self.player.present("Slide", _frame("red"), source="slides")
        self.wait_for_state("playing")
        preview = self.attach("", self.player.property("videoSize"))
        self.expect_color(display, "red")
        self.expect_color(preview, "red")

        bad = self.folder / "broken.png"
        bad.write_bytes(b"broken")
        self.set_idle(2, bad, "image", reject=True)
        self.player.output("display2", "invalid", 320, 240)
        wait_for_signal(self.player.outputFailed)
        self.assertEqual(self.output_failures.at(0)[0], "display2")
        second = self.attach("display2", QSize(320, 240))
        self.player.submit_frame(epoch, _frame("lime"))
        for view in (display, second, preview):
            self.expect_color(view, "lime")
        self.player.stop()
        self.wait_for_state("stopped")
        for view in (display, second):
            self.expect_color(view, "blue")
        self.set_idle(3, self.still("red"), "image")
        for view in (display, second):
            self.expect_color(view, "red")
        self.assertEqual(self.output_failures.count(), 1)
        self.assertEqual(self.preview_failures.count(), 0)

    def test_failed_foreground_and_natural_end_restore_the_same_idle_image(self):
        self.set_idle(1, self.still("blue"), "image")
        display = self.attach("display1", QSize(320, 240))
        self.player.present("Slide", _frame("lime"), source="slides")
        self.expect_color(display, "lime")
        missing = self.folder / "missing.mp4"
        self.player.request([Track("missing", str(missing), "Missing", 2000, "video")], "missing")
        wait_for_signal(self.player.trackChanged)
        self.wait_until(self.player.stateChanged, lambda: bool(self.player.failed), "Missing foreground")
        self.expect_color(display, "blue")

        self.open_track(_RED_VIDEO)
        self.expect_color(display, "red")
        self.wait_for_state("ended")
        self.expect_color(display, "blue")
        self.assertEqual(self.output_failures.count(), 0)

    def test_idle_video_shares_a_loop_and_restarts_when_foreground_leaves(self):
        clip = self.folder / "idle.y4m"
        _write_idle_video(clip)
        self.set_idle(1, clip, "video")
        display = self.attach("display1", QSize(320, 240))
        self.expect_color(display, "red", x=0.05, forbidden=("blue", "lime"))
        self.expect_color(display, "blue")
        floating = self.attach("windowed", QSize(320, 180))
        self.expect_color(floating, "blue", forbidden=("red", "lime"))
        self.expect_color(display, "blue", forbidden=("red",))
        for color in ("lime", "red", "blue"):
            for view in (display, floating):
                self.expect_color(view, color)

        self.player.present("Slide", _frame("white"), source="slides")
        for view in (display, floating):
            self.expect_color(view, "white")
        self.player.stop()
        self.wait_for_state("stopped")
        for view in (display, floating):
            self.expect_color(view, "red", forbidden=("blue", "lime"))
        for view in (display, floating):
            self.expect_color(view, "blue", forbidden=("lime",))

        self.player.detachOutput("windowed")
        floating.close()
        self.expect_color(display, "lime", forbidden=("red",))
        self.player.detachOutput("display1")
        display.close()
        reopened = self.attach("display1", QSize(320, 240))
        self.expect_color(reopened, "red", forbidden=("blue", "lime"))
        self.expect_color(reopened, "blue", forbidden=("lime",))
        self.assertEqual(self.output_failures.count(), 0)
