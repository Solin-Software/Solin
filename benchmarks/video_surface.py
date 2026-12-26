"""Measure first texture import and repeated preview attachment on a real graphics device."""

import argparse
import math
from pathlib import Path
from statistics import median
from time import perf_counter

import psutil
from PySide6.QtCore import QSize, QTimer, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickView

from solin.bootstrap import UI, configure_graphics
from solin.core.media.engine import PlaybackEngine
from solin.core.media.paths import runtime_root
from tests.support.qml import qml


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path)
    parser.add_argument("--runs", type=int, default=10)
    parser.add_argument("--width", type=int, default=1280)
    args = parser.parse_args()
    if not args.video.is_file() or args.runs < 1 or args.width < 16:
        parser.error("Supply a local video, a positive run count and a width of at least 16")

    configure_graphics()
    app = QGuiApplication([])
    view = QQuickView()
    view.engine().addImportPath(str(runtime_root() / "qml"))
    view.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
    view.resize(args.width, round(args.width * 9 / 16))
    view.setSource(QUrl.fromLocalFile(str(UI / "playback/VideoSurface.qml")))
    surface = qml(view.rootObject())
    if not surface:
        raise RuntimeError("Prepare the native runtime before measuring preview")
    player = PlaybackEngine()
    timeout = QTimer(singleShot=True, interval=25000)
    samples: list[float] = []
    process = psutil.Process()

    def fail(reason: str) -> None:
        print("Preview failed", reason)
        app.exit(1)

    def state(message: dict) -> None:
        if message["state"] in {"error", "ended"}:
            fail(message["error"] or message["state"])
        elif message["videoWidth"] and not samples and not surface.property("epoch"):
            surface.setProperty("sourceSize", QSize(message["videoWidth"], message["videoHeight"]))
            surface.setProperty("epoch", 1)

    def attach() -> None:
        nonlocal start
        start = perf_counter()
        surface.setProperty("epoch", 1)

    def ready() -> None:
        samples.append((perf_counter() - start) * 1000)
        if len(samples) > args.runs:
            warm = sorted(samples[1:])
            rss = process.memory_info().rss / 2**20
            print(
                f"First import {samples[0]:.1f} ms, reattach n={len(warm)} "
                f"P50 {median(warm):.1f} ms P95 {warm[math.ceil(0.95 * len(warm)) - 1]:.1f} ms, "
                f"GUI RSS {rss:.1f} MiB"
            )
            app.quit()
            return
        if len(samples) == 1:
            player.command(1, "pause")
        surface.setProperty("epoch", 0)
        timeout.start()
        QTimer.singleShot(0, attach)

    def target(endpoint: str, width: int, height: int) -> None:
        player.command(1, "preview", endpoint=endpoint, width=width, height=height)

    surface.frameReady.connect(ready)
    surface.targetChanged.connect(target)
    surface.errorChanged.connect(
        lambda: fail(surface.property("error")) if surface.property("error") else None
    )
    player.stateChanged.connect(state)
    player.previewFailed.connect(lambda _, error: fail(error))
    timeout.timeout.connect(lambda: fail("timeout"))
    timeout.start()
    view.show()
    start = perf_counter()
    player.open(1, str(args.video.resolve()), 0.0, 1.0)
    try:
        result = app.exec()
        return result or int(len(samples) != args.runs + 1)
    finally:
        view.close()
        player.wait_for_shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
