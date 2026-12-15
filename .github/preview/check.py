"""Exercise the actual QML type and a disposable test-pattern session."""
from pathlib import Path
import os
import sys

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickView
from solin.core.media.engine import PlaybackEngine
from solin.core.media.paths import runtime_root

app = QGuiApplication([])
view = QQuickView()
view.engine().addImportPath(str(runtime_root() / "qml"))
view.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
view.resize(640, 480)
view.setSource(QUrl.fromLocalFile(str(Path(__file__).with_name("VideoSurface.qml").resolve())))
surface = view.rootObject()
assert surface, view.errors()
print("Renderer:", view.rendererInterface().graphicsApi(), flush=True)
engine = PlaybackEngine()
captures = 0
unsupported = False


def fail(reason):
    print(f"::error::Preview not verified: {reason}", flush=True)
    app.exit(1)


def state(event):
    print(event, flush=True)
    if unsupported and event["state"] == "playing":
        print("::warning::No native EGL fences. Confirmed playback resumes after unavailable preview. DMA-BUF not validated.")
        app.quit()
    elif event["state"] in ("error", "ended"):
        fail(event["state"])
    elif event["state"] == "paused" and event["hasVideo"]:
        surface.setProperty("epoch", 1)


def snapshot():
    global captures
    image = view.grabWindow()
    captures += 1
    if not image.save(f"build/preview-{captures}.png"):
        return fail("capture failed")
    center = image.pixelColor(image.width() // 2, image.height() // 2)
    print("Center RGB", center.name(), flush=True)
    if center.red() < 180 or max(center.green(), center.blue()) > 65:
        return fail("invalid texture format or empty frame")
    if captures == 2:
        app.quit()
    else:
        surface.setProperty("epoch", 0)
        view.resize(800, 480)
        QTimer.singleShot(0, lambda: surface.setProperty("epoch", 1))


def target(endpoint, width, height):
    print("Binding" if endpoint else "Detaching", width, height, flush=True)
    engine.command(1, "preview", endpoint=endpoint, width=width, height=height)


surface.targetChanged.connect(target)
surface.frameReady.connect(snapshot)
surface.errorChanged.connect(lambda: fail(surface.property("error")) if surface.property("error") else None)
engine.stateChanged.connect(state)
def unavailable(_, reason):
    global unsupported
    if os.getenv("PROBE_NO_NATIVE_FENCE") and reason == "surface_unavailable":
        unsupported = True
        engine.command(1, "play")
    else:
        fail(reason)


engine.previewFailed.connect(unavailable)
view.show()
QTimer.singleShot(30000, lambda: fail("timeout"))
engine.open(1, str(Path("tests/fixtures/media_extract/video.mp4").resolve()), 0, 1)
engine.command(1, "pause")
rc = app.exec()
view.close()
engine.wait_for_shutdown()
sys.exit(rc or int(not unsupported and captures != 2))
