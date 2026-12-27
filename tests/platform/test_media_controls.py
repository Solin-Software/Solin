"""System playback actions are scoped to the current profile and main window."""

import ctypes as ct
import sys
from ctypes import wintypes as win
from unittest.mock import patch

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QImage, QWindow
from PySide6.QtTest import QSignalSpy

from solin.features.profiles.session import ProfileSession
from solin.platform import media_controls
from solin.platform.media_controls import MediaControls, MediaState
from tests.support.playback import Transport, simulate_playback, start_playback
from tests.support.qml import require_type
from tests.support.qt import owned
from tests.support.signals import wait_until
from tests.support.window_case import WindowTestCase


class MediaControlTests(WindowTestCase):
    def setUp(self):
        simulate_playback(self)
        with patch.object(media_controls, "install", side_effect=MediaControls):
            self.create_window()
        self.controls = require_type(self.window.findChild(MediaControls), MediaControls)
        self.session = require_type(self.profiles.property("session"), ProfileSession)
        self.player = self.session.player
        self.transport = require_type(self.player.findChild(Transport), Transport)
        self.press = self.controls.requested.emit

    def test_single_track_and_inactive_transport(self):
        self.assertFalse(self.controls.state.enabled)
        start_playback(self.player)
        self.transport.report("playing")
        self.assertEqual(self.controls.state, MediaState(frozenset({"toggle"}), playing=True))
        changes = QSignalSpy(self.controls.changed)
        self.transport.report("playing", position=500)
        self.press("previous")
        self.press("next")
        self.assertEqual(changes.count(), 0)
        self.assertEqual(len(self.transport.commands), 1)
        self.press("toggle")
        self.assertEqual(self.transport.commands[-1]["action"], "pause")
        self.transport.report("paused")
        self.assertFalse(self.controls.state.playing)
        self.press("toggle")
        self.assertEqual(self.transport.commands[-1]["action"], "play")
        self.transport.report("error")
        self.assertFalse(self.controls.state.enabled)
        self.press("toggle")
        self.assertEqual(self.transport.commands[-1]["action"], "play")

    def test_neighbors_do_not_wrap_and_respect_protection(self):
        start_playback(self.player, 3)
        self.transport.report("playing")
        self.assertEqual(self.controls.state.enabled, {"toggle"})
        self.session.settings.setPlaybackProtection(False)
        self.assertEqual(self.controls.state.enabled, {"toggle", "next"})
        self.press("previous")
        self.assertEqual(self.player.index, 0)
        self.press("next")
        self.assertEqual(self.controls.state.enabled, {"previous", "toggle", "next"})
        self.press("next")
        self.assertEqual(self.controls.state.enabled, {"previous", "toggle"})
        self.press("next")
        self.assertEqual(self.player.index, 2)
        self.press("previous")
        self.assertEqual(self.player.index, 1)
        self.player.service.stop()
        self.assertTrue(self.player.hasSession)
        self.assertFalse(self.controls.state.enabled)
        self.press("next")
        self.assertEqual(self.player.index, 1)

    def test_profile_retirement_and_reactivation(self):
        start_playback(self.player, 2)
        self.transport.report("paused")
        profile = self.session.profile_id
        self.profiles.leave()
        self.assertFalse(self.controls.state.enabled)
        self.press("next")
        self.assertEqual(self.player.index, 0)
        self.transport.finish()
        self.wait_for_profiles()
        self.assertIsNone(self.profiles.property("session"))
        self.assertFalse(self.controls.state.enabled)
        self.profiles.activate(profile)
        self.wait_for_profiles()
        session = require_type(self.profiles.property("session"), ProfileSession)
        start_playback(session.player, 2, 1)
        self.press("previous")
        self.assertEqual(session.player.index, 0)


class _PublicationObserver(QObject):
    attempted = Signal()

    def unavailable(self, *args, **kwargs):
        self.attempted.emit()
        raise OSError("Explorer unavailable")


