"""Validate the installed plugin separately from opt-in hardware presentation."""

import os
import subprocess
import sys
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import Property, QEventLoop, QMetaObject, QObject, QSize, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QColor, QGuiApplication, QImage
from PySide6.QtQml import QQmlComponent, QQmlEngine
from PySide6.QtQuick import QQuickItem, QQuickView, QQuickWindow
from PySide6.QtTest import QSignalSpy

from solin.bootstrap import UI, configure_controls, configure_graphics
from solin.core.media.assets.service import MediaAssetService
from solin.core.media.engine import PlaybackEngine
from solin.core.media.framing import ImageTransform
from solin.core.media.paths import runtime_root
from solin.features.media_tree.trim import TrimEditor
from solin.features.meetings.model import Meeting, Schedule
from solin.features.monitors.presenter import Monitors
from solin.features.playback.presenter import Playback
from solin.features.playback.queue import Track
from solin.features.profiles.model import ProfileData
from solin.features.profiles.preferences import Preferences
from solin.features.timer.countdown import Countdown
from solin.features.timer.countdown_output import CountdownOutput
from solin.features.timer.countdown_policy import CountdownSettings
from solin.features.yeartext.presenter import YearText
from tests.support.qml import qml, require_type
from tests.support.qt import owned
from tests.support.signals import wait_for_signal, wait_until


