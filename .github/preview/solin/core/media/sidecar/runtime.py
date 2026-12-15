"""Process-local OBS lifetime and platform setup."""

import ctypes
import ctypes.util
import logging
import sys
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from importlib import import_module
from pathlib import Path
from typing import Any

from solin.core.media.paths import runtime_root

from .audio import ObsTaskDispatcher

MEDIA_SOURCE_ID = "solin_media_source"


def _configure_x11(ob: Any, lifetime: ExitStack) -> None:
    path = ctypes.util.find_library("X11")
    if not path:
        raise RuntimeError("X11 is required for OBS EGL")
    x11 = ctypes.CDLL(path)
    x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
    x11.XCloseDisplay.restype = ctypes.c_int
    display = x11.XOpenDisplay(None)
    if not display:
        raise RuntimeError("Cannot open the X11 display for OBS EGL")
    lifetime.callback(x11.XCloseDisplay, display)
    ob.set_nix_platform_display(display)
    ob.set_nix_platform(ob.NixPlatform.X11_EGL)


def _graphics_module(ob: Any) -> str | None:
    base = Path(ob.__file__).resolve().parent / "_libs"
    if sys.platform == "win32":
        return str(base / "windows/x86_64/libobs-d3d11.dll")
    if sys.platform.startswith("linux"):
        for name in ("libobs-opengl.so", "libobs-opengl.so.0"):
            module = base / "linux/x86_64" / name
            if module.is_file():
                return str(module)
    # On macOS the binding resolves the renderer from its loaded framework.
    return None


class Runtime:
    """The control thread owns this context and all native source lifetimes."""

    def __init__(self) -> None:
        root = runtime_root()
        if not (root / "pylibobs").is_dir():
            raise RuntimeError("Missing prepared media runtime")
        sys.path.insert(0, str(root))
        self.ob: Any = import_module("pylibobs")
        binding = import_module("pylibobs._ffi")
        self.ffi: Any = binding.ffi
        self.lib: Any = binding.get_lib()
        self.context = self.ob.OBSContext(locale="en-US")
        self._tasks = ObsTaskDispatcher() if sys.platform == "win32" else None
        self._lifetime = ExitStack()

    def start(self) -> None:
        with ExitStack() as stack:
            if sys.platform.startswith("linux"):
                _configure_x11(self.ob, stack)
            if self._tasks:
                stack.callback(self._tasks.close)
            stack.callback(self.context.shutdown)
            self.context.startup()
            if self._tasks:
                self._tasks.install(self.ffi, self.lib)
                stack.callback(self._tasks.quiesce)
            self.context.set_video(
                width=1920, height=1080, fps_num=30, graphics_module=_graphics_module(self.ob)
            )
            self.context.set_audio()
            self._load_playback_modules()
            sources = self.ob.enum_source_types()
            if MEDIA_SOURCE_ID not in sources:
                raise RuntimeError("The Solin media decoder is unavailable")
            if self._tasks and "wasapi_output_capture" not in sources:
                raise RuntimeError("Windows audio device notifications are unavailable")
            if self.ob.audio_monitoring_available():

                def select_default() -> bool:
                    return self.ob.set_audio_monitoring_device("Default", "default")

                if not (self._tasks.run(select_default) if self._tasks else select_default()):
                    logging.warning("Cannot select the default audio monitor")
            self._lifetime = stack.pop_all()

    def _load_playback_modules(self) -> None:
        # Opening every plugin also starts capture helpers and probes unrelated devices.
        modules = import_module("pylibobs._lib").get_bundled_modules()
        required = {"solin-media-source"}
        if self._tasks:
            required.add("win-wasapi")
        for name, binary, data in modules:
            if name not in required:
                continue
            module = self.ffi.new("obs_module_t **")
            result = self.lib.obs_open_module(
                module, Path(binary).as_posix().encode(), Path(data).as_posix().encode()
            )
            if result or module[0] == self.ffi.NULL or not self.lib.obs_init_module(module[0]):
                raise RuntimeError(f"Cannot initialize playback module {name}")
            required.remove(name)
        if required:
            raise RuntimeError(f"Missing playback modules: {sorted(required)}")
        self.lib.obs_post_load_modules()

    def monitor(self, source: Any) -> None:
        def enable() -> None:
            self.lib.obs_source_set_audio_mixers(source._ptr, 0)
            self.lib.obs_source_set_monitoring_enabled(source._ptr, True)

        if self._tasks:
            self._tasks.run(enable)
        else:
            enable()

    @contextmanager
    def graphics(self) -> Iterator[None]:
        self.lib.obs_enter_graphics()
        try:
            yield
        finally:
            self.lib.obs_leave_graphics()

    def close(self) -> None:
        self._lifetime.close()
