from __future__ import annotations

import os
import runpy
import subprocess
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from solin.core.foundation.runtime_paths import RuntimePaths
from solin.desktop.browser import create_browser_session
from tests._http import ThreadingLoopbackHTTPServer
from tests._paths import REPO_ROOT


class _Site(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        title = "Second page" if self.path == "/second" else "First page"
        page = (
            f"<!doctype html><title>{title}</title>"
            "<style>body{margin:0;background:#16a750;height:1600px}</style>"
            '<input id="state" value="initial">'
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(page)))
        self.end_headers()
        self.wfile.write(page)

    def log_message(self, *_args) -> None:
        return


def test_browser_sessions_are_stable_and_isolated_by_full_profile_id(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "sideview.quick", SimpleNamespace(register_types=lambda: None))
    paths = RuntimePaths.from_roots(data_dir=tmp_path / "data", cache_dir=tmp_path / "cache")

    first = create_browser_session("client/one", runtime_paths=paths)
    repeated = create_browser_session("client/one", runtime_paths=paths)
    second = create_browser_session("client_one", runtime_paths=paths)

    assert first.registered
    assert first.sessionDataRoot == str(paths.data_dir / "NativeWebView")
    assert first.sessionId == repeated.sessionId
    assert first.sessionId != second.sessionId
    assert all(session.sessionId.isalnum() for session in (first, second))


@pytest.mark.parametrize("mode", ["native", "missing-registration"])
def test_browser_through_desktop_entrypoint(mode, tmp_path):
    if mode == "native" and (sys.platform != "win32" or os.environ.get("QT_QPA_PLATFORM") != "windows"):
        pytest.skip("run with QT_QPA_PLATFORM=windows for the native WebView2 smoke")

    with ThreadingLoopbackHTTPServer(_Site) as server:
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        try:
            process = subprocess.run(
                [sys.executable, "-m", "tests.integration.test_desktop_browser", mode,
                 str(tmp_path), f"http://127.0.0.1:{server.server_port}"],
                cwd=REPO_ROOT,
                env={
                    **os.environ,
                    "QT_QPA_PLATFORM": "windows" if mode == "native" else "offscreen",
                    "PYTHONPATH": os.pathsep.join(filter(None, (
                        str(REPO_ROOT / "src"), os.environ.get("PYTHONPATH"),
                    ))),
                    "SOLIN_IPC_SERVER_NAME": f"sln-browser-{uuid4().hex[:12]}",
                },
                capture_output=True,
                text=True,
                timeout=50,
            )
        finally:
            server.shutdown()
            worker.join()

    assert process.returncode == 0, process.stdout + process.stderr
    assert f"browser smoke passed: {mode}" in process.stdout


