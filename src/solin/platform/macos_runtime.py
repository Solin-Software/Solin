"""Qualify CoreMedia, the private CoreMediaIO loader and Qt Quick without opening a camera."""

import json
import sys
from collections.abc import Sequence
from importlib import import_module
from pathlib import Path
from typing import Protocol, cast

from PySide6.QtCore import SignalInstance

from solin.core.media.paths import runtime_root


class _SurfaceSignals(Protocol):
    """Signals exported by the native GpuSurface QML type."""

    targetChanged: SignalInstance
    errorChanged: SignalInstance


def _verify_surface(ui: Path, root: Path) -> None:
    from PySide6.QtCore import QEventLoop, QSize, QTimer, QUrl
    from PySide6.QtQuick import QQuickView

    view = QQuickView()
    try:
        view.engine().addImportPath(str(root / "qml"))
        view.setSource(QUrl.fromLocalFile(str(ui / "playback/VideoSurface.qml")))
        surface = view.rootObject()
        if surface is None:
            raise RuntimeError(
                "Cannot load the video surface: " + " ".join(e.toString() for e in view.errors())
            )

        loop = QEventLoop()
        deadline = QTimer(loop, singleShot=True, interval=5000)
        deadline.timeout.connect(loop.quit)
        attached = False

        def target_changed(endpoint: str, width: int, height: int) -> None:
            nonlocal attached
            attached = bool(endpoint) and width > 0 and height > 0
            if attached:
                loop.quit()

        signals = cast(_SurfaceSignals, surface)
        signals.targetChanged.connect(target_changed)
        signals.errorChanged.connect(loop.quit)
        view.resize(64, 64)
        view.show()
        surface.setProperty("sourceSize", QSize(64, 64))
        surface.setProperty("epoch", 1)
        if not attached and not surface.property("error"):
            deadline.start()
            loop.exec()
        if not attached:
            raise RuntimeError(surface.property("error") or "No native surface endpoint")
    finally:
        view.close()


def _verify(ui: Path) -> None:
    if sys.platform != "darwin":
        raise RuntimeError("macOS runtime qualification requires macOS.")

    from PySide6.QtGui import QGuiApplication

    # Load both TLS implementations in the same process, as in a desktop session.
    import_module("ssl")
    import_module("cryptography.x509")
    # Exercise the same extension modules used for camera format discovery.
    import_module("CoreMedia")
    root = runtime_root()
    if not (root / "pylibobs").is_dir():
        raise RuntimeError("Missing prepared media runtime")
    sys.path.insert(0, str(root))
    try:
        # Bind the same ABI as CameraOutput without requiring the OBS camera extension.
        import_module("pylibobs.macos_camera")._native()
    finally:
        sys.path.pop(0)
    app = QGuiApplication(["Solin"])
    if app.platformName() != "cocoa":
        raise RuntimeError("Native presentation requires the Cocoa Qt backend.")
    _verify_surface(ui, root)


def main(arguments: Sequence[str], ui: Path) -> int:
    """Return a single machine-readable result before desktop initialization."""
    result: dict[str, object] = {"schema": "solin.macos-runtime.v1", "ok": False}
    if list(arguments) != ["--verify-macos-runtime"]:
        result["error"] = "ValueError"
        print("Usage: --verify-macos-runtime", file=sys.stderr)
        status = 2
    else:
        try:
            _verify(ui)
        except Exception as error:  # noqa: BLE001 - report loader and native failures across the CLI boundary
            result["error"] = type(error).__name__
            print(str(error), file=sys.stderr)
            status = 1
        else:
            result["ok"] = True
            status = 0
    print(json.dumps(result, separators=(",", ":")), flush=True)
    return status
