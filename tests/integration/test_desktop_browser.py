from __future__ import annotations

import os
import runpy
import subprocess
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest

from solin.core.foundation.runtime_paths import RuntimePaths
from solin.desktop.browser import create_browser_session
from tests._http import ThreadingLoopbackHTTPServer
from tests._paths import REPO_ROOT
from tests._quick import window_item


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
        log = tmp_path / "browser-smoke.log"
        try:
            # Native WebView subprocesses can retain inherited pipe handles.
            with log.open("wb") as output:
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
                    stdout=output,
                    stderr=subprocess.STDOUT,
                    timeout=50,
                )
        except subprocess.TimeoutExpired:
            pytest.fail(f"Browser smoke timed out:\n{log.read_text(encoding='utf-8', errors='replace')}")
        finally:
            server.shutdown()
            worker.join()

    diagnostics = log.read_text(encoding="utf-8", errors="replace")
    assert process.returncode == 0, diagnostics
    assert f"browser smoke passed: {mode}" in diagnostics


def _exercise_workspace(window, mode: str, base_url: str, paths: RuntimePaths) -> None:
    from PySide6.QtCore import QEventLoop, QMetaObject, QPointF, Qt, QTimer
    from PySide6.QtGui import QGuiApplication, QImage, QWindow
    from PySide6.QtQuick import QQuickItem, QQuickWindow
    from PySide6.QtTest import QTest

    def find(name: str):
        return window_item(window, name)

    def wait_for(predicate, label: str, timeout: float = 3.5) -> None:
        # Run Qt's event loop so the render thread can enter SideView's Python
        # scene-graph callback while the GUI thread waits for a frame.
        loop = QEventLoop()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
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

    def previews() -> list[QQuickWindow]:
        return [
            candidate for candidate in QGuiApplication.topLevelWindows()
            if isinstance(candidate, QQuickWindow)
            and candidate.objectName() == "desktopBrowserPreviewWindow"
        ]

    page = find("desktopBrowserPage")
    sidebar = find("desktopSidebar")
    assert not previews()
    assert window.property("selectedDestination") == "browser"
    assert "browser" in window.property("enabledDestinations")
    assert not window.property("profileEnabled")
    wait_for(lambda: sidebar.width() == window.property("drawerWidth"), "fallback kept sidebar closed")
    assert window.property("overlayCoverRequest") > 0

    if mode == "missing-registration":
        assert page.property("unavailable")
        assert window.findChild(QQuickItem, "desktopBrowserSurface") is None
        assert not find("desktopBrowserAddress").isEnabled()
        assert not find("desktopBrowserPreview").isEnabled()
        return

    surface = find("desktopBrowserSurface")
    assert surface.property("overlayState") == "placeholder"
    assert not surface.property("nativeHostVisible")
    assert QMetaObject.invokeMethod(window, "closeSidebar")

    def host_ready() -> bool:
        state = surface.property("initializationState")
        assert state != "error", surface.property("errorString")
        return state == "ready" and surface.property("nativeHostVisible")

    # Creating the first browser profile on a fresh runner includes runtime startup.
    wait_for(host_ready, "WebView2 did not become visible after releasing the placeholder", timeout=20)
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
    assert not find("desktopBack").isEnabled()
    wait_for(find("desktopBrowserBack").isEnabled, "history did not expose Back in the browser header")
    assert QMetaObject.invokeMethod(window, "openSidebar")
    wait_for(lambda: sidebar.width() == window.property("drawerWidth"), "sidebar did not open")
    assert not surface.property("nativeHostVisible")
    click("desktopBack")
    wait_for(lambda: not window.property("sidebarActive"), "Back did not dismiss the sidebar")
    assert surface.property("title") == "Second page"
    click("desktopBrowserBack")
    wait_for(lambda: surface.property("title") == "First page", "Browser Back did not navigate")
    wait_for(find("desktopBrowserForward").isEnabled, "history did not expose Forward")
    click("desktopBrowserForward")
    wait_for(lambda: surface.property("title") == "Second page", "Forward did not navigate")

    for route, page_name in (
        ("timer", "desktopTimerPage"),
        ("scenes", "desktopScenesPage"),
        ("talk-theme", "desktopThemePage"),
        ("library", "desktopLibraryPage"),
        ("settings", "desktopSettingsPage"),
        ("meetings", "desktopMeetingsPage"),
        ("playlists", "desktopPlaylistsPage"),
    ):
        click(f"desktopDestination_{route}")
        wait_for(lambda expected=route: window.property("selectedDestination") == expected
                 and not surface.property("nativeHostVisible"),
                 f"switching to {route} did not hide the native browser")
        assert find(page_name).isVisible()
    click("desktopDestination_browser")
    wait_for(lambda: surface.property("nativeHostVisible"), "switching pages did not restore the native browser")
    assert find("desktopBrowserSurface") is surface
    assert surface.property("title") == "Second page"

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

    click("desktopBrowserPreview")
    wait_for(lambda: any(preview.isVisible() for preview in previews()), "browser preview did not open")
    preview, = previews()
    assert preview.transientParent() is window
    preview_surface = preview.findChild(QQuickItem, "desktopBrowserPreviewSurface")
    assert preview_surface is not None
    assert preview_surface.property("source") is surface

    def sample_preview() -> str:
        grab = preview_surface.grabToImage()
        wait_for(lambda: not grab.image().isNull(), "browser preview did not render")
        image = grab.image()
        pixel = image.pixelColor(image.width() * 3 // 4, image.height() // 2)
        if pixel.green() > 140 and pixel.red() < 60 and pixel.blue() < 120:
            return "green"
        if pixel.blue() > 170 and pixel.red() < 90 and pixel.green() < 130:
            return "blue"
        return pixel.name()

    def expect_preview_color(color: str) -> None:
        current = ""
        for _ in range(16):
            current = sample_preview()
            if current == color:
                return
        assert current == color, (current, color)

    expect_preview_color("green")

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
    hidden_capture = surface.property("capabilities")["hiddenCapture"]
    evaluate("document.body.style.backgroundColor = '#2449df'")
    if hidden_capture:
        expect_preview_color("blue")
    else:
        wait_for(lambda: surface.property("projectionMode") == "inactive", "covered capture stayed active")
        expect_preview_color("green")

    click("desktopMenu")
    wait_for(lambda: not window.property("sidebarActive") and surface.property("nativeHostVisible"),
             "the browser did not return after closing the sidebar")
    assert surface.property("hostWindow") is host
    assert evaluate("document.querySelector('#state').value") == "preserved"
    assert evaluate("window.scrollY") == 240
    expect_preview_color("blue")

    preview.showMinimized()
    wait_for(lambda: preview.visibility() == QWindow.Visibility.Minimized
             and surface.property("projectionMode") == "inactive", "minimizing kept browser capture active")
    evaluate("document.body.style.backgroundColor = '#16a750'")
    click("desktopBrowserPreview")
    wait_for(lambda: preview.visibility() == QWindow.Visibility.Windowed, "preview did not restore")
    expect_preview_color("green")

    assert preview.close()
    wait_for(lambda: not preview.isVisible() and surface.property("projectionMode") == "inactive",
             "closing kept browser capture active")
    evaluate("document.body.style.backgroundColor = '#2449df'")
    click("desktopBrowserPreview")
    wait_for(preview.isVisible, "closed preview did not reopen")
    assert previews() == [preview]
    expect_preview_color("blue")
    assert surface.property("hostWindow") is host

    window.showMinimized()
    wait_for(
        lambda: window.visibility() == QWindow.Visibility.Minimized
        and not surface.property("nativeHostVisible")
        and surface.property("projectionMode") == "inactive",
        "minimizing the source workspace kept browser capture active",
    )
    window.showNormal()
    wait_for(lambda: surface.property("nativeHostVisible"), "the source workspace did not restore")
    evaluate("document.body.style.backgroundColor = '#16a750'")
    click("desktopBrowserPreview")
    wait_for(preview.isVisible, "preview did not restore with its workspace")
    expect_preview_color("green")

    assert window.close()
    assert not preview.isVisible()


def _run_entrypoint_smoke(mode: str, directory: Path, base_url: str) -> None:
    from PySide6.QtCore import QCoreApplication, QMetaObject, QSettings, QTimer
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickWindow

    from solin.desktop import application
    from solin.core.jw.song_media import JWSongsFetchResult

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
        # Visiting adjacent destinations must not contact public catalog servers.
        with (
            patch("solin.core.jw.songs.fetch_song_media", return_value=JWSongsFetchResult([], "", 0, False)),
            patch("solin.core.jw.languages.get_json", return_value={"languages": []}),
        ):
            runpy.run_module("solin.desktop", run_name="__main__", alter_sys=True)
    finally:
        timeline.mark = mark


if __name__ == "__main__":
    mode, directory, base_url = sys.argv[1:]
    _run_entrypoint_smoke(mode, Path(directory), base_url)
