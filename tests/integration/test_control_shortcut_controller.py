import ctypes
import sys
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget

from solin.controllers.control_shortcut_controller import (
    STATUS_BACKGROUND,
    STATUS_CONFLICT,
    STATUS_DUPLICATE,
    STATUS_FOCUSED,
    STATUS_INVALID,
    ControlActionExecutor,
    ControlActionTargets,
    ControlShortcutController,
    _WindowsHotkeys,
)
from solin.core.integrations.automation.control_shortcuts import (
    ACTION_MEDIA_NEXT,
    ACTION_MEDIA_STOP,
    ACTION_MEDIA_TOGGLE,
    ACTION_PROJECTION_SCREENS_TOGGLE,
    ACTION_TIMER_START_NEXT,
    ACTION_TIMER_STOP,
    SCENE_NEXT,
    SCENE_PREVIOUS,
    ControlShortcut,
    scene_step_action,
    scene_take_action,
)
from solin.core.scenes.model import BusId
from solin.core.timer.models import PartState
from solin.main_window import MainWindow


class _Source:
    def __init__(self, shortcuts, *, background=True):
        self._shortcuts = shortcuts
        self.background = background

    def background_enabled(self):
        return self.background

    def shortcuts(self):
        return list(self._shortcuts)


class _Backend:
    def __init__(self, on_hotkey, taken=()):
        self.on_hotkey = on_hotkey
        self.taken = set(taken)
        self.registered = {}
        self.cleared = 0
        self.closed = False

    def register(self, modifiers, vk):
        if (modifiers, vk) in self.taken:
            return None
        hotkey_id = 100 + len(self.registered)
        self.registered[hotkey_id] = (modifiers, vk)
        return hotkey_id

    def clear(self):
        self.cleared += 1
        self.registered.clear()

    def shutdown(self):
        self.closed = True


class _Gamepad(QObject):
    pressed = Signal(str)

    def __init__(self):
        super().__init__()
        self.running = False

    def start(self):
        self.running = True

    def stop(self):
        self.running = False


def _fake_hotkey(sequence):
    return 0, QKeySequence(sequence)[0].toCombined()


def _controller(source, qt_object_owner, *, taken=(), hotkey_for_sequence=_fake_hotkey, **controller_options):
    host = QWidget()
    executed = []
    backends = []

    def factory(on_hotkey):
        backends.append(_Backend(on_hotkey, taken))
        return backends[-1]

    controller = ControlShortcutController(
        source,
        executed.append,
        host,
        qt_object_owner,
        background_backend_factory=factory,
        hotkey_for_sequence=hotkey_for_sequence,
        **controller_options,
    )
    return SimpleNamespace(controller=controller, host=host, executed=executed, backends=backends)


def test_background_hotkeys_register_and_trigger_actions(qt_object_owner):
    source = _Source([
        ControlShortcut("a", ACTION_MEDIA_TOGGLE, "F13"),
        ControlShortcut("b", ACTION_MEDIA_STOP, "F14"),
        ControlShortcut("off", ACTION_MEDIA_NEXT, "F15", enabled=False),
    ])
    ctx = _controller(source, qt_object_owner)
    assert ctx.controller.refresh() == {"a": STATUS_BACKGROUND, "b": STATUS_BACKGROUND}
    backend = ctx.backends[0]
    assert len(backend.registered) == 2
    for hotkey_id in list(backend.registered):
        backend.on_hotkey(hotkey_id)
    assert ctx.executed == [ACTION_MEDIA_TOGGLE, ACTION_MEDIA_STOP]
    ctx.controller.shutdown()
    assert backend.closed
    backend.on_hotkey(100)
    assert len(ctx.executed) == 2


def test_taken_hotkey_falls_back_to_application_shortcut(qt_object_owner):
    source = _Source([ControlShortcut("a", ACTION_MEDIA_TOGGLE, "F13")])
    ctx = _controller(source, qt_object_owner, taken={_fake_hotkey("F13")})
    ctx.controller.refresh()
    assert ctx.controller.status == {"a": STATUS_CONFLICT}
    ctx.host.show()
    ctx.host.activateWindow()
    assert QTest.qWaitForWindowActive(ctx.host)
    QTest.keyClick(ctx.host, Qt.Key.Key_F13)
    assert ctx.executed == [ACTION_MEDIA_TOGGLE]
    ctx.controller.shutdown()


