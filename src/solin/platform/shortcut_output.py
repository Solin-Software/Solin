"""Send one portable keyboard chord without changing desktop focus."""

import ctypes
import subprocess
import sys
from collections.abc import Callable

from . import screen_share
from .screen_share._contract import parse_hotkey


def accepts(sequence: str) -> bool:
    """Check the keyboard mapping without probing devices or desktop permissions."""
    if sys.platform == "win32":
        from .windows.hotkeys import windows_hotkey_for_sequence

        return windows_hotkey_for_sequence(sequence) is not None
    return screen_share.valid_hotkey(sequence)


def send(sequence: str, cancelled: Callable[[], bool]) -> str:
    if sys.platform == "win32":
        return _windows(sequence, cancelled)

    chord = parse_hotkey(sequence, apple=sys.platform == "darwin")
    if not chord or not screen_share.supported():
        return "unsupported"
    if sys.platform == "darwin":
        from .screen_share.macos import MacOS, command, trusted

        if command(chord) is None:
            return "unsupported"
        if not trusted():
            return "permission"
        return "" if MacOS().send(chord, cancelled) else "send_failed"

    # X11 event shortcuts target the current desktop, unlike the Zoom share toggle.
    from .screen_share.linux import key_sequence

    keys = key_sequence(chord)
    if not keys:
        return "unsupported"
    if cancelled():
        return "cancelled"
    result = subprocess.run(
        ["xdotool", "key", "--clearmodifiers", keys],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=1.0,
    )
    return "" if result.returncode == 0 else "send_failed"


def _windows(sequence: str, cancelled: Callable[[], bool]) -> str:
    from .windows.hotkeys import windows_hotkey_for_sequence
    from .windows.zoom.native import Input, KeyInput, WindowsDesktop

    mapped = windows_hotkey_for_sequence(sequence)
    if mapped is None:
        return "unsupported"
    modifiers, vk = mapped
    # RegisterHotKey flags, including any modifiers required by the keyboard layout.
    keys = [key for flag, key in ((2, 0x11), (1, 0x12), (4, 0x10), (8, 0x5B)) if modifiers & flag]
    keys.append(vk)
    down = [Input(kind=1, key=KeyInput(vk=key)) for key in keys]
    up = [Input(kind=1, key=KeyInput(vk=key, flags=2)) for key in reversed(keys)]
    send_input = WindowsDesktop().user.SendInput

    def inject(events: list[Input]) -> int:
        batch = (Input * len(events))(*events)
        return int(send_input(len(batch), batch, ctypes.sizeof(Input)))

    if cancelled():
        return "cancelled"
    sent = inject(down + up)
    if sent == 2 * len(keys):
        return ""
    if sent > 0:
        # A short SendInput can leave the first modifier keys held down.
        held = min(sent, 2 * len(keys) - sent)
        inject(up[-held:])
    return "send_failed"
