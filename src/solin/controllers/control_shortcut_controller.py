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
from itertools import count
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
from solin.core.integrations.automation.shortcuts import (
    canonical_control_trigger,
    windows_hotkey_for_sequence,
)
from solin.core.scenes.model import BusId
from solin.core.timer.models import PartState
from solin.ui.keyboard_shortcuts import built_in_shortcuts

log = logging.getLogger(__name__)

STATUS_BACKGROUND = "background"
STATUS_CONTROLLER = "controller"
STATUS_FOCUSED = "focused"
STATUS_CONFLICT = "conflict"
STATUS_INVALID = "invalid"
STATUS_DUPLICATE = "duplicate"
STATUS_UNAVAILABLE = "unavailable"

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
    has_visible_timer_schedule: Callable[[], bool]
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

    def action_available(self, ref: ControlActionRef) -> bool:
        if ref.kind != SCENE_TAKE:
            return True
        runtime = self._targets.scene_runtime
        return ref.available_in(
            runtime.workspace.catalog.active_collection_id,
            [scene.id for scene in runtime.document.scenes],
        )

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
            if not targets.projection_stop.can_stop_projection():
                return False
            targets.projection_stop.stop_projection()
            return True
        if ref.kind == ACTION_PROJECTION_SCREENS_TOGGLE:
            showing = bool(targets.projection_session.projection_windows)
            targets.projection_screens.on_monitor_all(not showing)
            return True
        if ref.kind == ACTION_TIMER_START_NEXT:
            if not targets.has_visible_timer_schedule():
                return False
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
        if ref.kind == SCENE_TAKE:
            if not self.action_available(ref):
                return False
            scene_id = ref.scene_id
        else:
            scene_ids = [scene.id for scene in runtime.document.scenes]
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
    # WM_HOTKEY can outlive UnregisterHotKey. Keep IDs unique on the GUI
    # thread, including across replacement backends during runtime recovery.
    _ids_for_thread = count(1)
    _LAST_ID = 0xBFFF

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
        self._ids: set[int] = set()
        self._installed = False

    def register(self, modifiers: int, vk: int) -> int | None:
        hotkey_id = next(self._ids_for_thread)
        if hotkey_id > self._LAST_ID:
            log.warning("Windows control shortcut registration IDs exhausted")
            return None
        if not self._installed:
            QCoreApplication.instance().installNativeEventFilter(self)
            self._installed = True
        if not self._user32.RegisterHotKey(None, hotkey_id, modifiers | self._MOD_NOREPEAT, vk):
            log.info(
                "Control shortcut hotkey is in use by another app (error=%s)",
                ctypes.get_last_error(),
            )
            return None
        self._ids.add(hotkey_id)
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
        if address and bytes(event_type) in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            msg = self._wintypes.MSG.from_address(address)
            if not msg.hWnd and msg.message == self._WM_HOTKEY and int(msg.wParam) in self._ids:
                self._on_hotkey(int(msg.wParam))
                return True, 0
        return False, 0


