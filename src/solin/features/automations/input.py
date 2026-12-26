"""Profile-owned control inputs. Actions are admitted by the command target."""

from collections.abc import Callable

from PySide6.QtCore import QObject, Qt, Signal, Slot
from PySide6.QtGui import QGuiApplication, QKeySequence, QShortcut
from PySide6.QtQuick import QQuickItem, QQuickWindow

from solin.platform.windows.gamepad import Gamepad, create_gamepad
from solin.platform.windows.hotkeys import WindowsHotkeys, create_hotkeys, windows_hotkey_for_sequence

from .model import Binding
from .shortcuts import ShortcutKeys, canonical_keyboard_shortcut, parse_gamepad_trigger


class ControlInput(QObject):
    triggered = Signal(str)
    statusChanged = Signal()
    gamepadCaptured = Signal(str)

    def __init__(self, parent: QObject, *, available: Callable[[str], bool] | None = None) -> None:
        super().__init__(parent)
        self._available = available
        self._window: QQuickWindow | None = None
        self._bindings: tuple[Binding, ...] = ()
        self._background = False
        self._status: dict[str, str] = {}
        self._frozen = False
        self._closed = False
        self._recording = False
        self._blocked = False
        self._focus_blocked = False
        self._page: set[str] = set()
        self._keys: ShortcutKeys | None = None
        self._local: dict[QShortcut, str] = {}
        self._hotkeys: WindowsHotkeys | None = None
        self._global: dict[int, str] = {}
        self._gamepad: Gamepad | None = None
        self._buttons: dict[str, str] = {}
        self._capturing = False
        self._epoch = 0

    @property
    def keys(self) -> ShortcutKeys:
        if self._keys is None:
            self._keys = ShortcutKeys(self)
        return self._keys

    def configure(self, bindings: tuple[Binding, ...], background: bool) -> None:
        if self._closed:
            return
        self._bindings = bindings
        self._background = background
        self._refresh()

    @Slot(QQuickWindow)
    def attach(self, window: QQuickWindow) -> None:
        if self._closed or self._window is window:
            return
        self._detach()
        self._window = window
        window.destroyed.connect(self._window_gone)
        window.activeFocusItemChanged.connect(self._focus_changed)
        app = QGuiApplication.instance()
        if isinstance(app, QGuiApplication):
            app.focusWindowChanged.connect(self._focus_changed)
        self._focus_blocked = self._editing()
        self._refresh()

    def _detach(self) -> None:
        if self._window:
            self._window.destroyed.disconnect(self._window_gone)
            self._window.activeFocusItemChanged.disconnect(self._focus_changed)
            self._window = None
            app = QGuiApplication.instance()
            if isinstance(app, QGuiApplication):
                app.focusWindowChanged.disconnect(self._focus_changed)

    @Slot()
    def _window_gone(self) -> None:
        self._window = None
        self._local.clear()  # Owned by the dying window.
        app = QGuiApplication.instance()
        if isinstance(app, QGuiApplication):
            app.focusWindowChanged.disconnect(self._focus_changed)
        self._recording = False
        self._refresh()

    def _editing(self) -> bool:
        window = QGuiApplication.focusWindow()
        if window is None:
            return False
        if self._window is None or window is not self._window:
            return True
        item = self._window.activeFocusItem()
        return bool(item and item.flags() & QQuickItem.Flag.ItemAcceptsInputMethod)

    @Slot()
    def _focus_changed(self) -> None:
        blocked = self._editing()
        if blocked != self._focus_blocked:
            self._focus_blocked = blocked
            self._refresh()

    @Slot(bool, "QStringList")
    def setGuard(self, blocked: bool, pageShortcuts: list[str]) -> None:
        page = {canonical_keyboard_shortcut(key) for key in pageShortcuts}
        if not self._closed and (blocked != self._blocked or page != self._page):
            self._blocked = blocked
            self._page = page
            self._refresh()

    @Slot(bool)
    def setRecording(self, recording: bool) -> None:
        if not self._closed and recording != self._recording:
            self._recording = recording
            self._refresh()

    def freeze(self, frozen: bool) -> None:
        if not self._closed and frozen != self._frozen:
            self._frozen = frozen
            self._refresh()

    @Slot(str, result=str)
    def status(self, id: str) -> str:
        return self._status.get(id, "")

    def _clear_keyboard(self) -> None:
        for shortcut in self._local:
            shortcut.setEnabled(False)
            shortcut.deleteLater()
        self._local.clear()
        self._global.clear()
        if self._hotkeys:
            self._hotkeys.clear()

    def _refresh(self) -> None:
        self._clear_keyboard()
        buttons: dict[str, str] = {}
        active = self._window is not None and not self._frozen
        capture = active and self._recording
        listen = active and not (self._recording or self._blocked or self._focus_blocked)
        enabled = [b for b in self._bindings if b.enabled]
        gamepad_keys = {b.sequence for b in enabled if parse_gamepad_trigger(b.sequence)}
        if not self._gamepad and (capture or gamepad_keys):
            self._gamepad = create_gamepad(self)
            if self._gamepad:
                self._gamepad.pressed.connect(self._button)
        if (
            self._background
            and listen
            and not self._hotkeys
            and any(b.sequence not in gamepad_keys for b in enabled)
        ):
            self._hotkeys = create_hotkeys(self._hotkey)

        statuses: dict[str, str] = {}
        seen: set[str | tuple[int, int]] = set()
        native = self._background and self._hotkeys is not None
        page_keys = {windows_hotkey_for_sequence(key) for key in self._page} if native else set()
        for binding in enabled:
            key = binding.sequence
            button = key in gamepad_keys
            mapped = windows_hotkey_for_sequence(key) if native and not button else None
            if not self.keys.controlAssignable(key):
                status = "invalid"
            elif (button and not self._gamepad) or (self._available and not self._available(binding.action)):
                status = "unavailable"
            elif key in seen or mapped in seen:
                status = "duplicate"
            else:
                seen.add(key)
                if mapped:
                    seen.add(mapped)
                if button:
                    if listen:
                        buttons[key] = binding.action
                    status = "controller"
                elif not listen or key in self._page or (mapped and mapped in page_keys):
                    # A transient focus guard should not make the editor lose diagnostic state.
                    status = self._status.get(binding.id, "focused")
                else:
                    status = self._register(binding, mapped)
            statuses[binding.id] = status
        if self._gamepad and (buttons != self._buttons or capture != self._capturing):
            # Rebase held buttons only when their destination changes. An unrelated
            # page shortcut must not discard a queued controller press.
            self._buttons = buttons
            self._capturing = capture
            self._epoch += 1
            self._gamepad.listen(self._epoch if capture or buttons else None)
        if self._status != statuses:
            self._status = statuses
            self.statusChanged.emit()

    def _register(self, binding: Binding, mapped: tuple[int, int] | None) -> str:
        status = "focused"
        if mapped and self._hotkeys:
            identifier = self._hotkeys.register(*mapped)
            if identifier is not None:
                self._global[identifier] = binding.action
                return "background"
            status = "conflict"
        assert self._window is not None
        shortcut = QShortcut(QKeySequence(binding.sequence), self._window)
        shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        shortcut.setAutoRepeat(False)
        shortcut.activated.connect(self._activated)
        self._local[shortcut] = binding.action
        return status

    @Slot()
    def _activated(self) -> None:
        shortcut = self.sender()
        if isinstance(shortcut, QShortcut) and shortcut in self._local:
            self.triggered.emit(self._local[shortcut])

    def _hotkey(self, identifier: int) -> None:
        if identifier in self._global:
            self.triggered.emit(self._global[identifier])

    @Slot(int, str)
    def _button(self, epoch: int, trigger: str) -> None:
        if self._closed or epoch != self._epoch:
            return
        if self._capturing:
            self.gamepadCaptured.emit(trigger)
        elif trigger in self._buttons:
            self.triggered.emit(self._buttons[trigger])

    def shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._epoch += 1
        self._detach()
        self._clear_keyboard()
        self._hotkeys = None
        if self._gamepad:
            self._gamepad.shutdown()
        self._buttons.clear()
        self._status.clear()
