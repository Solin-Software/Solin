"""Keyboard shortcuts that control Solin, such as keys sent by a game-controller mapper.

Two layers:

* ``ControlActionExecutor`` turns an action id into calls on existing app
  controllers (the same ones the remote-control web app drives).
* ``ControlShortcutController`` listens for the configured key chords. On
  Windows it can register system-wide hotkeys so the keys work while another
  window has focus; everywhere else (and as a fallback) it uses application
  shortcuts that work while any Solin window is active.
"""

from __future__ import annotations

import ctypes
import logging
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from PySide6.QtCore import QAbstractNativeEventFilter, QCoreApplication, QObject, Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QWidget

from solin.core.integrations.automation.control_shortcuts import (
    ACTION_MEDIA_NEXT,
    ACTION_MEDIA_PREVIOUS,
    ACTION_MEDIA_STOP,
    ACTION_MEDIA_TOGGLE,
    ACTION_PROJECTION_SCREENS_TOGGLE,
    ACTION_TIMER_START_NEXT,
    ACTION_TIMER_STOP,
    SCENE_NEXT,
    SCENE_OUTPUT_PROGRAM,
    SCENE_PREVIOUS,
    SCENE_TAKE,
    ControlActionRef,
    ControlShortcut,
    is_gamepad_trigger,
    next_timer_part_id,
    parse_control_action,
    stepped_scene_id,
)
from solin.core.scenes.model import BusId
from solin.core.timer.models import PartState

log = logging.getLogger(__name__)

STATUS_BACKGROUND = "background"
STATUS_CONTROLLER = "controller"
STATUS_FOCUSED = "focused"
STATUS_CONFLICT = "conflict"
STATUS_INVALID = "invalid"
STATUS_DUPLICATE = "duplicate"

_OUTPUT_BUSES = {
    SCENE_OUTPUT_PROGRAM: BusId.VIRTUAL_CAMERA,
    "projection": BusId.MEDIA_WINDOWS,
}


class ControlShortcutSource(Protocol):
    def background_enabled(self) -> bool: ...

    def shortcuts(self) -> list[ControlShortcut]: ...


@dataclass(frozen=True, slots=True)
class ControlActionTargets:
    projection_session: Any
    projection_playback: Any
    media_projection: Any
    projection_stop: Any
    projection_screens: Any
    timer_operations: Any
    scene_runtime: Any


class ControlActionExecutor:
    """Runs one control action on the Qt main thread; never raises."""

    def __init__(self, targets: ControlActionTargets) -> None:
        self._targets = targets

    def execute(self, action: str) -> bool:
        ref = parse_control_action(action)
        if ref is None:
            log.warning("Ignoring unknown control shortcut action: %s", action)
            return False
        try:
            return self._execute(ref)
        except Exception:  # noqa: BLE001 - shortcut boundary must not crash the app
            log.exception("Control shortcut action failed: %s", action)
            return False

    def _execute(self, ref: ControlActionRef) -> bool:
        targets = self._targets
        if ref.kind == ACTION_MEDIA_TOGGLE:
            if targets.projection_session.state_type == "idle":
                return False
            targets.projection_playback.toggle()
            return True
        if ref.kind in (ACTION_MEDIA_NEXT, ACTION_MEDIA_PREVIOUS):
            offset = 1 if ref.kind == ACTION_MEDIA_NEXT else -1
            playback = targets.projection_playback
            if not playback.can_navigate(offset):
                return False
            result = targets.media_projection.on_playlist_navigate(playback.queue.index + offset)
            return bool(result.accepted)
        if ref.kind == ACTION_MEDIA_STOP:
            if targets.projection_session.state_type == "idle":
                return False
            targets.projection_stop.stop_projection()
            return True
        if ref.kind == ACTION_PROJECTION_SCREENS_TOGGLE:
            showing = bool(targets.projection_session.projection_windows)
            targets.projection_screens.on_monitor_all(not showing)
            return True
        if ref.kind == ACTION_TIMER_START_NEXT:
            operations = targets.timer_operations
            parts = [
                (part.id, part.state is PartState.IDLE)
                for part in operations.session.schedule.iter_parts()
            ]
            part_id = next_timer_part_id(parts)
            return bool(part_id) and bool(operations.start_part(part_id))
        if ref.kind == ACTION_TIMER_STOP:
            return bool(self._targets.timer_operations.stop_part())
        if ref.kind in (SCENE_NEXT, SCENE_PREVIOUS, SCENE_TAKE):
            return self._scene(ref)
        return False

    def _scene(self, ref: ControlActionRef) -> bool:
        runtime = self._targets.scene_runtime
        if runtime.hydration_in_progress:
            return False
        bus = _OUTPUT_BUSES[ref.output]
        scene_ids = [scene.id for scene in runtime.document.scenes]
        if ref.kind == SCENE_TAKE:
            scene_id = ref.scene_id if ref.scene_id in scene_ids else None
        else:
            step = 1 if ref.kind == SCENE_NEXT else -1
            scene_id = stepped_scene_id(scene_ids, runtime.desired_scene(bus) or None, step)
        if scene_id is None:
            return False
        runtime.select_scene(bus, scene_id)
        return True


