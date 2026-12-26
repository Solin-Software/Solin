"""Fake the native interfaces, including failure and cleanup paths."""

import ctypes
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from solin.platform import screen_share as share
from solin.platform.screen_share import macos, windows
from solin.platform.screen_share._contract import Chord, Window, parse_hotkey

DIALOG = Window(10, 42, -800, 0, 800, 600)


@pytest.mark.parametrize("platform", ["win32", "linux", "darwin"])
def test_validates_portable_text_without_desktop(monkeypatch: pytest.MonkeyPatch, platform: str) -> None:
    monkeypatch.setattr(share, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(share, "_desktop", Mock(side_effect=AssertionError))
    monkeypatch.setattr(share.shutil, "which", Mock(side_effect=AssertionError))
    for text in ("Alt+S", "Ctrl+Shift+S", "Ctrl+,", "Ctrl++", "Meta+PgDown"):
        assert share.valid_hotkey(text)
    for text in ("", "  ", "Ctrl+", "Ctrl+Shift", "Foo+S", "Ctrl+F99", "Ctrl+S+K", "Alt+\x00"):
        assert not share.valid_hotkey(text)
    assert parse_hotkey("Ctrl+,, Alt+S") == Chord(("ctrl",), ",")
    assert parse_hotkey("Ctrl+S, Alt+S") == Chord(("ctrl",), "S")
    assert share.valid_hotkey("Ctrl+Shift+F5") is (platform != "darwin")


def test_unknown_system_never_falls_through_to_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(share, "sys", SimpleNamespace(platform="other"))
    assert not share.supported()
    assert not share.valid_hotkey("Alt+S")
    assert share.cursor_position() is None
    assert share.macos_accessibility_trusted() is None
    assert not share.stop_share("Alt+S")


@pytest.fixture
def win(monkeypatch: pytest.MonkeyPatch) -> Mock:
    native = Mock()
    monkeypatch.setattr(windows, "WindowsDesktop", lambda: native)
    monkeypatch.setattr(windows, "time", Mock())
    return native.user


def test_windows_checks_root_and_restores_dpi_context(win: Mock) -> None:
    win.SetThreadDpiAwarenessContext.return_value = 123
    win.WindowFromPoint.return_value = 50
    win.GetAncestor.side_effect = [10, 11]
    desktop = windows.Windows()
    with desktop.session():
        assert desktop.owns(DIALOG, (-300, 250))
        assert not desktop.owns(DIALOG, (-300, 250))
    win.SetThreadDpiAwarenessContext.assert_called_with(123)


def test_partial_windows_shortcut_releases_only_held_keys(win: Mock) -> None:
    win.SendInput.side_effect = [2, 2]
    assert not windows.Windows().send(Chord(("ctrl", "shift"), "S"))
    first, cleanup = win.SendInput.call_args_list
    assert [event.data.key.vk for event in first.args[1]] == [17, 16, 83, 83, 16, 17]
    assert [(event.data.key.vk, event.data.key.flags) for event in cleanup.args[1]] == [(16, 2), (17, 2)]


def test_windows_failed_click_releases_button_and_restores_cursor(win: Mock) -> None:
    win.GetSystemMetrics.side_effect = [-1920, 0, 3840, 1080]
    win.GetPhysicalCursorPos.return_value = True
    win.SendInput.side_effect = [2, 1]
    assert not windows.Windows().double_click((-960, 540))
    first, cleanup = win.SendInput.call_args_list
    move = first.args[1][0].data.mouse
    assert move.dx * 3840 // 65536 == 960 and move.dy * 1080 // 65536 == 540
    assert cleanup.args[1][0].data.mouse.flags == 4
    win.SetPhysicalCursorPos.assert_called_once_with(0, 0)


@pytest.fixture
def quartz(monkeypatch: pytest.MonkeyPatch) -> Mock:
    fake = Mock(
        kCGWindowListOptionOnScreenOnly=1,
        kCGWindowListExcludeDesktopElements=16,
        kCGNullWindowID=0,
        kCGEventMouseMoved=5,
        kCGEventLeftMouseDown=1,
        kCGEventLeftMouseUp=2,
    )
    fake.CGEventGetLocation.return_value = (40.0, 60.0)
    monkeypatch.setattr(macos, "import_module", lambda _: fake)
    monkeypatch.setattr(macos, "time", Mock())
    monkeypatch.setattr(macos, "trusted", lambda: True)
    return fake


def test_mac_portable_modifiers_and_script_failure(monkeypatch: pytest.MonkeyPatch, quartz: Mock) -> None:
    run = Mock(return_value=subprocess.CompletedProcess([], 1))
    monkeypatch.setattr(macos.subprocess, "run", run)
    assert not macos.MacOS().send(Chord(("ctrl", "shift"), "S"))
    assert "command down, shift down" in run.call_args.args[0][-1]
    assert "control down" in (macos.command(Chord(("meta",), "S")) or "")


def test_no_mac_input_without_accessibility(monkeypatch: pytest.MonkeyPatch, quartz: Mock) -> None:
    monkeypatch.setattr(share, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(macos, "trusted", lambda: False)
    run = Mock()
    monkeypatch.setattr(macos.subprocess, "run", run)
    assert share.macos_accessibility_trusted() is False
    assert not share.stop_share("Ctrl+Shift+S")
    run.assert_not_called()
    quartz.CGEventPost.assert_not_called()


def test_mac_zoom_owner_and_accessibility_pid(monkeypatch: pytest.MonkeyPatch, quartz: Mock) -> None:
    record = dict(
        kCGWindowOwnerName="zoom.us",
        kCGWindowNumber=10,
        kCGWindowOwnerPID=42,
        kCGWindowBounds=dict(X=-800, Y=0, Width=800, Height=600),
    )
    quartz.CGWindowListCopyWindowInfo.return_value = [
        record,
        dict(record, kCGWindowOwnerName="Zoom helper", kCGWindowNumber=11),
    ]
    ax = Mock()
    ax.AXUIElementCreateSystemWide.return_value = 1

    def hit(_system: int, x: int, y: int, element: ctypes.c_void_p) -> int:
        ctypes.cast(element, ctypes.POINTER(ctypes.c_void_p))[0] = 2
        return 0

    def pid(_element: object, result: ctypes.c_void_p) -> int:
        ctypes.cast(result, ctypes.POINTER(ctypes.c_int32))[0] = 42
        return 0

    ax.AXUIElementCopyElementAtPosition.side_effect = hit
    ax.AXUIElementGetPid.side_effect = pid
    monkeypatch.setattr(macos, "_accessibility", lambda: ax)
    desktop = macos.MacOS()
    assert desktop.windows() == {10: DIALOG}
    assert desktop.owns(DIALOG, (-300, 250))
    assert ax.CFRelease.call_args_list == [call(2), call(1)]


def test_mac_quartz_click_states_and_cursor_restore(quartz: Mock) -> None:
    assert macos.MacOS().double_click((-300, 250))
    assert [item.args[2] for item in quartz.CGEventSetIntegerValueField.call_args_list] == [1, 1, 2, 2]
    assert quartz.CGEventCreateMouseEvent.call_args.args[2] == (40, 60)
    assert quartz.CGEventPost.call_count == 6