@unittest.skipUnless((runtime_root() / "qml").is_dir(), "Requires the prepared Qt plugin")
class SurfaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not QGuiApplication.instance():
            configure_graphics()
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        self.view = owned(self, QQuickView())
        self.addCleanup(self.view.close)
        self.view.engine().addImportPath(str(runtime_root() / "qml"))
        self.view.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
        self.view.resize(320, 240)
        self.view.setSource(QUrl.fromLocalFile(str(UI / "playback/VideoSurface.qml")))
        self.assertEqual(self.view.status(), QQuickView.Status.Ready, self.view.errors())
        self.surface = qml(self.view.rootObject())

    def test_plugin_loads_without_starting_playback(self):
        self.assertEqual(self.surface.property("epoch"), 0)
        self.assertFalse(self.surface.property("error"))

    def test_only_peer_loss_is_recoverable_as_a_producer_disconnect(self):
        if sys.platform != "linux":
            self.skipTest("Requires the Linux preview socket")
        import socket

        self.view.show()
        self.surface.setProperty("sourceSize", QSize(320, 180))
        for epoch, payload in enumerate((None, b"invalid", b""), start=1):
            with self.subTest(payload=payload):
                targets = QSignalSpy(self.surface.targetChanged)
                self.surface.setProperty("epoch", epoch)
                self.assertTrue(
                    wait_until(self.surface.targetChanged, lambda targets=targets: targets.count() > 0)
                )
                self.assertFalse(self.surface.property("error"))
                with socket.socket(socket.AddressFamily["AF_UNIX"], socket.SOCK_SEQPACKET) as peer:
                    peer.connect("\0" + targets.at(0)[0])
                    if payload is None:
                        peer.close()
                    else:
                        peer.send(payload)
                    self.assertTrue(
                        wait_until(self.surface.errorChanged, lambda: bool(self.surface.property("error")))
                    )
                    self.surface.setProperty("epoch", 0)
                    self.assertEqual(bool(self.surface.property("error")), payload is not None)

    @unittest.skipUnless(os.environ.get("SOLIN_TEST_GPU") == "1", "Requires native GPU output")
    def test_late_producer_can_publish_to_the_original_receiver(self):
        player = owned(self, PlaybackEngine())
        self.addCleanup(player.wait_for_shutdown)
        targets = QSignalSpy(self.surface.targetChanged)
        frames = QSignalSpy(self.surface.frameReady)
        self.view.show()
        self.surface.setProperty("sourceSize", QSize(320, 180))
        self.surface.setProperty("epoch", 1)
        self.assertTrue(wait_until(self.surface.targetChanged, lambda: targets.count() > 0))
        endpoint, width, height = targets.at(0)
        # Cross the former first-frame cutoff before allowing a producer to connect.
        gate = owned(self, QTimer(singleShot=True, timerType=Qt.TimerType.PreciseTimer))
        gate.start(5500)
        self.assertTrue(wait_until(gate.timeout, lambda: not gate.isActive(), timeout_ms=10000))
        self.assertFalse(self.surface.property("error"))
        player.command(0, "output", target="late", endpoint=endpoint, width=width, height=height)
        self.assertTrue(wait_until(self.surface.frameReady, lambda: frames.count() > 0, timeout_ms=25000))
        self.assertEqual(targets.count(), 1)

    def test_shutdown_with_a_pending_receiver(self):
        # Isolate Qt application finalization. A receiver can be waiting for
        # the first texture when the last window closes or the producer fails.
        script = """
from PySide6.QtCore import QSize, QTimer, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickView
from solin.bootstrap import UI, configure_graphics
from solin.core.media.paths import runtime_root

configure_graphics()
app = QGuiApplication([])
view = QQuickView()
view.engine().addImportPath(str(runtime_root() / "qml"))
view.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
view.resize(320, 240)
view.setSource(QUrl.fromLocalFile(str(UI / "playback/VideoSurface.qml")))
surface = view.rootObject()
surface.targetChanged.connect(lambda endpoint, *_: app.quit() if endpoint else None)
QTimer.singleShot(5000, lambda: app.exit(1))
view.show()
surface.setProperty("sourceSize", QSize(320, 240))
surface.setProperty("epoch", 1)
result = app.exec()
view.close()
raise SystemExit(result)
"""
        subprocess.run([sys.executable, "-c", script], check=True, timeout=15)

    @unittest.skipUnless(os.environ.get("SOLIN_TEST_GPU") == "1", "Requires a real GPU and window system")
    def test_paused_red_video_survives_detach_and_resize(self):
        video = Path(__file__).parents[1] / "fixtures/media_extract/video.mp4"
        background = QColor("#42619f")
        self.view.setColor(background)
        loop = owned(self, QEventLoop())
        player = owned(self, PlaybackEngine())
        self.addCleanup(player.wait_for_shutdown)
        timeout = QTimer(loop, singleShot=True, interval=25000)
        errors: list[str] = []

        def fail(reason: str) -> None:
            errors.append(reason)
            loop.quit()

        def state(event: dict) -> None:
            if event["state"] == "paused" and event["videoWidth"]:
                self.surface.setProperty("sourceSize", QSize(event["videoWidth"], event["videoHeight"]))
                loop.quit()
            if event["state"] in ("ended", "error"):
                fail(str(event))

        def wait() -> None:
            timeout.start()
            try:
                loop.exec()
                self.assertTrue(timeout.isActive(), "Timed out waiting for the paused preview")
            finally:
                timeout.stop()
            self.assertFalse(errors, errors)
            self.assertFalse(self.surface.property("error"))

        targets: list[tuple[str, int, int]] = []

        def target(endpoint: str, width: int, height: int) -> None:
            targets.append((endpoint, width, height))
            player.command(1, "preview", endpoint=endpoint, width=width, height=height)

        player.stateChanged.connect(state)
        player.previewFailed.connect(lambda _, reason: fail(reason))
        timeout.timeout.connect(loop.quit)
        self.view.show()
        player.open(1, str(video), 0, 1)
        player.command(1, "pause")
        wait()
        player.stateChanged.disconnect(state)
        connection = self.surface.targetChanged.connect(target)
        self.addCleanup(self.surface.targetChanged.disconnect, connection)
        self.surface.frameReady.connect(loop.quit)
        self.surface.errorChanged.connect(loop.quit)
        for width in (320, 480):
            targets.clear()
            self.view.resize(width, 240)
            self.surface.setProperty("epoch", 1)
            wait()
            # Test-only readback catches a successful import with a wrong channel format.
            image = self.view.grabWindow()
            self.assertFalse(image.isNull())
            center = image.pixelColor(image.width() // 2, image.height() // 2)
            self.assertGreater(center.red(), 180, center.name())
            self.assertLess(max(center.blue(), center.green()), 65, center.name())
            if width == 320:
                # Resizing a live target must change only its destination rectangle.
                def resized() -> None:
                    if self.surface.height() == 480:
                        loop.quit()

                self.view.frameSwapped.connect(resized, Qt.ConnectionType.QueuedConnection)
                try:
                    self.view.resize(320, 480)
                    wait()
                finally:
                    self.view.frameSwapped.disconnect(resized)
                tall = self.view.grabWindow()
                self.assertEqual(tall.pixelColor(tall.width() // 2, 8), background)
                self.assertGreater(tall.pixelColor(8, tall.height() // 2).red(), 180)
            else:
                self.assertEqual(image.pixelColor(8, image.height() // 2), background)
                self.assertGreater(image.pixelColor(image.width() // 2, 8).red(), 180)
            self.assertEqual(len(targets), 1, targets)
            self.assertEqual(targets[0][1:], (32, 24))
            self.surface.setProperty("epoch", 0)


@unittest.skipUnless(os.environ.get("SOLIN_TEST_GPU") == "1", "Requires native GPU output")
class OutputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not QGuiApplication.instance():
            configure_graphics()
        cls.app = QGuiApplication.instance() or QGuiApplication([])
        configure_controls()

    def setUp(self):
        self.owner = owned(self, QObject())
        assets = MediaAssetService(None)
        self.addCleanup(assets.close)
        self.player = Playback(Preferences(ProfileData(), self.owner), self.owner, assets)
        self.addCleanup(self.player.wait_for_shutdown)
        self.failures = QSignalSpy(self.player.outputFailed)

    def surface_view(self, size: QSize) -> QQuickView:
        view = owned(self, QQuickView())
        self.addCleanup(view.close)
        view.engine().addImportPath(str(runtime_root() / "qml"))
        view.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
        view.resize(size.scaled(320, 240, Qt.AspectRatioMode.KeepAspectRatio))
        view.setSource(QUrl.fromLocalFile(str(UI / "playback/VideoSurface.qml")))
        self.assertEqual(view.status(), QQuickView.Status.Ready, view.errors())
        return view

    def attach(self, target: str, size: QSize, *, editor=None, trim: TrimEditor | None = None) -> QQuickView:
        view = self.surface_view(size)
        surface = qml(view.rootObject())
        if trim is not None:
            surface.targetChanged.connect(trim.preview)
        elif editor is not None:
            surface.targetChanged.connect(editor.bindSurface)
        elif target:
            surface.targetChanged.connect(lambda ep, w, h: self.player.output(target, ep, w, h))
        else:
            surface.targetChanged.connect(self.player.preview)
        view.show()
        surface.setProperty("sourceSize", size)
        surface.setProperty("epoch", trim.epoch if trim else self.player.epoch)
        wait_for_signal(surface.frameReady)
        self.assertFalse(surface.property("error"))
        return view

    def open_track(self, track: Track):
        self.player.request([track], track.key)
        wait_for_signal(self.player.trackChanged)
        if self.player.timed:
            self.player.toggle(0)
        self.wait_for_video()

    def wait_for_video(self):
        def ready() -> bool:
            return bool(
                self.player.failed
                or (self.player.hasVideo and not (self.player.timed and self.player.playing))
            )

        self.assertTrue(wait_until(self.player.stateChanged, ready, timeout_ms=25000))
        self.assertTrue(self.player.hasVideo, self.player.errorString)

    def pixel(self, view: QQuickWindow, x: float = 0.5) -> QColor:
        image = view.grabWindow()
        self.assertFalse(image.isNull())
        return image.pixelColor(int(image.width() * x), image.height() // 2)

    def expect_color(self, view: QQuickWindow, color: QColor, x: float = 0.5):
        pixel = QColor()

        def matches() -> bool:
            nonlocal pixel
            pixel = self.pixel(view, x)
            return all(
                abs(channel(pixel) - channel(color)) < 65
                for channel in (QColor.red, QColor.green, QColor.blue)
            )

        self.assertTrue(
            wait_until(view.frameSwapped, matches, queued=True),
            f"Expected {color.name()}, last pixel was {pixel.name()}",
        )

    def scene_editor(self):
        from solin.features.profiles.repository import ProfileRepository
        from solin.features.scenes.presenter import Scenes

        path = Path(self.enterContext(TemporaryDirectory())) / "test.sqlite3"
        repository = ProfileRepository(path)
        try:
            profile = repository.create("Test")
        finally:
            repository.close()
        editor = Scenes(path, profile, self.player, self.owner)
        self.addCleanup(editor.shutdown)
        editor.start("Default", "Media", "Camera")
        editor.ensureLoaded()
        wait_for_signal(editor.saved)
        return editor

    def green_idle(self):
        engine = self.player.engine
        frame = QImage(160, 90, QImage.Format.Format_RGB32)
        frame.fill(QColor("lime"))
        path = Path(self.enterContext(TemporaryDirectory())) / "idle.png"
        self.assertTrue(frame.save(str(path)))
        engine.set_idle(1, str(path), "image")
        self.assertTrue(wait_until(engine.idleApplied, None, timeout_ms=25000))

    def feed_view(self, editor):
        view = owned(self, QQuickView())
        self.addCleanup(view.close)
        view.engine().addImportPath(str(runtime_root() / "qml"))
        view.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
        view.resize(320, 180)
        view.setInitialProperties({"editor": editor, "sceneId": editor.sceneId, "thumbnail": True})
        view.setSource(QUrl.fromLocalFile(str(UI / "scenes/SceneFeed.qml")))
        feed = qml(view.rootObject())
        view.show()
        self.expect_color(view, QColor("lime"))
        return view, feed

    def projection(self):
        engine = owned(self, QQmlEngine())
        engine.addImportPath(str(runtime_root() / "qml"))
        monitors = Monitors(Preferences(ProfileData(), self.owner), self.owner)
        monitors.setWindowed(True)
        component = QQmlComponent(engine, engine)
        component.loadUrl(QUrl.fromLocalFile(str(UI / "monitors/ProjectionWindow.qml")))
        self.assertTrue(component.isReady(), component.errors())
        window = owned(
            self,
            require_type(
                component.createWithInitialProperties(
                    {"monitors": monitors, "handle": "windowed", "player": self.player}
                ),
                QQuickWindow,
            ),
        )
        self.addCleanup(window.hide)
        window.resize(320, 180)
        window.show()
        self.expect_color(window, QColor("lime"))
        return window, monitors

    def interrupt_renderer(self):
        engine = self.player.engine
        # Terminate only the isolated child. Wait for the full offline notification.
        offline = QSignalSpy(engine.sceneEvent)
        QMetaObject.invokeMethod(engine._supervisor.process, "kill", Qt.ConnectionType.QueuedConnection)
        self.assertTrue(
            wait_until(
                engine.sceneEvent,
                lambda: any(offline.at(i)[0]["type"] == "scene_offline" for i in range(offline.count())),
            )
        )

    def test_reused_epoch_cannot_show_a_retired_texture_before_the_new_frame(self):
        self.green_idle()
        size = QSize(320, 180)
        view = self.surface_view(size)
        view.setColor(QColor("black"))
        surface = qml(view.rootObject())
        targets = QSignalSpy(surface.targetChanged)
        view.show()
        surface.setProperty("sourceSize", size)
        surface.setProperty("epoch", 1)
        self.assertTrue(wait_until(surface.targetChanged, lambda: targets.count() > 0))
        endpoint, width, height = targets.at(0)
        self.player.output("windowed", endpoint, width, height)
        wait_for_signal(surface.frameReady)
        self.expect_color(view, QColor("lime"))
        # Reattach synchronously with no intervening render pass, as when unexposed.
        self.player.detachOutput("windowed")
        surface.setProperty("epoch", 0)
        surface.setProperty("epoch", 1)
        surface.retry()
        replacement, width, height = targets.at(targets.count() - 1)
        self.assertTrue(replacement and replacement != endpoint)
        self.assertEqual(self.pixel(view), QColor("black"))
        self.player.output("windowed", replacement, width, height)
        wait_for_signal(surface.frameReady)
        self.expect_color(view, QColor("lime"))

    def test_reopened_feed_clears_rejection_before_the_first_frame(self):
        self.green_idle()
        editor = self.scene_editor()
        view, feed = self.feed_view(editor)
        original = feed.property("targetId")
        editor.feedFailed.emit(original)
        self.assertTrue(feed.property("failed"))
        feed.setProperty("admitted", False)
        feed.setProperty("admitted", True)
        frames = QSignalSpy(feed.firstFrame)
        self.assertTrue(wait_until(feed.targetIdChanged, lambda: bool(feed.property("targetId"))))
        self.assertNotEqual(feed.property("targetId"), original)
        self.assertEqual(frames.count(), 0)
        self.assertFalse(feed.property("failed"))
        self.expect_color(view, QColor("lime"))

    def test_retry_after_only_receiver_detaches_before_process_loss(self):
        self.green_idle()
        editor = self.scene_editor()
        view, feed = self.feed_view(editor)
        # A transport can report a disconnected peer before QProcess sees the exit.
        feed.detach()
        self.assertTrue(feed.property("streaming"))
        self.assertFalse(editor.needs_idle)
        self.interrupt_renderer()
        self.assertTrue(feed.property("failed"))
        editor.retry()
        self.assertTrue(
            wait_until(feed.targetIdChanged, lambda: bool(feed.property("targetId")), timeout_ms=25000)
        )
        self.expect_color(view, QColor("lime"))

    def test_automatic_countdown_can_wake_an_offline_projection(self):
        self.check_countdown_recovery(receiver_first=False)

    def test_automatic_countdown_after_receiver_disconnects_before_supervisor(self):
        self.check_countdown_recovery(receiver_first=True)

    def check_countdown_recovery(self, *, receiver_first: bool):
        self.green_idle()
        window, monitors = self.projection()
        folder = Path(self.enterContext(TemporaryDirectory()))
        year = YearText(
            "test", Preferences(ProfileData(), self.owner), folder / "test.db", folder, self.owner
        )
        self.addCleanup(year.shutdown)
        now = datetime(2026, 6, 8, 18, 30)
        clock = Countdown(
            CountdownSettings(enabled=True),
            Schedule(Meeting(1, "19:30")),
            self.owner,
            now=lambda: now,
        )
        self.addCleanup(clock.close)
        output = CountdownOutput(clock, self.player, monitors, year, self.owner)
        self.addCleanup(output.shutdown)
        clock.bind(output)
        if receiver_first:
            # Retire the native binding while the audience window is still visible.
            receiver = next(
                item for item in window.findChildren(QQuickItem) if item.property("epoch") is not None
            )
            receiver.setProperty("epoch", 0)
            self.assertFalse(self.player.projecting)
        self.interrupt_renderer()
        self.assertIn("windowed", monitors.property("failures"))
        self.expect_color(window, QColor("black"))
        self.assertFalse(self.player.hasSession)
        now = datetime(2026, 6, 8, 19, 25)
        clock.refresh()
        self.assertIsNotNone(clock.snapshot().frame)
        self.assertTrue(wait_until(self.player.trackChanged, lambda: bool(self.player.hasSession)))
        self.assertEqual(self.player.property("current")["mediaType"], "timer")
        self.assertTrue(
            wait_until(self.player.stateChanged, lambda: bool(self.player.hasVideo), timeout_ms=25000)
        )
        # The dial has a blue background and light digits. Both the green idle
        # frame and the black fallback have no blue channel.
        self.assertTrue(wait_until(window.frameSwapped, lambda: self.pixel(window).blue() > 20, queued=True))
        self.assertFalse(monitors.failures)
        self.assertFalse(monitors.waiting)
        self.assertTrue(self.player.projecting)
        window.hide()
        self.assertFalse(output.state().has_window)

    def test_visible_feed_and_projection_reconnect_after_renderer_loss(self):
        self.green_idle()
        editor = self.scene_editor()
        engine = self.player.engine
        view, feed = self.feed_view(editor)
        window, monitors = self.projection()
        original = feed.property("targetId")
        self.interrupt_renderer()
        self.assertTrue(feed.property("failed"))
        self.assertIn("windowed", monitors.property("failures"))
        self.expect_color(window, QColor("black"))
        editor.retry()
        self.assertTrue(
            wait_until(
                engine.surfaces.stateChanged, lambda: engine.surfaces.state == "ready", timeout_ms=25000
            )
        )
        self.expect_color(view, QColor("lime"))
        self.expect_color(window, QColor("lime"))
        self.assertNotEqual(feed.property("targetId"), original)
        self.assertFalse(feed.property("failed"))
        self.assertFalse(monitors.failures)

    def test_preset_picture_grabs_a_single_real_frame_then_detaches(self):
        # Substitute a generated slide for camera input. Keep the native receiver and QML readback.
        editor = self.scene_editor()
        frame = QImage(160, 90, QImage.Format.Format_RGB32)
        frame.fill(QColor("lime"))
        self.player.present("Slide", frame, source="slides")
        self.wait_for_video()

        class PictureSource(QObject):
            captureRequested = Signal(str, str)
            feedFailed = Signal(str)
            captured = Signal()
            result = QImage()

            @Property(QObject, constant=True)
            def surfaceSession(self):
                return editor.surfaceSession

            @Property(list, constant=True)
            def failedSceneIds(self):
                return []

            @Property(str, constant=True)
            def error(self):
                return ""

            @Property(bool, constant=True)
            def ready(self):
                return True

            @Slot(str, str, int, int, bool, result=str)
            def bindFeed(self, key, endpoint, width, height, thumbnail):
                return editor.bindFeed(editor.property("sceneId"), endpoint, width, height, thumbnail)

            @Slot(str)
            def detachFeed(self, target):
                editor.detachFeed(target)

            @Slot(str, str, QImage)
            def savePicture(self, camera, key, picture):
                self.result = picture
                self.captured.emit()

        view = owned(self, QQuickView())
        self.addCleanup(view.close)
        source = PictureSource(view)
        view.engine().addImportPath(str(runtime_root() / "qml"))
        view.setInitialProperties({"editor": source})
        view.setSource(QUrl.fromLocalFile(str(UI / "scenes/PresetCapture.qml")))
        self.assertEqual(view.status(), QQuickView.Status.Ready, view.errors())
        view.show()
        source.captureRequested.emit("fake", "position")
        wait_for_signal(source.captured)
        self.assertGreater(source.result.pixelColor(160, 90).green(), 200)
        if editor.needs_idle:
            wait_for_signal(editor.surfaceChanged)
        self.assertFalse(editor.needs_idle)

    def test_two_quick_feeds_are_independent_of_selection_and_player_preview(self):
        editor = self.scene_editor()
        frame = QImage(160, 90, QImage.Format.Format_RGB32)
        frame.fill(QColor("lime"))
        self.player.present("Slide", frame, source="slides")
        self.wait_for_video()
        views = []
        for scene in editor.property("document")["scenes"]:
            view = owned(self, QQuickView())
            self.addCleanup(view.close)
            view.engine().addImportPath(str(runtime_root() / "qml"))
            view.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
            view.resize(320, 180)
            view.setInitialProperties({"editor": editor, "sceneId": scene["id"]})
            view.setSource(QUrl.fromLocalFile(str(UI / "scenes/SceneFeed.qml")))
            self.assertEqual(view.status(), QQuickView.Status.Ready, view.errors())
            view.show()
            with self.subTest(scene=scene["name"]):
                wait_for_signal(qml(view.rootObject()).firstFrame)
            views.append(view)
        self.expect_color(views[0], QColor("lime"))
        self.expect_color(views[1], QColor("black"))
        editor.selectScene(editor.property("document")["scenes"][1]["id"])
        views[1].hide()
        preview = self.attach("", QSize(320, 180))
        self.expect_color(preview, QColor("lime"))
        self.expect_color(views[0], QColor("lime"))
        views[0].hide()
        self.assertFalse(editor.needs_idle)

    def test_trim_surface_and_live_content_keep_independent_pixels(self):
        size = QSize(320, 180)
        frame = QImage(size, QImage.Format.Format_RGB32)
        frame.fill(QColor("lime"))
        self.player.present("Slide", frame, source="slides")
        self.wait_for_video()
        display = self.attach("screen", size)
        self.expect_color(display, QColor("lime"))
        trim = TrimEditor(self.owner, self.player.engine.trim)
        self.addCleanup(trim.shutdown)
        video = Path(__file__).parents[1] / "fixtures/media_extract/video.mp4"
        trim.open("clip", "Clip", str(video), "video")
        self.assertTrue(wait_until(trim.stateChanged, lambda: bool(trim.ready)))
        preview = self.attach("", size, trim=trim)
        self.expect_color(preview, QColor("red"))
        self.expect_color(display, QColor("lime"))
        frame.fill(QColor("blue"))
        self.player.present("Slide", frame, source="slides")
        self.expect_color(display, QColor("blue"))
        self.expect_color(preview, QColor("red"))
        trim.preview("invalid", 0, 0)
        self.assertTrue(wait_until(trim.stateChanged, lambda: bool(trim.previewFailed)))
        self.assertTrue(trim.ready)
        trim.close()
        self.expect_color(display, QColor("blue"))
        self.assertEqual(self.failures.count(), 0)

    def test_live_content_transitions_within_one_scene_on_replacement_and_return_to_idle(self):
        editor = self.scene_editor()
        editor.execute("setTransition", {"id": "", "transition": {"kind": "dissolve", "duration": 900}})
        wait_for_signal(editor.saved)
        size = QSize(320, 180)
        frame = QImage(size, QImage.Format.Format_RGB32)
        frame.fill(QColor("blue"))
        path = Path(self.enterContext(TemporaryDirectory())) / "idle.png"
        self.assertTrue(frame.save(str(path)))
        self.player.engine.set_idle(1, str(path), "image")
        wait_for_signal(self.player.engine.idleApplied)
        frame.fill(QColor("lime"))
        self.player.present("Slide", frame, source="slides")
        self.wait_for_video()
        display = self.attach("screen", size)
        self.expect_color(display, QColor("lime"))
        video = Path(__file__).parents[1] / "fixtures/media_extract/video.mp4"
        self.open_track(Track("clip", str(video), "Clip", 2000, "video"))
        self.expect_color(display, QColor(163, 163, 0))
        self.expect_color(display, QColor("red"))
        self.player.closeSession()
        self.expect_color(display, QColor(163, 0, 163))
        self.expect_color(display, QColor("blue"))
        frame.fill(QColor("lime"))
        self.player.present("Slide", frame, source="slides")
        self.expect_color(display, QColor(0, 163, 163))
        self.expect_color(display, QColor("lime"))
        for color, mix in (("red", QColor(163, 163, 0)), ("blue", QColor(163, 0, 163))):
            still = path.with_name(f"{color}.png")
            frame.fill(QColor(color))
            self.assertTrue(frame.save(str(still)))
            self.open_track(Track(color, str(still), color, 0, "image"))
            self.expect_color(display, mix)
            self.expect_color(display, QColor(color))

    def test_scene_draft_remains_private_until_commit_and_does_not_move_player(self):
        editor = self.scene_editor()
        layer = editor.property("scene")["layers"][0]
        editor.selectLayer(layer["id"])
        size = QSize(320, 180)
        frame = QImage(size, QImage.Format.Format_RGB32)
        frame.fill(QColor("lime"))
        self.player.present("Slide", frame, source="slides")
        self.wait_for_video()
        preview = self.attach("", size)
        display = self.attach("projector", size)
        canvas = self.attach("", size, editor=editor)
        self.expect_color(canvas, QColor("lime"))
        self.expect_color(display, QColor("lime"))
        editor.draft(layer | {"x": 0.6})
        self.expect_color(canvas, QColor("black"))
        self.expect_color(display, QColor("lime"))
        editor.execute("updateLayer", {"id": layer["id"], "x": 0.6})
        self.expect_color(display, QColor("black"))
        self.expect_color(preview, QColor("lime"))
        editor.bindSurface("", 0, 0)
        editor.execute("undo", {})
        self.expect_color(display, QColor("lime"))
        self.assertFalse(editor.error)

    def test_live_content_keeps_updating_when_other_targets_leave(self):
        player = self.player
        frame = QImage(32, 24, QImage.Format.Format_RGB32)
        frame.fill(QColor("red"))
        epoch = player.present("Slide", frame, source="slides")
        self.wait_for_video()
        preview = self.attach("", frame.size())
        display = self.attach("display1", QSize(320, 180))
        floating = self.attach("windowed", QSize(1920, 1080))
        player.output("display2", "invalid", 320, 180)
        wait_for_signal(player.outputFailed)
        self.assertEqual(self.failures.at(0)[0], "display2")
        second = self.attach("display2", QSize(240, 320))

        def update(color: str, *views: QQuickView) -> None:
            frame.fill(QColor(color))
            player.submit_frame(epoch, frame)
            for view in views:
                self.expect_color(view, QColor(color))

        update("lime", display, preview, floating, second)
        player.detachOutput("windowed")
        floating.close()
        update("blue", display, preview, second)
        player.detachPreview()
        preview.close()
        update("red", display, second)
        self.assertEqual(self.failures.count(), 1)
        self.assertFalse(player.previewFailed)
        self.assertTrue(player.playing)

    def test_paused_video_can_add_and_remove_audience_windows_independently(self):
        video = Path(__file__).parents[1] / "fixtures/media_extract/video.mp4"
        self.open_track(Track("clip", str(video), "Clip", 2000, "video"))
        preview = self.attach("", self.player.property("videoSize"))
        display = self.attach("display1", QSize(320, 240))
        floating = self.attach("windowed", QSize(1920, 1080))
        self.assertLess(self.pixel(floating, 0.04).value(), 65)
        self.assertGreater(self.pixel(floating).red(), 180)
        self.assertGreater(self.pixel(display, 0.04).red(), 180)
        self.player.detachOutput("windowed")
        floating.close()
        self.assertFalse(self.player.previewFailed)
        self.assertGreater(self.pixel(preview).red(), 180)
        second = self.attach("display2", QSize(320, 180))
        self.player.detachPreview()
        preview.close()
        self.assertGreater(self.pixel(second).red(), 180)
        self.assertGreater(self.pixel(display).red(), 180)
        self.assertEqual(self.failures.count(), 0)
        self.assertFalse(self.player.playing)

    def test_prepared_still_fits_each_target_and_reset_reaches_both(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "split.png"
        frame = QImage(32, 24, QImage.Format.Format_RGB32)
        frame.fill(QColor("red"))
        for y in range(24):
            for x in range(16, 32):
                frame.setPixelColor(x, y, QColor("blue"))
        self.assertTrue(frame.save(str(path)))
        self.open_track(Track("still", str(path), "Still", 0, "image", framing=ImageTransform(2, 1.5, 0)))
        normal = self.attach("display1", QSize(320, 240))
        wide = self.attach("display2", QSize(640, 240))
        self.assertGreater(self.pixel(normal, 0.8).red(), 180)
        self.assertGreater(self.pixel(wide, 0.8).blue(), 180)
        self.player.editor.reset(False)
        self.expect_color(normal, QColor("blue"), 0.65)
        self.expect_color(wide, QColor("black"), 0.1)
        self.assertEqual(self.failures.count(), 0)
