"""Linux/X11 Zoom focus, verified window discovery and XTest dispatch."""

import logging
import os
import shutil
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from ._contract import CLICK_INTERVAL_MS, Cancelled, Chord, Point, Window, never_cancelled
from ._x11 import point_is_owned_by_window

log = logging.getLogger(__name__)

_ZOOM_EXECUTABLE_NAMES = frozenset({"zoom", "zoom.real"})
_XDOTOOL_KEYS = {
    "ctrl": "ctrl",
    "shift": "shift",
    "alt": "alt",
    "meta": "super",
}

_LINUX_KEY_NAMES = {
    "return": "Return",
    "enter": "Return",
    "escape": "Escape",
    "esc": "Escape",
    "space": "space",
    "tab": "Tab",
    "backspace": "BackSpace",
    "delete": "Delete",
    "del": "Delete",
    "insert": "Insert",
    "ins": "Insert",
    "pageup": "Page_Up",
    "pgup": "Page_Up",
    "pagedown": "Page_Down",
    "pgdown": "Page_Down",
    "left": "Left",
    "right": "Right",
    "up": "Up",
    "down": "Down",
    "home": "Home",
    "end": "End",
    "plus": "plus",
    "minus": "minus",
    ",": "comma",
    "-": "minus",
    ".": "period",
    "/": "slash",
    "\\": "backslash",
}


_LINUX_KEY_NAMES.update({f"f{i}": f"F{i}" for i in range(1, 36)})


def key_sequence(chord: Chord) -> str | None:
    key = _LINUX_KEY_NAMES.get(chord.name)
    if key is None:
        if len(chord.key) != 1:
            return None
        key = chord.key
    return "+".join([*(_XDOTOOL_KEYS[m] for m in chord.modifiers), key])


def _linux_zoom_processes(proc_root: Path = Path("/proc")) -> set[int]:
    processes: set[int] = set()
    if not proc_root.is_dir():
        raise OSError("Process information unavailable")

    for proc_dir in proc_root.iterdir():
        if not proc_dir.name.isdigit():
            continue
        try:
            comm = (proc_dir / "comm").read_text(encoding="utf-8", errors="ignore").strip()
            argv0 = os.fsdecode((proc_dir / "cmdline").read_bytes().partition(b"\0")[0])
        except OSError:
            continue

        executable_names = {
            Path(value).name.casefold() for value in (comm, argv0, _process_executable(proc_dir)) if value
        }
        if executable_names.isdisjoint(_ZOOM_EXECUTABLE_NAMES):
            continue
        processes.add(int(proc_dir.name))

    return processes


def _process_executable(proc_dir: Path) -> str:
    try:
        return os.readlink(proc_dir / "exe")
    except OSError:
        return ""


def _values(output: str) -> dict[str, int]:
    return {
        name: int(value)
        for line in output.splitlines()
        for name, sep, value in [line.partition("=")]
        if sep and name in {"X", "Y", "WIDTH", "HEIGHT"}
    }


class Linux:
    def __init__(self) -> None:
        path = shutil.which("xdotool")
        if not path:
            raise FileNotFoundError("xdotool")
        self._path = path
        self._focus: tuple[int, int] | None = None

    def _run(self, *args: str, timeout: float = 1.0, search: bool = False) -> str:
        result = subprocess.run(
            [self._path, *args], capture_output=True, text=True, check=False, timeout=timeout
        )
        if not (search and result.returncode == 1):
            result.check_returncode()
        return result.stdout.strip()

    def cursor(self) -> Point | None:
        try:
            values = _values(self._run("getmouselocation", "--shell"))
            return values["X"], values["Y"]
        except (OSError, subprocess.SubprocessError, KeyError, ValueError):
            return None

    def _pid(self, handle: int) -> int:
        return int(self._run("getwindowpid", str(handle)))

    def windows(self) -> dict[int, Window]:
        windows: dict[int, Window] = {}
        for pid in _linux_zoom_processes():
            matches = self._run("search", "--onlyvisible", "--pid", str(pid), search=True)
            for line in matches.splitlines():
                handle = int(line)
                if handle <= 0 or self._pid(handle) != pid:
                    continue
                data = _values(self._run("getwindowgeometry", "--shell", str(handle)))
                if data["WIDTH"] > 0 and data["HEIGHT"] > 0:
                    windows[handle] = Window(handle, pid, data["X"], data["Y"], data["WIDTH"], data["HEIGHT"])
        return windows

    def owns(self, window: Window, point: Point) -> bool | None:
        return point_is_owned_by_window(window.handle, *point)

    def _active(self) -> tuple[int, int] | None:
        try:
            handle = int(self._run("getactivewindow"))
            pid = self._pid(handle)
            if handle > 0 and pid > 0:
                return handle, pid
        except (OSError, subprocess.SubprocessError, ValueError):
            log.debug("Cannot identify active X11 window", exc_info=True)
        return None

    def _activate(self, handle: int) -> None:
        self._run("windowactivate", "--sync", str(handle), timeout=3.0)

    @contextmanager
    def session(self) -> Iterator[None]:
        windows = self.windows()
        if not windows:
            raise OSError("No visible Zoom window")
        previous = self._active()
        current = windows.get(previous[0]) if previous else None
        if previous and current and current.pid == previous[1]:
            activate = False
            self._focus = previous
            previous = None
        else:
            activate = True
            target = max(windows.values(), key=lambda w: (w.area, w.width, w.height))
            self._focus = (target.handle, target.pid)
        try:
            if activate:
                self._activate(self._focus[0])
                if self._active() != self._focus:
                    raise OSError("Zoom did not receive keyboard focus")
            yield
        finally:
            self._focus = None
            if previous:
                try:
                    if self._pid(previous[0]) == previous[1]:
                        self._activate(previous[0])
                except (OSError, subprocess.SubprocessError, ValueError):
                    log.debug("Cannot restore prior X11 window", exc_info=True)

    def send(self, chord: Chord, cancelled: Cancelled = never_cancelled) -> bool:
        keys = key_sequence(chord)
        if not keys or self._focus is None or self._active() != self._focus or cancelled():
            return False
        self._run("key", "--clearmodifiers", keys)
        return True

    def double_click(self, point: Point, cancelled: Cancelled = never_cancelled) -> bool:
        saved = self.cursor()
        if saved is None or cancelled():
            return False
        try:
            if saved != point:
                self._run("mousemove", "--sync", str(point[0]), str(point[1]), timeout=2)
            if self.cursor() != point or cancelled():
                return False
            self._run(
                "click",
                "--clearmodifiers",
                "--repeat",
                "2",
                "--delay",
                str(CLICK_INTERVAL_MS),
                "1",
                timeout=2,
            )
            return True
        finally:
            try:
                self._run("mousemove", str(saved[0]), str(saved[1]))
            except (OSError, subprocess.SubprocessError):
                log.debug("Cannot restore X11 cursor", exc_info=True)
