"""Run all adapters against simulated OS calls, including on foreign hosts."""

import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from solin.platform import screen_share, shortcut_output
from solin.platform.screen_share import macos
from solin.platform.windows import hotkeys
from solin.platform.windows.zoom import native


def active() -> bool:
    return False


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch) -> Mock:
    execute = Mock(return_value=subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(subprocess, "run", execute)
    return execute


def host(monkeypatch: pytest.MonkeyPatch, platform: str):
    for module in (shortcut_output, screen_share):
        monkeypatch.setattr(module, "sys", SimpleNamespace(platform=platform))


def test_windows_layout_modifiers_and_partial_batch_cleanup(monkeypatch: pytest.MonkeyPatch):
    host(monkeypatch, "win32")
    monkeypatch.setattr(hotkeys, "_scan_character", lambda key: 0x01BB if key == "+" else -1)
    desktop = Mock()
    monkeypatch.setattr(native, "WindowsDesktop", lambda: desktop)
    send = desktop.user.SendInput
    send.side_effect = [5, 1, 6]
    assert shortcut_output.accepts("Ctrl++")
    assert shortcut_output.send("Ctrl++", active) == "send_failed"
    batch, cleanup = send.call_args_list
    assert [item.data.key.vk for item in batch.args[1]] == [17, 16, 187, 187, 16, 17]
    assert [(item.data.key.vk, item.data.key.flags) for item in cleanup.args[1]] == [(17, 2)]
    assert shortcut_output.send("Ctrl++", active) == ""


def test_windows_unknown_or_cancelled_never_sends(monkeypatch: pytest.MonkeyPatch):
    host(monkeypatch, "win32")
    desktop = Mock()
    monkeypatch.setattr(native, "WindowsDesktop", lambda: desktop)
    assert not shortcut_output.accepts("F25")
    assert shortcut_output.send("F25", active) == "unsupported"
    assert shortcut_output.send("Alt+F5", lambda: True) == "cancelled"
    desktop.user.SendInput.assert_not_called()


def test_mac_accessibility_and_portable_command(monkeypatch: pytest.MonkeyPatch, run: Mock):
    host(monkeypatch, "darwin")
    monkeypatch.setattr(macos, "trusted", lambda: False)
    monkeypatch.setattr(macos, "import_module", Mock())
    assert shortcut_output.send("Ctrl+,", active) == "permission"
    run.assert_not_called()
    monkeypatch.setattr(macos, "trusted", lambda: True)
    assert shortcut_output.send("Ctrl+,", active) == ""
    assert "command down" in run.call_args.args[0][-1]
    run.return_value = subprocess.CompletedProcess([], 1)
    assert shortcut_output.send("Ctrl+,", active) == "send_failed"


def test_x11_sends_directly_without_changing_focus(monkeypatch: pytest.MonkeyPatch, run: Mock):
    host(monkeypatch, "linux")
    monkeypatch.setenv("DISPLAY", ":1")
    monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(screen_share.shutil, "which", lambda _: "/usr/bin/xdotool")
    assert shortcut_output.send("Ctrl+,", active) == ""
    assert run.call_count == 1
    assert run.call_args.args[0] == ["xdotool", "key", "--clearmodifiers", "ctrl+comma"]
    run.return_value = subprocess.CompletedProcess([], 2)
    assert shortcut_output.send("Alt+S", active) == "send_failed"
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-1")
    assert shortcut_output.send("Alt+S", active) == "unsupported"
    monkeypatch.delenv("WAYLAND_DISPLAY")
    monkeypatch.setattr(screen_share.shutil, "which", lambda _: None)
    assert shortcut_output.send("Alt+S", active) == "unsupported"
    assert run.call_count == 2