@pytest.mark.parametrize("builtin_key", [QKeySequence.StandardKey.Find, "F2", "Ctrl+R", "Esc"])
def test_control_shortcut_leaves_builtin_command_available(qt_object_owner, request, builtin_key):
    key = (QKeySequence(builtin_key) if isinstance(builtin_key, str)
           else QKeySequence.keyBindings(builtin_key)[0])
    source = _Source([ControlShortcut("a", ACTION_MEDIA_STOP, key.toString())], background=False)
    ctx = _controller(source, qt_object_owner)
    request.addfinalizer(ctx.controller.shutdown)
    found = []
    builtin = QShortcut(key, ctx.host)
    builtin.activated.connect(lambda: found.append(True))
    ctx.host.show()
    ctx.host.activateWindow()
    assert QTest.qWaitForWindowActive(ctx.host)
    ctx.controller.refresh()

    QTest.keyClick(ctx.host, key[0].key(), key[0].keyboardModifiers())

    assert found == [True]
    assert ctx.executed == []
    assert ctx.controller.status["a"] != STATUS_FOCUSED


@pytest.mark.skipif(sys.platform != "win32", reason="uses Win32 hotkey registration")
def test_windows_hotkey_does_not_reuse_id_with_message_in_flight(request):
    from ctypes import wintypes

    calls = []
    backend = _WindowsHotkeys(calls.append)
    request.addfinalizer(backend.shutdown)
    old_id = backend.register(0x0007, 0x87)  # Ctrl+Alt+Shift+F24
    assert old_id is not None
    pending_message = wintypes.MSG(message=0x0312, wParam=old_id, lParam=(0x87 << 16) | 0x0007)
    backend.clear()
    new_id = backend.register(0x0007, 0x86)  # Ctrl+Alt+Shift+F23
    assert new_id is not None
    current_message = wintypes.MSG(message=0x0312, wParam=new_id, lParam=(0x86 << 16) | 0x0007)

    for message in (pending_message, current_message):
        backend.nativeEventFilter(b"windows_dispatcher_MSG", ctypes.addressof(message))

    assert calls == [new_id]


def test_two_spellings_of_same_native_chord_only_register_once(qt_object_owner, request):
    source = _Source([
        ControlShortcut("plain", ACTION_MEDIA_STOP, "Ctrl++"),
        ControlShortcut("shift", ACTION_MEDIA_NEXT, "Ctrl+Shift++"),
    ])
    ctx = _controller(source, qt_object_owner, hotkey_for_sequence=lambda _sequence: (6, 0xBB))
    request.addfinalizer(ctx.controller.shutdown)

    assert ctx.controller.refresh() == {"plain": STATUS_BACKGROUND, "shift": STATUS_DUPLICATE}
    assert len(ctx.backends[0].registered) == 1


def test_removed_scene_hotkey_is_released_and_restored(qt_object_owner, request):
    action = scene_take_action("program", "collection", "s1")
    source = _Source([ControlShortcut("scene", action, "F13")])
    scene_ids = {"s1"}
    ctx = _controller(source, qt_object_owner, action_available=lambda ref: ref.available_in("collection", scene_ids))
    request.addfinalizer(ctx.controller.shutdown)
    assert ctx.controller.refresh() == {"scene": STATUS_BACKGROUND}

    scene_ids.clear()
    ctx.controller.refresh()
    assert ctx.backends[0].registered == {}

    scene_ids.add("s1")
    assert ctx.controller.refresh() == {"scene": STATUS_BACKGROUND}
    assert len(ctx.backends[0].registered) == 1


def test_aborted_main_window_releases_control_inputs(qt_object_owner, request):
    class Runtime(MainWindow):
        def __init__(self):
            QWidget.__init__(self)
            self._shutdown_controller = SimpleNamespace(shutdown=lambda: None)
            self._deferred_startup_started = True

    host = Runtime()
    gamepad = _Gamepad()
    backends = []

    def factory(on_hotkey):
        backends.append(_Backend(on_hotkey))
        return backends[-1]

    source = _Source([
        ControlShortcut("key", ACTION_MEDIA_STOP, "F13"),
        ControlShortcut("pad", ACTION_MEDIA_STOP, "gamepad:up"),
    ])
    controller = ControlShortcutController(
        source, lambda _action: None, host, qt_object_owner,
        background_backend_factory=factory, hotkey_for_sequence=lambda _sequence: (0, 0x7C),
        gamepad=gamepad,
    )
    request.addfinalizer(controller.shutdown)
    host._control_shortcuts = controller
    controller.refresh()
    assert backends[0].registered and gamepad.running

    host.setEnabled(False)
    assert not backends[0].registered and not gamepad.running
    host.setEnabled(True)
    assert backends[0].registered and gamepad.running

    host._abort_partial_resources()

    assert not backends[0].registered
    assert backends[0].closed
    assert not gamepad.running


