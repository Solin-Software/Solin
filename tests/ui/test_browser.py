"""Native checks use local documents and a disposable browser session."""

import os
import sys
import unittest
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import patch

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QMetaObject, QObject, QPointF, Qt, SignalInstance
from PySide6.QtGui import QFocusEvent, QGuiApplication, QImage
from PySide6.QtQuick import QQuickItem, QQuickWindow
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog
from sideview.quick import SideViewFrameOutput

from solin.features.playback.presenter import Playback
from solin.features.profiles.repository import ProfileRepository
from tests.support.playback import Transport, simulate_playback
from tests.support.qml import qml, require_type
from tests.support.signals import wait_until
from tests.support.window_case import ShellCase


def until(signal: SignalInstance, condition: Callable[[], bool]) -> None:
    if not wait_until(signal, condition, timeout_ms=10000):
        raise AssertionError(f"Timeout waiting for {signal}")


@unittest.skipUnless(os.getenv("SOLIN_TEST_BROWSER") == "1", "Requires native SideView Quick controls")
class BrowserTests(ShellCase):
    @pytest.fixture(autouse=True)
    def _store(self, tmp_path: Path):
        # WebView2 releases the profile lock asynchronously after its last view closes.
        # Let pytest own the directory beyond the lifetime of the Qt application.
        self.store_path = tmp_path / "solin.sqlite3"
        store = ProfileRepository(self.store_path)
        try:
            store.create("Browser")
        finally:
            store.close()

    def setUp(self):
        self.create_window(database=self.store_path)
        html = self.database.with_suffix(".html")
        html.write_text(
            """<!doctype html><title>Live</title><body>
            <script>setInterval(() => document.body.style.backgroundColor =
                'hsl(' + (Date.now() / 10 % 360) + ',70%,50%)', 80)</script>""",
            encoding="utf-8",
        )
        self.enterContext(patch("solin.features.browser.presenter.wol_url", return_value=html.as_uri()))
        self.enterContext(patch("solin.features.browser.presenter.jw_url", return_value="about:blank"))
        self.open_section("browser")
        self.page = qml(
            next(i for i in self.visual_items(self.window.contentItem()) if hasattr(i, "selectTab"))
        )
        self.window.show()
        self.original = qml(require_type(self.page.property("web"), QQuickItem))
        until(self.original.titleChanged, lambda: self.original.property("title") == "Live")

    def test_spotlight_is_temporary_and_does_not_capture_control_shortcuts(self):
        button = qml(self.icon("spotlight"))
        control = Qt.Key.Key_Meta if sys.platform == "darwin" else Qt.Key.Key_Control
        until(self.original.loadingChanged, lambda: not self.original.property("loading"))
        self.key(control)
        self.assertFalse(self.original.property("spotlight"))
        self.key(control)
        self.assertTrue(self.original.property("spotlight"))
        self.key(Qt.Key.Key_L, Qt.KeyboardModifier.ControlModifier)
        self.assertTrue(self.original.property("spotlight"))
        self.key(control)
        self.assertFalse(button.property("checked"))
        button.click()
        self.key(control)
        self.key(control)
        self.assertTrue(self.original.property("spotlight"))
        button.click()
        self.assertFalse(self.original.property("spotlight"))
        self.assertTrue(button.property("checked"))

    def test_document_taps_target_only_the_active_tab(self):
        until(self.original.loadingChanged, lambda: not self.original.property("loading"))
        tap = 'window.nativeWebView.postMessage("solin.pointer.control");'
        cancel = 'window.nativeWebView.postMessage("solin.pointer.cancel");'
        self.original.runJavaScript(tap + cancel + tap + 'document.title = "Interrupted"')
        until(self.original.titleChanged, lambda: self.original.property("title") == "Interrupted")
        self.assertFalse(self.original.property("spotlight"))
        self.original.runJavaScript(cancel + tap * 2)
        until(self.original.spotlightChanged, lambda: self.original.property("spotlight"))
        self.page.selectTab(1)
        second = qml(require_type(self.page.property("web"), QQuickItem))
        until(second.ready, lambda: second.property("available"))
        self.original.runJavaScript(tap * 2 + 'document.title = "Done"')
        until(self.original.titleChanged, lambda: self.original.property("title") == "Done")
        self.assertTrue(self.original.property("spotlight"))
        self.assertFalse(second.property("spotlight"))

    def test_click_cancels_crop_and_drag_keeps_the_selection_open(self):
        button = qml(self.icon("crop"))
        button.click()
        until(self.page.frozenChanged, lambda: self.page.property("frozen"))
        start = self.original.mapToScene(QPointF(40, 40)).toPoint()
        end = self.original.mapToScene(QPointF(180, 120)).toPoint()
        thin = self.original.mapToScene(QPointF(75, 41)).toPoint()
        selection = next(i for i in self.visual_items(self.page) if hasattr(i, "chosen"))
        for position, valid in ((thin, False), (end, True)):
            QTest.mousePress(self.window, Qt.MouseButton.LeftButton, pos=start)
            QTest.mouseMove(self.window, position)
            QTest.mouseRelease(self.window, Qt.MouseButton.LeftButton, pos=position)
            self.assertTrue(self.page.property("frozen"))
            self.assertEqual(selection.property("valid"), valid)
        self.click(start)
        self.assertFalse(self.page.property("cropping"))
        until(self.original.nativeHostVisibleChanged, lambda: self.original.property("nativeHostVisible"))
        self.assertTrue(button.isEnabled())
        button.click()
        until(self.page.frozenChanged, lambda: self.page.property("frozen"))
        self.assertFalse(button.isEnabled())
        self.assertIs(self.icon("crop"), button)
        self.key(Qt.Key.Key_Escape)
        self.assertFalse(self.page.property("cropping"))

    def test_address_selection_is_released_when_focus_moves_to_native_content(self):
        address = require_type(self.page.findChild(QQuickItem, "browserAddress"), QQuickItem)
        address.forceActiveFocus(Qt.FocusReason.ShortcutFocusReason)
        self.assertTrue(address.property("selectedText"))
        self.original.forceActiveFocus(Qt.FocusReason.ActiveWindowFocusReason)
        self.assertFalse(address.hasActiveFocus())
        self.assertFalse(address.property("selectedText"))

    def test_address_first_click_selects_all_and_second_positions_caret(self):
        address = require_type(self.page.findChild(QQuickItem, "browserAddress"), QQuickItem)
        point = address.mapToScene(QPointF(60, address.height() / 2)).toPoint()
        # Native content can take and return window focus without a Quick focus transfer.
        address.forceActiveFocus(Qt.FocusReason.ShortcutFocusReason)
        for event in (QEvent.Type.FocusOut, QEvent.Type.FocusIn):
            QCoreApplication.sendEvent(
                self.window, QFocusEvent(event, Qt.FocusReason.ActiveWindowFocusReason)
            )
        QTest.mouseClick(self.window, Qt.MouseButton.LeftButton, pos=point)
        self.assertTrue(address.hasActiveFocus())
        self.assertEqual(address.property("selectedText"), address.property("text"))
        QTest.mouseClick(self.window, Qt.MouseButton.LeftButton, pos=point)
        self.assertFalse(address.property("selectedText"))

    def test_clear_reloads_only_the_initiating_tab_and_preserves_other_sites(self):
        class Site(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path != "/":
                    self.send_error(404)
                    return
                title = "Returning" if "visit=yes" in self.headers.get("Cookie", "") else "First"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Set-Cookie", "visit=yes; Path=/; HttpOnly")
                self.end_headers()
                self.wfile.write(f"<title>{title}</title>".encode())

        server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
        self.addCleanup(server.server_close)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

        def expect(view, title):
            until(view.titleChanged, lambda: view.property("title") == title)
            until(view.loadingChanged, lambda: not view.property("loading"))

        self.page.navigate(f"http://127.0.0.1:{server.server_port}/")
        expect(self.original, "First")
        self.original.refresh(False)
        expect(self.original, "Returning")
        self.page.openTab(f"http://localhost:{server.server_port}/")
        other = qml(require_type(self.page.property("web"), QQuickItem))
        expect(other, "First")
        self.page.selectTab(0)
        # The native child can own focus. Exercise its public reload event without
        # depending on desktop activation or injecting keys into another window.
        self.original.reloadRequested.emit(True)
        self.assertGreater(self.original.property("pendingClear"), 0)
        self.page.selectTab(2)
        expect(self.original, "First")
        self.assertIs(self.page.property("web"), other)
        self.assertEqual(other.property("title"), "First")
        other.refresh(False)
        expect(other, "Returning")

    _video_fixture = """
        const policy = document.createElement("meta");
        policy.httpEquiv = "Content-Security-Policy";
        policy.content = "img-src 'none'; media-src 'none'";
        document.head.append(policy);
        const clip = document.createElement("video");
        clip.preload = "none";
        clip.src = "https://example.org/clip.mp4";
        clip.style = "position:fixed;inset:0;width:100%;height:100%";
        document.body.append(clip);
    """

    def media_bar(self) -> QQuickWindow:
        return require_type(
            next(w for w in QGuiApplication.allWindows() if w.objectName() == "browserMediaBar"), QQuickWindow
        )

    @pytest.fixture
    def simulated_transport(self):
        simulate_playback(self)

    @pytest.mark.usefixtures("simulated_transport")
    def test_player_resize_keeps_fixed_media_anchor_and_protection_tracks_playback(self):
        until(self.original.loadingChanged, lambda: not self.original.property("loading"))
        panel = self.media_bar()
        player = require_type(self.engine.findChild(Playback), Playback)
        transport = require_type(player.findChild(Transport), Transport)
        self.original.runJavaScript(
            self._video_fixture
            + """
            clip.style.top = "120px";
            clip.style.height = "150px";
            clip.dispatchEvent(new MouseEvent("mouseover", {clientX: 50, clientY: 160, bubbles:true}));
            window.addEventListener("resize", () => requestAnimationFrame(() => {
                document.title = "Resized " + clip.getBoundingClientRect().top;
            }), {once: true});
            """
        )
        until(panel.visibleChanged, panel.isVisible)
        self.assertTrue(QTest.qWaitForWindowExposed(panel))
        button = next(i for i in self.visual_items(panel.contentItem()) if i.objectName() == "project_video")
        initial_height = self.original.height()
        positions = [panel.y()]
        panel.yChanged.connect(positions.append)
        center = button.mapToScene(button.boundingRect().center()).toPoint()
        QTest.mouseClick(panel, Qt.MouseButton.LeftButton, pos=center)
        until(self.original.heightChanged, lambda: self.original.height() < initial_height)
        until(self.original.titleChanged, lambda: self.original.property("title") == "Resized 120")
        self.assertTrue(panel.isVisible())
        self.assertEqual(len(set(positions)), 1, positions)
        transport.report("playing", video=True)
        self.assertTrue(player.locked)
        self.assertTrue(button.property("unavailableReason"))
        controls = require_type(self.page.findChild(QQuickItem, "browserMediaControls"), QQuickItem)
        self.assertTrue(controls.activeFocusOnTab())
        controls.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        until(button.activeFocusChanged, button.hasActiveFocus)
        with patch.object(player, "request") as request:
            QTest.keyClick(panel, Qt.Key.Key_Space)
            QTest.keyClick(panel, Qt.Key.Key_F10, Qt.KeyboardModifier.ShiftModifier)
            request.assert_not_called()
        menu = qml(require_type(self.page.findChild(QObject, "browserMediaMenu"), QObject))
        until(menu.opened, lambda: menu.property("opened"))
        items = {i.objectName(): i for i in self.visual_items(self.window.contentItem()) if i.isVisible()}
        self.assertFalse(items["project_video"].isEnabled())
        self.assertTrue(items["save_video"].isEnabled())
        self.assertTrue(items["add_video"].isEnabled())
        transport.report("paused", video=True)
        self.assertTrue(items["project_video"].isEnabled())
        self.key(Qt.Key.Key_Escape)

    def test_native_media_button_projects_only_on_operator_click(self):
        until(self.original.loadingChanged, lambda: not self.original.property("loading"))
        panel = self.media_bar()
        player = self.workspace.property("player")
        with patch.object(player, "request") as request:
            self.original.runJavaScript(
                self._video_fixture
                + """
                clip.dispatchEvent(new MouseEvent("mouseover", {clientX: 20, clientY:20, bubbles:true}));
            """
            )
            until(panel.visibleChanged, panel.isVisible)
            self.assertTrue(QTest.qWaitForWindowExposed(panel))
            self.assertFalse(request.called)
            button = next(
                i for i in self.visual_items(panel.contentItem()) if i.objectName() == "project_video"
            )
            center = button.mapToScene(button.boundingRect().center()).toPoint()
            self.assertTrue(panel.contentItem().boundingRect().contains(center))
            QTest.mouseClick(
                panel,
                Qt.MouseButton.LeftButton,
                pos=center,
            )
            until(self.original.javaScriptFinished, lambda: request.called)
            request.assert_called_once()
            self.assertFalse(self.window.property("popupBlocking"))
            QTest.mouseClick(panel, Qt.MouseButton.RightButton, pos=center)
            menu = qml(require_type(self.page.findChild(QObject, "browserMediaMenu"), QObject))
            until(menu.opened, lambda: menu.property("opened"))
            self.key(Qt.Key.Key_Escape)
            until(self.original.nativeHostVisibleChanged, lambda: self.original.property("nativeHostVisible"))
            request.assert_called_once()

    def test_touch_hold_opens_media_menu_without_consuming_the_next_tap(self):
        until(self.original.loadingChanged, lambda: not self.original.property("loading"))
        panel = self.media_bar()
        menu = qml(require_type(self.page.findChild(QObject, "browserMediaMenu"), QObject))
        hover = 'clip.dispatchEvent(new MouseEvent("mouseover", {clientX: 20, clientY: 20, bubbles: true}));'
        self.original.runJavaScript(self._video_fixture + hover)
        until(panel.visibleChanged, panel.isVisible)
        self.assertTrue(QTest.qWaitForWindowExposed(panel))
        button = next(i for i in self.visual_items(panel.contentItem()) if i.objectName() == "project_video")
        center = button.mapToScene(button.boundingRect().center()).toPoint()
        device = QTest.createTouchDevice()
        touch = QTest.touchEvent(panel, device, False)
        with patch.object(self.workspace.property("player"), "request") as request:
            touch.press(0, center, panel).commit()
            try:
                until(menu.opened, lambda: menu.property("opened"))
            finally:
                touch.release(0, center, panel).commit()
            self.key(Qt.Key.Key_Escape)
            until(self.original.nativeHostVisibleChanged, lambda: self.original.property("nativeHostVisible"))
            self.original.runJavaScript(
                "document.documentElement.dispatchEvent(new MouseEvent('mouseleave'));" + hover
            )
            until(panel.visibleChanged, panel.isVisible)
            self.assertTrue(QTest.qWaitForWindowExposed(panel))
            request.assert_not_called()
            touch.press(0, center, panel).commit()
            touch.release(0, center, panel).commit()
            until(self.original.javaScriptFinished, lambda: request.called)
            request.assert_called_once()

    def test_context_menu_keeps_poster_and_video_commands_separate(self):
        until(self.original.loadingChanged, lambda: not self.original.property("loading"))
        menu = qml(require_type(self.page.findChild(QObject, "browserMediaMenu"), QObject))
        player = self.workspace.property("player")
        with patch.object(player, "request") as request:
            self.original.runJavaScript(
                self._video_fixture
                + """
                const cover = document.createElement("div");
                cover.style = "position:fixed;inset:0;background-image:url('https://example.org/cover.jpg')";
                document.body.append(cover);
                cover.dispatchEvent(new MouseEvent("contextmenu", {clientX: 20, clientY:20, bubbles:true, cancelable:true}));
            """
            )
            until(menu.opened, lambda: menu.property("opened"))
            self.assertEqual(menu.property("count"), 7)
            self.assertFalse(request.called)
            items = list(self.visual_items(self.window.contentItem()))
            self.assertTrue(any(i.objectName() == "save_image" and i.isVisible() for i in items))
            project = next(i for i in items if i.objectName() == "project_video" and i.isVisible())
            project.forceActiveFocus(Qt.FocusReason.TabFocusReason)
            self.key(Qt.Key.Key_Return)
            until(self.original.javaScriptFinished, lambda: request.called)
            request.assert_called_once()
            self.assertEqual(request.call_args.args[0][0].path, "https://example.org/clip.mp4")
            until(self.original.nativeHostVisibleChanged, lambda: self.original.property("nativeHostVisible"))

    def test_context_save_opens_picker_and_cancel_returns_to_page(self):
        until(self.original.loadingChanged, lambda: not self.original.property("loading"))
        service = self.page.property("browser").property("media")
        picker = qml(require_type(self.page.findChild(QObject, "browserMediaPicker"), QObject))
        self.assertTrue(picker.setProperty("options", QFileDialog.Option.DontUseNativeDialog.value))
        menu = qml(require_type(self.page.findChild(QObject, "browserMediaMenu"), QObject))
        self.original.runJavaScript(
            self._video_fixture
            + """
            clip.dispatchEvent(new MouseEvent("contextmenu", {clientX: 20, clientY:20, bubbles:true}));
        """
        )
        until(menu.opened, lambda: menu.property("opened"))
        save = next(i for i in self.visual_items(self.window.contentItem()) if i.objectName() == "save_video")
        save.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Return)
        until(picker.visibleChanged, lambda: picker.property("visible"))
        self.assertTrue(service.property("active"))
        self.assertFalse(service.property("busy"))
        self.assertTrue(QMetaObject.invokeMethod(picker, "reject"))
        until(self.original.nativeHostVisibleChanged, lambda: self.original.property("nativeHostVisible"))
        self.assertFalse(service.property("active"))
        self.assertFalse(self.window.property("popupBlocking"))

    def test_page_messages_can_only_offer_native_commands(self):
        service = self.page.property("browser").property("media")
        self.original.runJavaScript(
            'window.nativeWebView.postMessage({type:"solin.media.menu",x:0.1,y:0.2,'
            'items:[{kind:"video",title:"Clip",url:"https://example.org/clip.mp4"}]})'
        )
        until(qml(self.window).popupBlockingChanged, lambda: self.window.property("popupBlocking"))
        menu = qml(require_type(self.page.findChild(QObject, "browserMediaMenu"), QObject))
        until(menu.opened, lambda: menu.property("opened"))
        self.assertEqual(menu.property("count"), 3)
        self.assertFalse(service.property("active"))
        self.assertFalse(self.original.property("nativeHostVisible"))
        self.assertFalse(self.workspace.property("player").property("hasSession"))
        self.key(Qt.Key.Key_Escape)
        until(self.original.nativeHostVisibleChanged, lambda: self.original.property("nativeHostVisible"))
        self.assertFalse(self.window.property("popupBlocking"))

    def test_compact_navigation_group_uses_the_browser_overlay_and_releases_it(self):
        group = self.icon("apps")
        group.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Return)
        until(self.original.overlayStateChanged, lambda: self.original.property("overlayState") == "snapshot")
        self.assertFalse(self.original.property("nativeHostVisible"))
        self.assertTrue(self.window.property("popupBlocking"))
        self.key(Qt.Key.Key_Escape)
        until(self.original.nativeHostVisibleChanged, lambda: self.original.property("nativeHostVisible"))
        self.assertFalse(self.window.property("popupBlocking"))

    def test_tab_identity_survives_reorder_close_and_last_tab_replacement(self):
        self.page.property("preferences").setBrowserZoom(1.35)
        self.page.selectTab(1)
        second = qml(require_type(self.page.property("web"), QQuickItem))
        until(second.ready, lambda: second.property("available"))
        self.assertAlmostEqual(second.property("zoomFactor"), 1.35, places=3)
        self.page.moveTab(1, 0)
        self.assertIs(self.page.property("web"), second)
        self.page.closeTab(0)
        self.assertIs(self.page.property("web"), self.original)
        self.page.closeTab(0)
        self.assertEqual(self.page.property("tabCount"), 1)
        self.assertIsNot(self.page.property("web"), self.original)

    @unittest.skipUnless(os.getenv("SOLIN_TEST_GPU") == "1", "Requires the native media runtime")
    def test_spotlight_dims_the_captured_page_except_at_the_pointer(self):
        output = require_type(self.engine.findChild(SideViewFrameOutput), SideViewFrameOutput)
        until(self.original.loadingChanged, lambda: not self.original.property("loading"))
        frame = QImage()

        def receive(image: QImage) -> None:
            nonlocal frame
            frame = image

        def lit_center() -> bool:
            return not frame.isNull() and frame.pixelColor(frame.rect().center()).lightness() > 230

        output.frameChanged.connect(receive)
        self.original.runJavaScript("""
            const sheet = document.createElement('div');
            sheet.style.cssText = 'position:fixed; inset:0; background:white';
            document.body.append(sheet);
            sheet.dispatchEvent(new MouseEvent('mousemove', {
                clientX:innerWidth/2, clientY:innerHeight/2, bubbles:true
            }));
        """)
        self.page.cast()
        until(output.frameChanged, lit_center)
        self.original.runJavaScript('window.nativeWebView.postMessage("solin.pointer.control");' * 2)
        until(output.frameChanged, lambda: lit_center() and frame.pixelColor(20, 20).lightness() < 140)
        self.original.runJavaScript('window.nativeWebView.postMessage("solin.pointer.control")')
        until(output.frameChanged, lambda: lit_center() and frame.pixelColor(20, 20).lightness() > 230)
        self.page.property("browser").stop()

    @unittest.skipUnless(os.getenv("SOLIN_TEST_GPU") == "1", "Requires the native media runtime")
    def test_live_source_keeps_updating_behind_overlays_tabs_and_preview(self):
        player = require_type(self.engine.findChild(Playback), Playback)
        output = require_type(self.engine.findChild(SideViewFrameOutput), SideViewFrameOutput)
        colors: set[str] = set()

        def receive(image: QImage) -> None:
            if not image.isNull():
                colors.add(image.pixelColor(image.width() // 2, image.height() // 2).name())

        def changing():
            colors.clear()
            until(output.frameChanged, lambda: len(colors) >= 3)

        output.frameChanged.connect(receive)
        self.page.cast()
        until(player.stateChanged, lambda: bool(player.property("hasVideo")))
        changing()
        menu = qml(self.icon("menu"))
        menu.click()
        until(self.original.overlayStateChanged, lambda: self.original.property("overlayState") == "snapshot")
        changing()
        menu.click()
        until(self.original.nativeHostVisibleChanged, lambda: self.original.property("nativeHostVisible"))
        qml(self.icon("monitors")).click()
        until(self.original.overlayStateChanged, lambda: self.original.property("overlayState") == "snapshot")
        changing()
        self.key(Qt.Key.Key_Escape)
        until(self.original.nativeHostVisibleChanged, lambda: self.original.property("nativeHostVisible"))
        self.page.selectTab(1)
        changing()
        self.open_section("meetings")
        changing()
        qml(self.workspace).togglePreviewPage()
        changing()
        qml(self.workspace).togglePreviewPage()
        self.open_section("browser")
        self.page.selectTab(0)
        until(self.original.nativeHostVisibleChanged, lambda: self.original.property("nativeHostVisible"))
        self.page.startCrop()
        until(self.page.frozenChanged, lambda: self.page.property("frozen"))
        self.page.cancelCrop(False)
        changing()
        self.page.closeTab(0)
        self.assertFalse(player.property("hasSession"))
        self.assertFalse(output.property("active"))

    @unittest.skipUnless(os.getenv("SOLIN_TEST_GPU") == "1", "Requires the native media runtime")
    def test_confirmed_selection_replaces_the_live_source_with_the_displayed_crop(self):
        player = require_type(self.engine.findChild(Playback), Playback)
        self.page.cast()
        until(player.stateChanged, lambda: bool(player.property("hasVideo")))
        self.page.startCrop()
        until(self.page.frozenChanged, lambda: self.page.property("frozen"))
        selection = qml(next(i for i in self.visual_items(self.page) if hasattr(i, "chosen")))
        size = selection.property("sourceSize")
        selection.setProperty("first", QPointF(0.75, 0.75))
        selection.setProperty("last", QPointF(0.25, 0.25))
        epoch = player.property("epoch")
        selection.accept()
        until(player.trackChanged, lambda: player.property("epoch") != epoch)
        until(player.stateChanged, lambda: bool(player.property("hasVideo")))
        self.assertFalse(self.original.property("pinned"))
        for axis in ("width", "height"):
            self.assertAlmostEqual(
                getattr(player.property("videoSize"), axis)(), getattr(size, axis)() / 2, delta=2
            )
        player.closeSession()
