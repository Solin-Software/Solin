from types import SimpleNamespace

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


def _controller(source, qt_object_owner, *, taken=()):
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
        hotkey_for_sequence=lambda sequence: (0, hash(sequence) & 0xFF) if sequence else None,
    )
    return SimpleNamespace(controller=controller, host=host, executed=executed, backends=backends)


def test_background_hotkeys_register_and_trigger_actions(qt_object_owner):
    source = _Source([
        ControlShortcut("a", ACTION_MEDIA_TOGGLE, "F13"),
        ControlShortcut("b", ACTION_MEDIA_STOP, "F14"),
        ControlShortcut("off", ACTION_MEDIA_NEXT, "F15", enabled=False),
    ])
    ctx = _controller(source, qt_object_owner)
    statuses = []
    ctx.controller.status_changed.connect(statuses.append)
    ctx.controller.refresh()
    assert statuses[-1] == {"a": STATUS_BACKGROUND, "b": STATUS_BACKGROUND}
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
    ctx = _controller(source, qt_object_owner, taken={(0, hash("F13") & 0xFF)})
    ctx.controller.refresh()
    assert ctx.controller.status == {"a": STATUS_CONFLICT}
    assert len(ctx.controller._local) == 1
    ctx.controller._local[0].activated.emit()
    assert ctx.executed == [ACTION_MEDIA_TOGGLE]
    ctx.controller.shutdown()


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
        self.queue = SimpleNamespace(index=2)

    def toggle(self):
        self.calls.append("toggle")

    def can_navigate(self, offset):
        return offset > 0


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
        self.document = SimpleNamespace(scenes=(
            SimpleNamespace(id="s1"), SimpleNamespace(id="s2"), SimpleNamespace(id="s3"),
        ))
        self.desired = {BusId.VIRTUAL_CAMERA: "s3", BusId.MEDIA_WINDOWS: ""}
        self.selected = []

    def desired_scene(self, bus):
        return self.desired[bus]

    def select_scene(self, bus, scene_id):
        self.selected.append((bus, scene_id))


def _executor(state_type="video", windows=()):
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
        projection_stop=SimpleNamespace(stop_projection=lambda: stops.append(True)),
        projection_screens=SimpleNamespace(on_monitor_all=monitors.append),
        timer_operations=timer,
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
    assert ctx.navigated == [3]
    assert not ctx.executor.execute("media.previous")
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


def test_executor_scene_actions_step_and_take():
    ctx = _executor()
    assert ctx.executor.execute(scene_step_action(SCENE_NEXT, "program"))
    assert ctx.executor.execute(scene_step_action(SCENE_PREVIOUS, "projection"))
    assert ctx.executor.execute(scene_take_action("projection", "s2"))
    assert not ctx.executor.execute(scene_take_action("program", "deleted"))
    assert ctx.scenes.selected == [
        (BusId.VIRTUAL_CAMERA, "s1"),
        (BusId.MEDIA_WINDOWS, "s3"),
        (BusId.MEDIA_WINDOWS, "s2"),
    ]


def test_executor_swallows_action_failures():
    ctx = _executor()

    def boom(*_args):
        raise RuntimeError("engine offline")

    ctx.scenes.select_scene = boom
    assert ctx.executor.execute(scene_take_action("program", "s1")) is False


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
