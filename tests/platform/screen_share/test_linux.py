"""X11 process, focus and hit-test safety using a simulated display."""

import ctypes
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from solin.platform import screen_share as share
from solin.platform.screen_share import _interaction, _x11, linux
from solin.platform.screen_share._contract import Chord, Window


@pytest.fixture
def x11(monkeypatch: pytest.MonkeyPatch) -> Mock:
    monkeypatch.setattr(share, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
    monkeypatch.setenv("DISPLAY", ":99")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(linux.shutil, "which", lambda _: "/mock/xdotool")
    run = Mock()
    monkeypatch.setattr(linux.subprocess, "run", run)
    monkeypatch.setattr(linux, "_linux_zoom_processes", lambda: {42})
    return run


def test_only_x11_with_xdotool_is_supported(monkeypatch: pytest.MonkeyPatch, x11: Mock) -> None:
    assert share.supported()
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    assert not share.supported()
    assert not share.stop_share("Alt+S")
    assert share.cursor_position() is None
    monkeypatch.delenv("XDG_SESSION_TYPE")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    assert not share.supported()
    monkeypatch.delenv("WAYLAND_DISPLAY")
    monkeypatch.delenv("DISPLAY")
    assert not share.supported()
    monkeypatch.setenv("DISPLAY", ":99")
    monkeypatch.setattr(linux.shutil, "which", lambda _: None)
    assert not share.supported()
    x11.assert_not_called()


def test_matches_only_exact_zoom_executables(tmp_path: Path) -> None:
    for pid, executable in enumerate(("zoom", "zoom-helper", "zoom.real"), 1):
        path = tmp_path / str(pid)
        path.mkdir()
        (path / "comm").write_text("launcher")
        (path / "cmdline").write_bytes(f"/opt/zoom/{executable}\0".encode())
    assert linux._linux_zoom_processes(tmp_path) == {1, 3}


@pytest.mark.parametrize("outcome", ["ok", "lost", "reused", "failed"])
def test_focus_and_pid_verified_before_dispatch_and_restore(x11: Mock, outcome: str) -> None:
    active = 10
    dispatched: list[str] = []
    activated: list[int] = []

    def run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        nonlocal active
        _, action, *params = args
        code = 0
        output = ""
        if action == "search":
            output = "100\n200\n300"
        elif action == "getwindowpid":
            pid = {10: 7, 100: 42, 200: 42, 300: 99}[int(params[0])]
            output = str(99 if outcome == "reused" and dispatched and params[0] == "10" else pid)
        elif action == "getwindowgeometry":
            output = "X=0\nY=0\nHEIGHT=700\nWIDTH=" + ("800" if params[-1] == "200" else "200")
        elif action == "getactivewindow":
            output = str(active)
        elif action == "windowactivate":
            active = int(params[-1])
            activated.append(active)
            if outcome == "lost":
                active = 300
        elif action == "key":
            dispatched.extend(params)
            code = int(outcome == "failed")
        else:
            raise AssertionError(args)
        return subprocess.CompletedProcess(args, code, output)

    x11.side_effect = run
    assert share.stop_share("Alt+S") is (outcome in {"ok", "reused"})
    assert activated == ([200] if outcome == "reused" else [200, 10])
    assert dispatched == ([] if outcome == "lost" else ["--clearmodifiers", "alt+S"])


def test_lost_focus_just_before_hotkey_suppresses_dispatch(
    monkeypatch: pytest.MonkeyPatch, x11: Mock
) -> None:
    desktop = linux.Linux()
    monkeypatch.setattr(desktop, "windows", lambda: {1: Window(1, 42, 0, 0, 800, 600)})
    active = (1, 42)
    monkeypatch.setattr(desktop, "_active", lambda: active)
    with desktop.session():
        active = (1, 77)
        assert not desktop.send(Chord(("alt",), "S"))
    x11.assert_not_called()


@pytest.mark.parametrize("moved", [False, True])
def test_x11_click_uses_one_repeat_and_restores_pointer(x11: Mock, moved: bool) -> None:
    def result(output: str = "") -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess([], 0, output)

    x11.side_effect = [
        result("X=20\nY=30"),
        result(),
        result("X=300\nY=250" if not moved else "X=90\nY=30"),
        result(),
        result(),
    ]
    assert linux.Linux().double_click((300, 250)) is not moved
    commands = [item.args[0][1:] for item in x11.call_args_list]
    clicks = [cmd for cmd in commands if cmd[0] == "click"]
    assert clicks == (
        [] if moved else [["click", "--clearmodifiers", "--repeat", "2", "--delay", "120", "1"]]
    )
    assert commands[-1] == ["mousemove", "20", "30"]


class _X11Probe:
    def __init__(
        self,
        *,
        point_child: int,
        parents: dict[int, int],
        protocol_error: bool = False,
    ):
        self.point_child = point_child
        self.parents = parents
        self.protocol_error = protocol_error
        self.closed: list[int] = []
        self.error_handler: ctypes.c_void_p | None = None

    def XOpenDisplay(self, _name):
        return 10

    def XDefaultRootWindow(self, _display):
        return 1

    def XTranslateCoordinates(
        self,
        _display,
        _source,
        _destination,
        _x,
        _y,
        translated_x,
        translated_y,
        child,
    ):
        translated_x._obj.value = 0
        translated_y._obj.value = 0
        child._obj.value = self.point_child
        return 1

    def XQueryTree(
        self,
        _display,
        window_id,
        root,
        parent,
        _children,
        child_count,
    ):
        root._obj.value = 1
        parent._obj.value = self.parents[int(window_id)]
        child_count._obj.value = 0
        return 1

    def XSetErrorHandler(self, handler):
        previous = self.error_handler
        self.error_handler = handler
        return previous

    def XSync(self, display, _discard):
        if self.protocol_error and self.error_handler is not None and self.error_handler.value:
            handler_type = ctypes.CFUNCTYPE(
                ctypes.c_int,
                ctypes.c_void_p,
                ctypes.c_void_p,
            )
            handler_type(self.error_handler.value)(display, None)
        return 0

    def XFree(self, _pointer):
        return 0

    def XCloseDisplay(self, display):
        self.closed.append(display)
        return 0


@pytest.mark.parametrize(
    ("child", "error", "expected"), [(400, False, True), (500, False, False), (400, True, None)]
)
def test_x11_hit_testing_restores_handler_and_closes_display(
    monkeypatch: pytest.MonkeyPatch, x11: Mock, child: int, error: bool, expected: bool | None
) -> None:
    probe = _X11Probe(point_child=child, parents={200: 400, 400: 1}, protocol_error=error)
    monkeypatch.setattr(_x11, "_load_x11", lambda: probe)
    assert _x11.point_is_owned_by_window(200, 300, 250) is expected
    assert probe.closed == [10] and probe.error_handler is None


@pytest.mark.parametrize("phase", ["focus", "move"])
def test_cancellation_during_blocking_native_preflight(
    monkeypatch: pytest.MonkeyPatch, x11: Mock, phase: str
) -> None:
    desktop = linux.Linux()
    monkeypatch.setattr(share, "_desktop", lambda: desktop)
    monkeypatch.setattr(share, "USE_ZOOM_WINDOW_DETECTION_BEFORE_CLICK", False)

    monkeypatch.setattr(_interaction, "_INTERACTION_DELAY", 0)
    cancelled = False
    snapshot_count = 0

    def windows() -> dict[int, Window]:
        nonlocal snapshot_count
        snapshot_count += 1
        return {1: Window(1, 42, 0, 0, 800, 600)}

    def active() -> tuple[int, int]:
        nonlocal cancelled
        if snapshot_count >= 2 and phase == "focus":
            cancelled = True
        return 1, 42

    monkeypatch.setattr(desktop, "windows", windows)
    monkeypatch.setattr(desktop, "_active", active)

    def run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        nonlocal cancelled
        if args[1] == "mousemove":
            cancelled = True
        position = "X=300\nY=250" if cancelled else "X=1\nY=1"
        return subprocess.CompletedProcess(args, 0, position)

    x11.side_effect = run
    ok = share.start_share("Alt+S", 300, 250, movement_warning=lambda: None, cancelled=lambda: cancelled)
    commands = [item.args[0][1] for item in x11.call_args_list]
    assert cancelled and not ok
    assert ("key" if phase == "focus" else "click") not in commands