def _exercise_workspace(window, mode: str, base_url: str, paths: RuntimePaths) -> None:
    from PySide6.QtCore import QEventLoop, QMetaObject, QPointF, Qt, QTimer
    from PySide6.QtGui import QImage
    from PySide6.QtQuick import QQuickItem
    from PySide6.QtTest import QTest

    def find(name: str):
        obj = window.findChild(QQuickItem, name)
        assert obj is not None, name
        return obj

    def wait_for(predicate, label: str) -> None:
        # Run Qt's event loop so the render thread can enter SideView's Python
        # scene-graph callback while the GUI thread waits for a frame.
        loop = QEventLoop()
        for _ in range(140):
            if predicate():
                return
            QTimer.singleShot(25, loop.quit)
            loop.exec()
        raise AssertionError(label)

    def click(name: str) -> None:
        item = find(name)
        midpoint = QPointF(item.width() / 2, item.height() / 2)
        QTest.mouseClick(window, Qt.MouseButton.LeftButton, pos=item.mapToScene(midpoint).toPoint())

    def check_green(image: QImage, x: int, y: int) -> None:
        assert not image.isNull()
        pixel = image.pixelColor(x, y)
        assert pixel.green() > 140 and pixel.red() < 60 and pixel.blue() < 120, pixel.name()

    page = find("desktopBrowserPage")
    sidebar = find("desktopSidebar")
    assert window.property("selectedDestination") == "browser"
    assert window.property("enabledDestinations") == ["browser"]
    assert not window.property("profileEnabled")
    wait_for(lambda: sidebar.width() == window.property("drawerWidth"), "fallback kept sidebar closed")
    assert window.property("overlayCoverRequest") > 0

    if mode == "missing-registration":
        assert page.property("unavailable")
        assert window.findChild(QQuickItem, "desktopBrowserSurface") is None
        assert not find("desktopBrowserAddress").isEnabled()
        return

    surface = find("desktopBrowserSurface")
    assert surface.property("overlayState") == "placeholder"
    assert not surface.property("nativeHostVisible")
    assert QMetaObject.invokeMethod(window, "closeSidebar")
    wait_for(
        lambda: surface.property("initializationState") == "ready" and surface.property("nativeHostVisible"),
        "WebView2 did not become visible after releasing the placeholder",
    )
    assert Path(surface.property("sessionDataRoot")) == paths.data_dir / "NativeWebView"

    address = find("desktopBrowserAddress")
    for endpoint, title in [("/first", "First page"), ("/second", "Second page")]:
        address.forceActiveFocus(Qt.FocusReason.OtherFocusReason)
        address.setProperty("text", base_url + endpoint)
        QTest.keyClick(window, Qt.Key.Key_Return)
        wait_for(
            lambda expected=title: surface.property("title") == expected and not surface.property("loading"),
            title,
        )
    assert (paths.data_dir / "NativeWebView" / "sessions" / surface.property("sessionId")).is_dir()
    wait_for(find("desktopBrowserBack").isEnabled, "history did not expose Back")
    click("desktopBrowserBack")
    wait_for(lambda: surface.property("title") == "First page", "Back did not navigate")
    wait_for(find("desktopBrowserForward").isEnabled, "history did not expose Forward")
    click("desktopBrowserForward")
    wait_for(lambda: surface.property("title") == "Second page", "Forward did not navigate")

    captured, scripts = {}, {}
    surface.captureFinished.connect(lambda key, data, error: captured.update({key: (data, error)}))
    surface.javaScriptFinished.connect(lambda key, value, error: scripts.update({key: (value, error)}))

    def evaluate(script):
        request = surface.runJavaScript(script)
        assert request > 0
        wait_for(lambda: request in scripts, script)
        value, error = scripts[request]
        assert not error, error
        return value

    evaluate("document.querySelector('#state').value = 'preserved'; window.scrollTo(0, 240)")
    host = surface.property("hostWindow")
    capture = surface.captureFrame()
    assert capture > 0
    wait_for(lambda: capture in captured, "WebView2 capture did not finish")
    data, error = captured[capture]
    assert not error, error
    image = QImage.fromData(data)
    check_green(image, image.width() // 2, image.height() // 2)

    page_geometry = (page.x(), page.y(), page.width(), page.height())
    click("desktopMenu")
    wait_for(lambda: sidebar.width() == window.property("drawerWidth"), "snapshot kept sidebar closed")
    assert surface.property("overlayState") == "snapshot"
    assert not surface.property("nativeHostVisible")
    assert (page.x(), page.y(), page.width(), page.height()) == page_geometry
    snapshot = page.grabToImage()
    wait_for(lambda: not snapshot.image().isNull(), "the covered page did not render")
    screenshot = snapshot.image()
    check_green(screenshot, screenshot.width() - 100, screenshot.height() // 2)

    click("desktopMenu")
    wait_for(lambda: not window.property("sidebarActive") and surface.property("nativeHostVisible"),
             "the browser did not return after closing the sidebar")
    assert surface.property("hostWindow") is host
    assert evaluate("document.querySelector('#state').value") == "preserved"
    assert evaluate("window.scrollY") == 240


def _run_entrypoint_smoke(mode: str, directory: Path, base_url: str) -> None:
    from PySide6.QtCore import QCoreApplication, QMetaObject, QSettings, QTimer
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickWindow

    from solin.desktop import application

    paths = RuntimePaths.from_roots(data_dir=directory / "data", cache_dir=directory / "cache")
    RuntimePaths.from_standard_locations = classmethod(lambda _cls: paths)
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    for scope in QSettings.Scope.UserScope, QSettings.Scope.SystemScope:
        QSettings.setPath(QSettings.Format.IniFormat, scope, str(directory / "settings"))

    def exercise(window):
        try:
            _exercise_workspace(window, mode, base_url, paths)
        except Exception:  # noqa: BLE001 - propagate a GUI callback failure to the child exit code
            traceback.print_exc()
            window.close()
            QCoreApplication.exit(1)
        else:
            print(f"browser smoke passed: {mode}", flush=True)
            window.close()

    timeline = application.startup_timeline()
    mark = timeline.mark

    def observe_startup(name, **kwargs):
        result = mark(name, **kwargs)
        if name == "qml_root_created":
            window = next(
                window for window in QGuiApplication.topLevelWindows()
                if isinstance(window, QQuickWindow) and window.objectName() == "desktopMain"
            )
            # The native host has yet to run its queued initialization.
            assert QMetaObject.invokeMethod(window, "openSidebar")
            assert window.property("overlayCoverRequest") > 0
            QTimer.singleShot(0, lambda: exercise(window))
        return result

    timeline.mark = observe_startup
    sys.modules["PySide6.QtWidgets"] = None
    if mode == "missing-registration":
        sys.modules["sideview.quick"] = None
    sys.argv = ["solin.desktop"]
    try:
        runpy.run_module("solin.desktop", run_name="__main__", alter_sys=True)
    finally:
        timeline.mark = mark


if __name__ == "__main__":
    mode, directory, base_url = sys.argv[1:]
    _run_entrypoint_smoke(mode, Path(directory), base_url)
