"""Offline check of the packaged decoder, native frame exchange and Qt Quick presentation."""

import json
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Protocol, cast

from PySide6.QtCore import QEventLoop, QSize, Qt, QTimer, QUrl, SignalInstance
from PySide6.QtGui import QColor, QGuiApplication, QImage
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
        self.state: dict = {}
        self.ready = False
        self.epoch = 1
        signals = cast(_Surface, self.surface)
        signals.targetChanged.connect(self._target)
        signals.errorChanged.connect(lambda: self._fail(self.surface.property("error")))
        signals.frameReady.connect(self._ready)
        self.player.previewFailed.connect(lambda _, reason: self._fail(reason))
        self.player.stateChanged.connect(self._state)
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

    def _state(self, event: dict) -> None:
        self.state = event
        if event["state"] == "error":
            self._fail(event["error"] or "Video playback failed")
        self.loop.quit()

    def _ready(self) -> None:
        self.ready = True
        self.loop.quit()

    def _target(self, endpoint: str, width: int, height: int) -> None:
        self.player.command(self.epoch, "preview", endpoint=endpoint, width=width, height=height)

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

    def _expect(self, channel: int) -> bool:
        image = self.view.grabWindow()
        if image.isNull():
            raise RuntimeError("Empty Qt Quick readback")
        pixel = image.pixelColor(image.width() // 2, image.height() // 2)
        rgb = pixel.red(), pixel.green(), pixel.blue()
        return all(value > 180 if index == channel else value < 65 for index, value in enumerate(rgb))

    def _attach(self, size: QSize) -> None:
        self.ready = False
        self.surface.setProperty("sourceSize", size)
        self.surface.setProperty("epoch", self.epoch)
        self._wait("first shared texture", lambda: self.ready)

    def run(self, video: Path) -> None:
        self.view.frameSwapped.connect(self.loop.quit, Qt.ConnectionType.QueuedConnection)
        self.view.show()
        self._wait("graphics initialization", lambda: self.device is not None)
        assert self.device is not None
        self.player.open(self.epoch, str(video), 0, 1, start_paused=True)
        self._wait(
            "video decode",
            lambda: self.state.get("state") == "paused" and self.state["videoWidth"] > 0,
            25000,
        )
        if not self.device.reason:
            self._attach(QSize(self.state["videoWidth"], self.state["videoHeight"]))
            if not self._expect(0):
                raise RuntimeError("Expected the red video fixture on the QML surface")
        self.player.command(self.epoch, "play")
        self._wait("playback progress", lambda: self.state.get("position", 0) > 0)
        if self.device.reason:
            return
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

    def close(self) -> None:
        self.surface.setProperty("epoch", 0)
        self.player.wait_for_shutdown()
        self.view.close()


def main(arguments: Sequence[str], ui: Path) -> int:
    if len(arguments) != 2 or arguments[0] != "--verify-graphics-runtime" or not Path(arguments[1]).is_file():
        print("Usage: --verify-graphics-runtime <red video fixture>", file=sys.stderr)
        return 2
    app = QGuiApplication(["Solin"])
    result = {"schema": "solin.graphics.v1", "platform": app.platformName(), "status": "failed"}
    probe = None
    try:
        probe = _Probe(ui)
        try:
            probe.run(Path(arguments[1]).resolve())
        finally:
            probe.close()
        assert probe.device is not None
        result["status"] = "unsupported" if probe.device.reason else "passed"
        result["reason"] = probe.device.reason
    except Exception as error:  # noqa: BLE001 - preserve diagnostics across the process boundary
        result["reason"] = str(error) or type(error).__name__
    if probe and probe.device:
        result.update(renderer=probe.device.renderer, device=probe.device.device)
    print(json.dumps(result), flush=True)
    return int(result["status"] == "failed")