class _WindowsHotkeys(QAbstractNativeEventFilter):
    """System-wide hotkeys through ``RegisterHotKey`` on the GUI thread's queue."""

    _WM_HOTKEY = 0x0312
    _MOD_NOREPEAT = 0x4000
    _FIRST_ID = 0x5100

    def __init__(self, on_hotkey: Callable[[int], None]) -> None:
        super().__init__()
        from ctypes import wintypes

        self._wintypes = wintypes
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._user32.RegisterHotKey.argtypes = (
            wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT,
        )
        self._user32.RegisterHotKey.restype = wintypes.BOOL
        self._user32.UnregisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int)
        self._user32.UnregisterHotKey.restype = wintypes.BOOL
        self._on_hotkey = on_hotkey
        self._ids: list[int] = []
        self._installed = False

    def register(self, modifiers: int, vk: int) -> int | None:
        if not self._installed:
            QCoreApplication.instance().installNativeEventFilter(self)
            self._installed = True
        hotkey_id = self._FIRST_ID + len(self._ids)
        if not self._user32.RegisterHotKey(None, hotkey_id, modifiers | self._MOD_NOREPEAT, vk):
            log.info(
                "Control shortcut hotkey is in use by another app (error=%s)",
                ctypes.get_last_error(),
            )
            return None
        self._ids.append(hotkey_id)
        return hotkey_id

    def clear(self) -> None:
        for hotkey_id in self._ids:
            self._user32.UnregisterHotKey(None, hotkey_id)
        self._ids.clear()

    def shutdown(self) -> None:
        self.clear()
        app = QCoreApplication.instance()
        if self._installed and app is not None:
            app.removeNativeEventFilter(self)
        self._installed = False

    def nativeEventFilter(self, event_type, message):  # noqa: N802 - Qt override
        # PySide passes a size-0 VoidPtr, which is falsy; test its address instead.
        address = int(message) if message is not None else 0
        if address and bytes(event_type) == b"windows_generic_MSG":
            msg = self._wintypes.MSG.from_address(address)
            if msg.message == self._WM_HOTKEY and int(msg.wParam) in self._ids:
                self._on_hotkey(int(msg.wParam))
                return True, 0
        return False, 0


def _default_background_backend(on_hotkey: Callable[[int], None]) -> Any | None:
    return _WindowsHotkeys(on_hotkey) if sys.platform == "win32" else None


def _windows_hotkey(sequence: str) -> tuple[int, int] | None:
    from solin.core.integrations.automation.shortcuts import windows_hotkey_for_sequence

    return windows_hotkey_for_sequence(sequence)


