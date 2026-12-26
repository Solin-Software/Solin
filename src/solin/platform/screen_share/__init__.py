"""Blocking Zoom share automation. Call start and stop from a serialized worker."""

import logging
import os
import shutil
import subprocess
import sys
from collections.abc import Callable

from ._contract import Chord, Desktop, Point, never_cancelled, parse_hotkey
from ._interaction import Interaction

__all__ = [
    "cursor_position",
    "macos_accessibility_trusted",
    "start_share",
    "stop_share",
    "supported",
    "valid_hotkey",
]

log = logging.getLogger(__name__)
USE_ZOOM_WINDOW_DETECTION_BEFORE_CLICK = True


def supported() -> bool:
    """Check the platform and X11 prerequisites without requesting permissions."""
    if sys.platform in {"win32", "darwin"}:
        return True
    if not sys.platform.startswith("linux"):
        return False
    session = os.environ.get("XDG_SESSION_TYPE", "").casefold()
    return bool(
        os.environ.get("DISPLAY")
        and session in {"", "x11"}
        and not os.environ.get("WAYLAND_DISPLAY")
        and shutil.which("xdotool")
    )


def valid_hotkey(hotkey: str) -> bool:
    """Validate dispatch syntax for this OS without loading a desktop or probing permissions."""
    return _supported_chord(hotkey) is not None


def _supported_chord(hotkey: str) -> Chord | None:
    chord = parse_hotkey(hotkey, apple=sys.platform == "darwin")
    return chord if chord is not None and _accepts(chord) else None


def _accepts(chord: Chord) -> bool:
    if sys.platform == "win32":
        from .windows import accepts

        return accepts(chord)
    if sys.platform == "darwin":
        from .macos import command

        return command(chord) is not None
    if sys.platform.startswith("linux"):
        from .linux import key_sequence

        return key_sequence(chord) is not None
    return False


def _desktop() -> Desktop | None:
    if not supported():
        return None
    if sys.platform == "win32":
        from .windows import Windows

        return Windows()
    if sys.platform == "darwin":
        from .macos import MacOS

        return MacOS()
    from .linux import Linux

    return Linux()


def macos_accessibility_trusted() -> bool | None:
    """Query Accessibility without a prompt. Other systems return None."""
    if sys.platform != "darwin":
        return None
    from .macos import trusted

    try:
        return trusted()
    except (AttributeError, OSError):
        log.exception("Cannot query macOS Accessibility")
        return False


def cursor_position() -> Point | None:
    """Return native global coordinates in the same space as the share click."""
    try:
        desktop = _desktop()
        return desktop.cursor() if desktop else None
    except Exception:  # noqa: BLE001 - native APIs and PyObjC can raise platform-specific errors
        log.debug("Cannot read desktop cursor", exc_info=True)
        return None


def start_share(
    hotkey: str,
    x: int,
    y: int,
    *,
    movement_warning: Callable[[], None],
    cancelled: Callable[[], bool] | None = None,
) -> bool:
    """Select the target or send only the toggle for (-1, -1).

    Cancellation prevents further input. Once a double-click has been sent,
    confirmation still runs so the caller can compensate a late start.
    """
    return _toggle(hotkey, None if (x, y) == (-1, -1) else (x, y), movement_warning, cancelled)


def stop_share(hotkey: str) -> bool:
    """Send the configured share toggle once."""
    return _toggle(hotkey, None, None, None)


def _toggle(
    hotkey: str,
    target: Point | None,
    warning: Callable[[], None] | None,
    cancelled: Callable[[], bool] | None,
) -> bool:
    chord = _supported_chord(hotkey)
    if chord is None:
        return False
    cancelled = cancelled or never_cancelled
    try:
        if cancelled():
            return False
        desktop = _desktop()
        if desktop is None:
            return False
        with desktop.session():
            initial = desktop.windows()
            if not initial:
                log.warning("No visible Zoom window could be verified. Share shortcut suppressed")
                return False
            if target is None:
                return not cancelled() and desktop.send(chord, cancelled)
            if warning is None:
                return False
            return Interaction(desktop, target, warning, cancelled).start(
                chord, initial, detect=USE_ZOOM_WINDOW_DETECTION_BEFORE_CLICK
            )
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("Zoom share automation unavailable: %s", exc)
    except Exception:  # noqa: BLE001 - contain platform-specific native failures at the worker boundary
        log.exception("Zoom share automation failed")
    return False
