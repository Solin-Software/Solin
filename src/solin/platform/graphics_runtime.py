"""Offline checks of video and application window delivery to Qt Quick."""

import json
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Protocol, cast
from uuid import uuid4

from PySide6.QtCore import QEventLoop, QSize, Qt, QTimer, QUrl, SignalInstance
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPaintEvent, QRasterWindow
from PySide6.QtQuick import QQuickView

from solin.core.media.engine import PlaybackEngine
from solin.core.media.paths import runtime_root
from solin.platform.graphics import GraphicsDevice, inspect_device


class _Surface(Protocol):
    targetChanged: SignalInstance
    errorChanged: SignalInstance
    frameReady: SignalInstance


class _Probe:
    def __init__(self, ui: Path):
        self.view = QQuickView()
        self.view.engine().addImportPath(str(runtime_root() / "qml"))
        self.view.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
        self.view.resize(320, 240)
        self.view.setSource(QUrl.fromLocalFile(str(ui / "playback/VideoSurface.qml")))
        self.surface = self.view.rootObject()
        if self.surface is None:
            raise RuntimeError(
                "Cannot load video surface: " + " ".join(e.toString() for e in self.view.errors())
            )
        self.loop = QEventLoop()
        self.player = PlaybackEngine()
        self.device: GraphicsDevice | None = None
        self.failure = ""
        self.ready = False
        self.epoch = 1
        signals = cast(_Surface, self.surface)
        signals.errorChanged.connect(lambda: self._fail(self.surface.property("error")))
        signals.frameReady.connect(self._ready)
        self.view.sceneGraphInitialized.connect(self._inspect, Qt.ConnectionType.DirectConnection)
        self.view.sceneGraphError.connect(lambda _, reason: self._fail(reason))

    def _inspect(self) -> None:
        # Qt owns the graphics context on this thread. Never call GUI methods here.
        try:
            self.device = inspect_device(self.view)
        except Exception as error:  # noqa: BLE001 - exceptions cannot propagate through a Qt callback
            self.failure = str(error) or type(error).__name__

    def _fail(self, reason: str) -> None:
        if reason:
            self.failure = reason
            self.loop.quit()

    def _ready(self) -> None:
        self.ready = True
        self.loop.quit()

    def _wait(self, stage: str, done: Callable[[], bool], timeout: int = 6000) -> None:
        deadline = QTimer(singleShot=True, interval=timeout)
        deadline.timeout.connect(self.loop.quit)
        deadline.start()
        try:
            while not self.failure:
                if done():
                    return
                if not deadline.isActive():
                    raise RuntimeError(f"Timeout during {stage}")
                self.loop.exec()
            raise RuntimeError(f"{stage}: {self.failure}")
        finally:
            deadline.stop()

    def _expect(self, channel: int | None) -> bool:
        """Check one dominant RGB channel, or black when the source is absent."""
        image = self.view.grabWindow()
        if image.isNull():
            raise RuntimeError("Empty Qt Quick readback")
        pixel = image.pixelColor(image.width() // 2, image.height() // 2)
        rgb = pixel.red(), pixel.green(), pixel.blue()
        if getattr(self, "_last", None) != rgb:
            self._last = rgb
            print("DIAG: QML", rgb, file=sys.stderr)
        return all(value > 180 if index == channel else value < 65 for index, value in enumerate(rgb))

    def _attach(self, size: QSize) -> None:
        self.ready = False
        self.surface.setProperty("sourceSize", size)
        self.surface.setProperty("epoch", self.epoch)
        self._wait("first shared texture", lambda: self.ready)

    def start(self) -> GraphicsDevice:
        self.view.frameSwapped.connect(self.loop.quit, Qt.ConnectionType.QueuedConnection)
        self.view.show()
        self._wait("graphics initialization", lambda: self.device is not None)
        assert self.device is not None
        return self.device

    def close(self) -> None:
        self.surface.setProperty("epoch", 0)
        self.player.wait_for_shutdown()
        self.view.close()


class _PlaybackProbe(_Probe):
    def __init__(self, ui: Path, video: Path):
        super().__init__(ui)
        self.video = video
        self.state: dict = {}
        cast(_Surface, self.surface).targetChanged.connect(self._target)
        self.player.previewFailed.connect(lambda _, reason: self._fail(reason))
        self.player.stateChanged.connect(self._state)

    def _state(self, event: dict) -> None:
        self.state = event
        if event["state"] == "error":
            self._fail(event["error"] or "Video playback failed")
        self.loop.quit()

    def _target(self, endpoint: str, width: int, height: int) -> None:
        self.player.command(self.epoch, "preview", endpoint=endpoint, width=width, height=height)

    def run(self) -> str:
        device = self.start()
        self.player.open(self.epoch, str(self.video), 0, 1, start_paused=True)
        self._wait(
            "video decode",
            lambda: self.state.get("state") == "paused" and self.state["videoWidth"] > 0,
            25000,
        )
        if not device.reason:
            self._attach(QSize(self.state["videoWidth"], self.state["videoHeight"]))
            if not self._expect(0):
                raise RuntimeError("Expected the red video fixture on the QML surface")
        self.player.command(self.epoch, "play")
        self._wait("playback progress", lambda: self.state.get("position", 0) > 0)
        if device.reason:
            return device.reason
        self.surface.setProperty("epoch", 0)
        self.epoch += 1
        self.player.open_content(self.epoch)
        # The second frame must replace the first without a resize or reattachment.
        frame = QImage(64, 48, QImage.Format.Format_RGB32)
        frame.fill(QColor("lime"))
        self.player.submit_frame(self.epoch, frame)
        self._attach(frame.size())
        if not self._expect(1):
            raise RuntimeError("Expected green after switching to live content")
        frame.fill(QColor("blue"))
        self.player.submit_frame(self.epoch, frame)
        self._wait("live frame replacement", lambda: self._expect(2))
        return ""


class _Fixture(QRasterWindow):
    def __init__(self, title: str, color: str, loop: QEventLoop):
        super().__init__()
        self.setTitle(title)
        self.setGeometry(40, 80, 240, 150)
        self.color = QColor(color)
        self.loop = loop
        self.painted = False

    def paintEvent(self, event: QPaintEvent) -> None:
        with QPainter(self) as painter:
            painter.fillRect(event.rect(), self.color)
        if not self.painted:
            self.painted = True
            self.loop.quit()


class _WindowProbe(_Probe):
    """Use one scene and editor surface across the loss and return of a disposable window."""

    def __init__(self, ui: Path):
        super().__init__(ui)
        self.title = f"Solin capture {uuid4().hex}"
        self.choices: dict | None = None
        self.missing: list[str] | None = None
        cast(_Surface, self.surface).targetChanged.connect(self._target)
        self.player.sceneEvent.connect(self._scene)
        self.player.editorFailed.connect(self._fail)

    def _target(self, endpoint: str, width: int, height: int) -> None:
        self.player.command(0, "editor", endpoint=endpoint, width=width, height=height)

    def _scene(self, event: dict) -> None:
        if event.get("command") == "window_choices":
            self.choices = event
        elif event.get("error") or event["type"] == "scene_offline":
            self._fail("Scene processing failed")
        elif "missingWindowLayerIds" in event:
            self.missing = event["missingWindowLayerIds"]
            print("DIAG: missing", len(self.missing), file=sys.stderr)
        self.loop.quit()

    def _show(self, color: str) -> _Fixture:
        window = _Fixture(self.title, color, self.loop)
        window.show()
        self._wait("fixture exposure", lambda: window.painted and window.isExposed())
        return window

    def run(self) -> str:
        from solin.core.media.sidecar.window_capture import platform_name
        from solin.features.scenes.commands import edit, fresh

        self.view.setPosition(340, 80)
        device = self.start()
        window = self._show("red")
        try:
            self.player.command(0, "window_choices", serial=1)
            self._wait("window discovery", lambda: self.choices is not None, 25000)
            assert self.choices is not None
            if self.choices.get("error") == "screen_permission" and sys.platform == "darwin":
                return "Screen Recording access unavailable"
            if self.choices.get("error"):
                raise RuntimeError("Window discovery failed")
            matches = [row for row in self.choices["choices"] if self.title in row["label"]]
            if len(matches) != 1:
                raise RuntimeError("Expected one disposable window")
            if device.reason:
                return device.reason
            settings = dict(
                matches[0],
                platform=platform_name(),
                priority="title",
                method="auto",
                cursor=False,
                clientArea=True,
            )
            document = fresh(("Default", "Media", "Capture"), [])
            scene = document["scenes"][1]
            edit(
                {},
                document,
                "addLayer",
                dict(sceneId=scene["id"], kind="window", name="Test", window=settings),
            )
            layer_id = scene["layers"][0]["id"]
            self.player.command(
                0,
                "scenes",
                serial=2,
                document=dict(document, cameras=[]),
                profileId="probe",
                sceneId=scene["id"],
                layerId="",
                liveId="",
            )
            self._attach(QSize(320, 180))
            self._wait("red window", lambda: self.missing == [] and self._expect(0), 10000)
        finally:
            window.close()
        self._wait("window loss", lambda: self.missing == [layer_id] and self._expect(None), 10000)
        window = self._show("blue")
        try:
            self._wait(
                "blue window after reconnection", lambda: self.missing == [] and self._expect(2), 12000
            )
        finally:
            window.close()
        return ""


def main(arguments: Sequence[str], ui: Path) -> int:
    capture = list(arguments) == ["--verify-graphics-runtime", "--window-capture"]
    if not capture and (
        len(arguments) != 2 or arguments[0] != "--verify-graphics-runtime" or not Path(arguments[1]).is_file()
    ):
        print("Usage: --verify-graphics-runtime <red video fixture> | --window-capture", file=sys.stderr)
        return 2
    app = QGuiApplication(["Solin"])
    schema = "solin.window-capture.v1" if capture else "solin.graphics.v1"
    result = {"schema": schema, "platform": app.platformName(), "status": "failed"}
    probe = None
    try:
        probe = _WindowProbe(ui) if capture else _PlaybackProbe(ui, Path(arguments[1]).resolve())
        try:
            reason = probe.run()
        finally:
            probe.close()
        result["status"] = "unsupported" if reason else "passed"
        result["reason"] = reason
    except Exception as error:  # noqa: BLE001 - preserve diagnostics across the process boundary
        result["reason"] = str(error) or type(error).__name__
    if probe and probe.device:
        result.update(renderer=probe.device.renderer, device=probe.device.device)
    print(json.dumps(result), flush=True)
    return int(result["status"] == "failed")