class ControlShortcutController(QObject):
    """Registers configured control shortcuts and reports how each one listens."""

    status_changed = Signal(object)  # dict[shortcut_id, STATUS_*]
    triggered = Signal(str)  # action id

    def __init__(
        self,
        source: ControlShortcutSource,
        execute: Callable[[str], object],
        host: QWidget,
        parent: QObject | None = None,
        *,
        background_backend_factory: Callable[
            [Callable[[int], None]], Any | None
        ] = _default_background_backend,
        hotkey_for_sequence: Callable[[str], tuple[int, int] | None] = _windows_hotkey,
        capture_gamepad: Callable[[str], bool] | None = None,
    ) -> None:
        super().__init__(parent)
        self._source = source
        self._execute = execute
        self._host = host
        self._background_factory = background_backend_factory
        self._hotkey_for_sequence = hotkey_for_sequence
        self._background: Any | None = None
        self._local: list[QShortcut] = []
        self._hotkey_actions: dict[int, str] = {}
        self._gamepad_actions: dict[str, str] = {}
        self._capture_gamepad = capture_gamepad
        self._status: dict[str, str] = {}
        self._closed = False

    @property
    def background_supported(self) -> bool:
        return sys.platform == "win32"

    @property
    def status(self) -> dict[str, str]:
        return dict(self._status)

    def refresh(self) -> None:
        if self._closed:
            return
        self._clear()
        status: dict[str, str] = {}
        use_background = self._source.background_enabled()
        if use_background and self._background is None:
            self._background = self._background_factory(self._on_hotkey)
        seen: set[str] = set()
        for shortcut in self._source.shortcuts():
            if not shortcut.enabled:
                continue
            if is_gamepad_trigger(shortcut.sequence):
                status[shortcut.id] = self._register_gamepad(shortcut)
                continue
            sequence = QKeySequence.fromString(
                shortcut.sequence, QKeySequence.SequenceFormat.PortableText
            )
            if sequence.isEmpty() or parse_control_action(shortcut.action) is None:
                status[shortcut.id] = STATUS_INVALID
                continue
            canonical = QKeySequence(sequence[0]).toString(
                QKeySequence.SequenceFormat.PortableText
            )
            if canonical in seen:
                status[shortcut.id] = STATUS_DUPLICATE
                continue
            seen.add(canonical)
            status[shortcut.id] = self._register(shortcut, canonical, use_background)
        self._status = status
        self.status_changed.emit(dict(status))

    def _register_gamepad(self, shortcut: ControlShortcut) -> str:
        if parse_control_action(shortcut.action) is None:
            return STATUS_INVALID
        if shortcut.sequence in self._gamepad_actions:
            return STATUS_DUPLICATE
        self._gamepad_actions[shortcut.sequence] = shortcut.action
        return STATUS_CONTROLLER

    def handle_gamepad(self, trigger: str) -> None:
        """A controller button was pressed; the settings editor may claim it first."""
        if self._closed:
            return
        if self._capture_gamepad is not None and self._capture_gamepad(trigger):
            return
        action = self._gamepad_actions.get(trigger)
        if action is not None:
            self._run(action)

    def _register(self, shortcut: ControlShortcut, sequence: str, use_background: bool) -> str:
        if use_background and self._background is not None:
            hotkey = self._hotkey_for_sequence(sequence)
            if hotkey is not None:
                hotkey_id = self._background.register(*hotkey)
                if hotkey_id is not None:
                    self._hotkey_actions[hotkey_id] = shortcut.action
                    return STATUS_BACKGROUND
            local_status = STATUS_CONFLICT
        else:
            local_status = STATUS_FOCUSED
        local = QShortcut(QKeySequence(sequence), self._host)
        local.setContext(Qt.ShortcutContext.ApplicationShortcut)
        local.setAutoRepeat(False)
        local.activated.connect(lambda action=shortcut.action: self._run(action))
        self._local.append(local)
        return local_status

    def _on_hotkey(self, hotkey_id: int) -> None:
        action = self._hotkey_actions.get(hotkey_id)
        if action is not None:
            self._run(action)

    def _run(self, action: str) -> None:
        if self._closed:
            return
        self.triggered.emit(action)
        self._execute(action)

    def _clear(self) -> None:
        for local in self._local:
            local.setEnabled(False)
            local.setParent(None)
            local.deleteLater()
        self._local.clear()
        self._hotkey_actions.clear()
        self._gamepad_actions.clear()
        if self._background is not None:
            self._background.clear()

    def shutdown(self) -> None:
        if self._closed:
            return
        self._clear()
        self._closed = True
        if self._background is not None:
            self._background.shutdown()
            self._background = None


__all__ = [
    "STATUS_BACKGROUND",
    "STATUS_CONTROLLER",
    "STATUS_CONFLICT",
    "STATUS_DUPLICATE",
    "STATUS_FOCUSED",
    "STATUS_INVALID",
    "ControlActionExecutor",
    "ControlActionTargets",
    "ControlShortcutController",
    "ControlShortcutSource",
]