class WindowsTaskbarTests(WindowTestCase):
    def setUp(self):
        if sys.platform != "win32" or self.app.platformName() != "windows":
            self.skipTest("Requires the Windows QPA plugin")
        self.send = ct.windll.user32["SendMessageW"]
        self.send.argtypes = (win.HWND, win.UINT, win.WPARAM, win.LPARAM)
        self.send.restype = win.LPARAM
        self.created = ct.windll.user32.RegisterWindowMessageW("TaskbarButtonCreated")

    def test_native_buttons_follow_the_main_surface_and_explorer(self):
        from solin.platform.windows import taskbar

        simulate_playback(self)
        self.create_window(native_frame=True)
        session = require_type(self.profiles.property("session"), ProfileSession)
        transport = require_type(session.player.findChild(Transport), Transport)
        other = owned(self, QWindow())
        send, created = self.send, self.created
        click = 0x1800 << 16
        opacity = {}

        def read_icons(_taskbar, _hwnd, _count, buttons):
            if sys.platform != "win32":
                return
            # Read back each native icon before the caller releases its handle.
            for button in buttons:
                image = QImage.fromHICON(button.icon)
                opacity[button.id] = max(
                    image.pixelColor(x, y).alpha()
                    for x in range(image.width())
                    for y in range(image.height())
                )

        with patch.object(taskbar, "_add") as add, patch.object(taskbar, "_update") as update:
            add.side_effect = update.side_effect = read_icons
            hwnd = self.window.winId()
            send(other.winId(), created, 0, 0)
            self.app.processEvents()
            add.assert_not_called()
            send(hwnd, created, 0, 0)
            self.app.processEvents()
            buttons = add.call_args.args[-1]
            self.assertEqual([button.flags for button in buttons], [1, 1, 1])
            idle = opacity.copy()
            for button in buttons:
                send(hwnd, 0x111, click | button.id, 0)
            self.assertFalse(transport.commands)
            start_playback(session.player, 2)
            transport.report("paused")
            self.app.processEvents()
            previous, toggle, forward = update.call_args.args[-1]
            self.assertEqual([previous.flags, toggle.flags, forward.flags], [1, 0, 0])
            self.assertTrue(all(button.icon and button.tip for button in (previous, toggle, forward)))
            for button in (toggle, forward):
                self.assertGreater(idle[button.id], 0)
                self.assertLess(idle[button.id], opacity[button.id])
            send(hwnd, 0x111, click | toggle.id, 0)
            self.assertEqual(transport.commands[-1]["action"], "play")
            send(other.winId(), 0x111, click | forward.id, 0)
            send(hwnd, 0x111, forward.id, 0)
            send(hwnd, 0x111, click | previous.id, 0)
            self.assertEqual(session.player.index, 0)
            send(hwnd, 0x111, click | forward.id, 0)
            self.assertEqual(session.player.index, 1)
            send(hwnd, created, 0, 0)
            self.app.processEvents()
            self.assertEqual(add.call_count, 2)
            self.assertEqual([button.flags for button in add.call_args.args[-1]], [0, 0, 1])
            self.window.destroy()
            self.window.create()
            send(self.window.winId(), created, 0, 0)
            self.app.processEvents()
            self.assertEqual(add.call_count, 3)

    def test_tooltips_follow_the_interface_language_while_idle(self):
        from solin.platform.windows import taskbar

        self.create_window()
        observer = _PublicationObserver(self.window)
        with patch.object(taskbar, "_add") as add, patch.object(taskbar, "_update") as update:
            update.side_effect = lambda *_: observer.attempted.emit()
            self.send(self.window.winId(), self.created, 0, 0)
            self.app.processEvents()
            original = add.call_args.args[-1][1].tip
            language = "en_US" if self.engine.uiLanguage().startswith("pt") else "pt_BR"
            self.engine.setUiLanguage(language)
            self.assertTrue(
                wait_until(
                    observer.attempted, lambda: update.called and update.call_args.args[-1][1].tip != original
                )
            )

    def test_transient_failures_recover_without_another_explorer_or_playback_event(self):
        from solin.platform.windows import taskbar

        window = owned(self, QWindow())
        toolbar = require_type(media_controls.install(window), MediaControls)
        observer = _PublicationObserver(window)
        published = []
        failed = set()

        def publish(hwnd, state, *, initial):
            if state not in failed:
                failed.add(state)
                raise OSError("Explorer temporarily unavailable")
            published.append((hwnd, state, initial))
            observer.attempted.emit()

        hwnd = window.winId()
        playing = MediaState(frozenset({"toggle"}), playing=True)
        with patch.object(taskbar, "_RETRY_DELAYS_MS", (100,)), patch.object(taskbar, "_publish", publish):
            self.send(hwnd, self.created, 0, 0)
            self.assertTrue(wait_until(observer.attempted, lambda: bool(published)))
            toolbar.publish(playing)
            self.assertTrue(wait_until(observer.attempted, lambda: len(published) == 2))
        self.assertEqual(published, [(hwnd, MediaState(), True), (hwnd, playing, False)])

    def test_destroying_the_surface_cancels_a_pending_retry(self):
        from solin.platform.windows import taskbar

        window = owned(self, QWindow())
        media_controls.install(window)
        observer = _PublicationObserver(window)

        with (
            patch.object(taskbar, "_RETRY_DELAYS_MS", (0,)),
            patch.object(taskbar, "_publish", side_effect=observer.unavailable) as publish,
        ):
            self.send(window.winId(), self.created, 0, 0)
            self.assertTrue(wait_until(observer.attempted, lambda: publish.called))
            window.destroy()
            self.app.processEvents()
            publish.assert_called_once()

    def test_persistent_failure_stops_retrying_and_rejects_clicks_until_explorer_returns(self):
        from solin.platform.windows import taskbar

        window = owned(self, QWindow())
        toolbar = require_type(media_controls.install(window), MediaControls)
        toolbar.publish(MediaState(frozenset({"toggle"})))
        requested = QSignalSpy(toolbar.requested)
        send, created = self.send, self.created
        hwnd = window.winId()
        observer = _PublicationObserver(window)

        with (
            patch.object(taskbar, "_RETRY_DELAYS_MS", (0, 0)),
            patch.object(taskbar, "_add", side_effect=observer.unavailable) as failed,
            self.assertLogs(taskbar.__name__),
        ):
            send(hwnd, created, 0, 0)
            self.assertTrue(wait_until(observer.attempted, lambda: failed.call_count >= 3))
            self.app.processEvents()
            self.assertEqual(failed.call_count, 3)
        send(hwnd, 0x111, 0x18000000 | failed.call_args.args[-1][1].id, 0)
        self.assertEqual(requested.count(), 0)
        with patch.object(taskbar, "_add") as add:
            send(hwnd, created, 0, 0)
            self.app.processEvents()
            send(hwnd, 0x111, 0x18000000 | add.call_args.args[-1][1].id, 0)
            self.assertEqual(requested.count(), 1)