def test_foreground_mode_duplicates_invalid_and_disabled_bindings(qt_object_owner):
    source = _Source([
        ControlShortcut("a", ACTION_MEDIA_TOGGLE, "Ctrl+F1"),
        ControlShortcut("dup", ACTION_MEDIA_STOP, "ctrl+f1"),
        ControlShortcut("bad", "media.explode", "F2"),
    ], background=False)
    ctx = _controller(source, qt_object_owner)
    ctx.controller.refresh()
    assert ctx.controller.status == {
        "a": STATUS_FOCUSED, "dup": STATUS_DUPLICATE, "bad": STATUS_INVALID,
    }
    assert ctx.backends == []
    source._shortcuts = [ControlShortcut(item.id, item.action, item.sequence, False)
                         for item in source._shortcuts]
    ctx.controller.refresh()
    assert ctx.controller.status == {}
    assert ctx.controller._local == []
    ctx.controller.shutdown()


class _Playback:
    def __init__(self):
        self.calls = []

    def toggle(self):
        self.calls.append("toggle")

    def manual_navigation_target(self, offset):
        return 0 if offset > 0 else None


class _Timer:
    def __init__(self, states):
        self.parts = [SimpleNamespace(id=f"p{i}", state=state) for i, state in enumerate(states)]
        self.session = SimpleNamespace(schedule=SimpleNamespace(iter_parts=lambda: iter(self.parts)))
        self.started = []
        self.stopped = 0

    def start_part(self, part_id):
        self.started.append(part_id)
        return True

    def stop_part(self, part_id=None):
        self.stopped += 1
        return True


class _Scenes:
    hydration_in_progress = False

    def __init__(self):
        self.workspace = SimpleNamespace(catalog=SimpleNamespace(active_collection_id="collection"))
        self.document = SimpleNamespace(scenes=(
            SimpleNamespace(id="s1"), SimpleNamespace(id="s2"), SimpleNamespace(id="s3"),
        ))
        self.desired = {BusId.VIRTUAL_CAMERA: "s3", BusId.MEDIA_WINDOWS: ""}
        self.selected = []

    def desired_scene(self, bus):
        return self.desired[bus]

    def select_scene(self, bus, scene_id):
        self.selected.append((bus, scene_id))


def _executor(state_type="video", windows=(), *, tab_pending=False, timer_visible=True):
    playback = _Playback()
    navigated = []
    stops = []
    monitors = []
    timer = _Timer([PartState.STOPPED, PartState.IDLE, PartState.IDLE])
    scenes = _Scenes()
    targets = ControlActionTargets(
        projection_session=SimpleNamespace(state_type=state_type, projection_windows=list(windows)),
        projection_playback=playback,
        media_projection=SimpleNamespace(
            on_playlist_navigate=lambda index: navigated.append(index) or SimpleNamespace(accepted=True)
        ),
        projection_stop=SimpleNamespace(
            can_stop_projection=lambda: state_type != "idle" or tab_pending,
            stop_projection=lambda: stops.append(True),
        ),
        projection_screens=SimpleNamespace(on_monitor_all=monitors.append),
        timer_operations=timer,
        has_visible_timer_schedule=lambda: timer_visible,
        scene_runtime=scenes,
    )
    return SimpleNamespace(
        executor=ControlActionExecutor(targets), playback=playback, navigated=navigated,
        stops=stops, monitors=monitors, timer=timer, scenes=scenes,
    )


def test_executor_media_projection_and_timer_actions():
    ctx = _executor()
    assert ctx.executor.execute(ACTION_MEDIA_TOGGLE)
    assert ctx.playback.calls == ["toggle"]
    assert ctx.executor.execute(ACTION_MEDIA_NEXT)
    assert ctx.navigated == [0]
    assert not ctx.executor.execute("media.previous")
    assert ctx.navigated == [0]
    assert ctx.executor.execute(ACTION_MEDIA_STOP)
    assert ctx.stops == [True]
    assert ctx.executor.execute(ACTION_PROJECTION_SCREENS_TOGGLE)
    assert ctx.monitors == [True]
    assert ctx.executor.execute(ACTION_TIMER_START_NEXT)
    assert ctx.timer.started == ["p1"]
    assert ctx.executor.execute(ACTION_TIMER_STOP)
    assert ctx.timer.stopped == 1
    assert not ctx.executor.execute("unknown")