def _default_background_backend(on_hotkey: Callable[[int], None]) -> Any | None:
    if sys.platform != "win32":
        return None
    try:
        return _WindowsHotkeys(on_hotkey)
    except OSError:
        log.warning("Windows background shortcuts are unavailable", exc_info=True)
        return None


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
        hotkey_for_sequence: Callable[[str], tuple[int, int] | None] = windows_hotkey_for_sequence,
        capture_gamepad: Callable[[str], bool] | None = None,
        gamepad: Any | None = None,
        action_available: Callable[[ControlActionRef], bool] = lambda _ref: True,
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
        self._gamepad = gamepad
        self._action_available = action_available
        self._status: dict[str, str] = {}
        self._closed = False
        self._suspended = False
        self._keyboard_recording = False
        self._controller_editor_open = False
        self._gamepad_running = False
        if gamepad is not None:
            gamepad.pressed.connect(self.handle_gamepad)

    @property
    def status(self) -> dict[str, str]:
        return dict(self._status)

    def refresh(self) -> dict[str, str]:
        if self._closed or self._suspended:
            return self.status
        self._clear_keyboard()
        self._gamepad_actions.clear()
        status: dict[str, str] = {}
        use_background = self._source.background_enabled()
        if use_background and not self._keyboard_recording and self._background is None:
            self._background = self._background_factory(self._on_hotkey)
        seen: set[str] = set()
        seen_native: set[tuple[int, int]] = set()
        reserved = built_in_shortcuts()
        for shortcut in self._source.shortcuts():
            if not shortcut.enabled:
                continue
            ref = parse_control_action(shortcut.action)
            sequence = canonical_control_trigger(shortcut.sequence)
            if not sequence or ref is None or sequence in reserved:
                status[shortcut.id] = STATUS_INVALID
                continue
            gamepad = is_gamepad_trigger(sequence)
            if not self._action_available(ref) or (gamepad and self._gamepad is None):
                status[shortcut.id] = STATUS_UNAVAILABLE
                continue
            hotkey = (self._hotkey_for_sequence(sequence)
                      if use_background and self._background is not None and not gamepad else None)
            if sequence in seen or hotkey in seen_native:
                status[shortcut.id] = STATUS_DUPLICATE
                continue
            seen.add(sequence)
            if hotkey is not None:
                seen_native.add(hotkey)
            if gamepad:
                self._gamepad_actions[sequence] = shortcut.action
                status[shortcut.id] = STATUS_CONTROLLER
            elif self._keyboard_recording:
                if shortcut.id in self._status:
                    status[shortcut.id] = self._status[shortcut.id]
            else:
                status[shortcut.id] = self._register(shortcut.action, sequence, hotkey)
        self._sync_gamepad()
        self._status = status
        return self.status

    def set_keyboard_recording(self, recording: bool) -> None:
        if self._closed or recording == self._keyboard_recording:
            return
        self._keyboard_recording = recording
        if recording:
            self._clear_keyboard()
        else:
            self.status_changed.emit(self.refresh())

    def set_controller_editor_open(self, opened: bool) -> None:
        self._controller_editor_open = opened
        self._sync_gamepad()

    def set_suspended(self, suspended: bool) -> None:
        if self._closed or suspended == self._suspended:
            return
        self._suspended = suspended
        if suspended:
            self._clear_keyboard()
            self._sync_gamepad()
        else:
            self.status_changed.emit(self.refresh())

    def _sync_gamepad(self) -> None:
        if self._gamepad is None:
            return
        running = (not self._closed and not self._suspended
                   and (self._controller_editor_open or bool(self._gamepad_actions)))
        if running == self._gamepad_running:
            return
        self._gamepad_running = running
        if running:
            self._gamepad.start()
        else:
            self._gamepad.stop()

    def handle_gamepad(self, trigger: str) -> None:
        """A controller button was pressed; the settings editor may claim it first."""
        if self._closed or self._suspended:
            return
        if self._capture_gamepad is not None and self._capture_gamepad(trigger):
            return
        action = self._gamepad_actions.get(trigger)
        if action is not None:
            self._run(action)

    def _register(
        self, action: str, sequence: str, hotkey: tuple[int, int] | None,
    ) -> str:
        local_status = STATUS_FOCUSED
        if hotkey is not None and self._background is not None:
            hotkey_id = self._background.register(*hotkey)
            if hotkey_id is not None:
                self._hotkey_actions[hotkey_id] = action
                return STATUS_BACKGROUND
            local_status = STATUS_CONFLICT
        local = QShortcut(QKeySequence(sequence), self._host)
        local.setContext(Qt.ShortcutContext.ApplicationShortcut)
        local.setAutoRepeat(False)
        local.activated.connect(lambda: self._run(action))
        self._local.append(local)
        return local_status

    def _on_hotkey(self, hotkey_id: int) -> None:
        action = self._hotkey_actions.get(hotkey_id)
        if action is not None:
            self._run(action)

    def _run(self, action: str) -> None:
        if self._closed or self._suspended:
            return
        self.triggered.emit(action)
        self._execute(action)

    def _clear_keyboard(self) -> None:
        for local in self._local:
            local.setEnabled(False)
            local.setParent(None)
            local.deleteLater()
        self._local.clear()
        self._hotkey_actions.clear()
        if self._background is not None:
            self._background.clear()

    def shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._clear_keyboard()
        self._gamepad_actions.clear()
        self._sync_gamepad()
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
    "STATUS_UNAVAILABLE",
    "ControlActionExecutor",
    "ControlActionTargets",
    "ControlShortcutController",
    "ControlShortcutSource",
]