def test_executor_ignores_transport_while_idle_and_hides_open_screens():
    ctx = _executor(state_type="idle", windows=[object()])
    assert not ctx.executor.execute(ACTION_MEDIA_TOGGLE)
    assert not ctx.executor.execute(ACTION_MEDIA_STOP)
    assert ctx.playback.calls == [] and ctx.stops == []
    ctx.executor.execute(ACTION_PROJECTION_SCREENS_TOGGLE)
    assert ctx.monitors == [False]


def test_executor_stops_a_pending_tab_capture_while_projection_is_idle():
    ctx = _executor(state_type="idle", tab_pending=True)
    assert ctx.executor.execute(ACTION_MEDIA_STOP)
    assert ctx.stops == [True]


def test_executor_leaves_the_meeting_timer_alone_when_no_schedule_is_visible():
    ctx = _executor(timer_visible=False)
    assert not ctx.executor.execute(ACTION_TIMER_START_NEXT)
    assert ctx.timer.started == []


def test_executor_scene_actions_step_and_take():
    ctx = _executor()
    assert ctx.executor.execute(scene_step_action(SCENE_NEXT, "program"))
    assert ctx.executor.execute(scene_step_action(SCENE_PREVIOUS, "projection"))
    assert ctx.executor.execute(scene_take_action("projection", "collection", "s2"))
    assert not ctx.executor.execute(scene_take_action("program", "collection", "deleted"))
    assert ctx.scenes.selected == [
        (BusId.VIRTUAL_CAMERA, "s1"),
        (BusId.MEDIA_WINDOWS, "s3"),
        (BusId.MEDIA_WINDOWS, "s2"),
    ]


def test_executor_never_resolves_an_unscoped_saved_scene_against_the_active_collection():
    ctx = _executor()

    assert not ctx.executor.execute("scene.take:program:s1")
    assert ctx.scenes.selected == []


def test_executor_does_not_take_same_scene_id_in_different_collection():
    ctx = _executor()
    action = scene_take_action("program", "collection", "s1")
    assert ctx.executor.execute(action)
    ctx.scenes.workspace.catalog.active_collection_id = "another-collection"
    assert not ctx.executor.execute(action)
    assert ctx.scenes.selected == [(BusId.VIRTUAL_CAMERA, "s1")]


def test_executor_swallows_action_failures():
    ctx = _executor()

    def boom(*_args):
        raise RuntimeError("engine offline")

    ctx.scenes.select_scene = boom
    assert ctx.executor.execute(scene_take_action("program", "collection", "s1")) is False


def test_gamepad_triggers_run_actions_unless_editor_captures(qt_object_owner):
    source = _Source([
        ControlShortcut("a", ACTION_MEDIA_TOGGLE, "gamepad:button:2"),
        ControlShortcut("dup", ACTION_MEDIA_STOP, "gamepad:button:2"),
        ControlShortcut("b", ACTION_MEDIA_STOP, "gamepad:up"),
    ])
    captured = []
    capturing = [False]

    def capture(trigger):
        if capturing[0]:
            captured.append(trigger)
        return capturing[0]

    executed = []
    controller = ControlShortcutController(
        source, executed.append, QWidget(), qt_object_owner,
        background_backend_factory=lambda _cb: None, capture_gamepad=capture,
        gamepad=_Gamepad(),
    )
    controller.refresh()
    assert controller.status == {"a": "controller", "dup": STATUS_DUPLICATE, "b": "controller"}
    controller.handle_gamepad("gamepad:button:2")
    controller.handle_gamepad("gamepad:up")
    controller.handle_gamepad("gamepad:button:9")
    assert executed == [ACTION_MEDIA_TOGGLE, ACTION_MEDIA_STOP]
    capturing[0] = True
    controller.handle_gamepad("gamepad:button:2")
    assert captured == ["gamepad:button:2"]
    assert len(executed) == 2
    controller.shutdown()


def test_gamepad_reader_only_runs_when_an_editor_or_binding_needs_it(qt_object_owner, request):
    source = _Source([], background=False)
    gamepad = _Gamepad()
    ctx = _controller(source, qt_object_owner, gamepad=gamepad)
    request.addfinalizer(ctx.controller.shutdown)
    ctx.controller.refresh()
    assert not gamepad.running

    ctx.controller.set_controller_editor_open(True)
    assert gamepad.running
    ctx.controller.set_controller_editor_open(False)
    assert not gamepad.running

    source._shortcuts = [ControlShortcut("pad", ACTION_MEDIA_STOP, "gamepad:up")]
    ctx.controller.refresh()
    assert gamepad.running
    source._shortcuts.clear()
    ctx.controller.refresh()
    assert not gamepad.running
