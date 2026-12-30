"""Process-local OBS lifetime and platform setup."""

import ctypes
import ctypes.util
import logging
import os
import sys
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from functools import cached_property
from importlib import import_module
from pathlib import Path
from typing import Any

from solin.core.cameras.frames import Observers
from solin.core.media.paths import runtime_root

from .audio import ObsTaskDispatcher
from .image_filters import COLOR, PASSTHROUGH, SHARPEN

CANVAS = (1920, 1080)
# Displays refresh at 60 Hz. A slower canvas repeats film and PAL frames unevenly.
CANVAS_FPS = 60
# Encoders and camera consumers take a fraction of the canvas rate.
OUTPUT_FPS = 30
OUTPUT_DIVISOR = CANVAS_FPS // OUTPUT_FPS
MEDIA_SOURCE_ID = "solin_media_source"


@contextmanager
def presentation_input(runtime: "Runtime", kind: str, name: str, settings: dict) -> Iterator[Any]:
    """Release the producer reference without removing the source from outgoing OBS scenes.

    The binding's owned Source.release() calls obs_source_remove before unref.
    A transition still needs the previous texture, so take a private native ref
    here and give the transport only a borrowed wrapper.
    """
    with ExitStack() as stack:
        data = runtime.ob.OBSData(settings)
        stack.callback(data.release)
        ptr = runtime.lib.obs_source_create_private(kind.encode(), name.encode(), data._ptr)
    if ptr == runtime.ffi.NULL:
        raise RuntimeError("Cannot create presentation source")
    try:
        yield runtime.ob.Source.borrow(ptr)
    finally:
        runtime.lib.obs_source_release(ptr)


def hardware_decode() -> bool:
    return os.getenv("SOLIN_MEDIA_HW_DECODE", "1").strip().lower() not in {"0", "no", "false", "off"}


def hardware_encode() -> bool:
    return os.getenv("SOLIN_RECORD_HW_ENCODE", "1").strip().lower() not in {"0", "no", "false", "off"}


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


def load_modules(ffi: Any, lib: Any, required: set[str], optional: set[str]) -> None:
    """Load only selected plugins. Optional failures leave playback usable."""
    missing = required.copy()
    for name, binary, data in import_module("pylibobs._lib").get_bundled_modules():
        if name not in missing and name not in optional:
            continue
        try:
            module = ffi.new("obs_module_t **")
            result = lib.obs_open_module(
                module, Path(binary).as_posix().encode(), Path(data).as_posix().encode()
            )
            if result or module[0] == ffi.NULL or not lib.obs_init_module(module[0]):
                raise RuntimeError(f"Cannot initialize module {name}")
        except (OSError, RuntimeError):
            if name in required:
                raise
            logging.warning("Optional OBS module %s unavailable", name)
        missing.discard(name)
    if missing:
        raise RuntimeError(f"Missing required modules: {sorted(missing)}")
    lib.obs_post_load_modules()


class Runtime:
    """The control thread owns this context and drains source workers before shutdown."""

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
                width=CANVAS[0],
                height=CANVAS[1],
                fps_num=CANVAS_FPS,
                output_format=self.ob.VideoFormat.NV12,
                colorspace=self.ob.ColorSpace.CS709,
                range=self.ob.VideoRange.PARTIAL,
                graphics_module=_graphics_module(self.ob),
            )
            self.context.set_audio(samples_per_sec=48000)
            self._load_modules()
            sources = self.ob.enum_source_types()
            self.image_adjustments_available = {COLOR, SHARPEN, PASSTHROUGH}.issubset(sources)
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

    def _load_modules(self) -> None:
        # Opening every plugin also starts capture helpers and probes unrelated devices.
        required = {"solin-media-source", "obs-ffmpeg", "image-source", "obs-transitions"}
        if self._tasks:
            required.add("win-wasapi")
        # Register encoders and filters before starting recording and meeting workers.
        optional = {"win-dshow", "mac-avcapture", "linux-v4l2", "obs-outputs", "obs-x264", "obs-filters"}
        optional.update({"mac-capture", "solin-recording-audio", "linux-pulseaudio", "linux-alsa"})
        if hardware_encode():
            optional.update({"obs-nvenc", "obs-qsv11"})
        load_modules(self.ffi, self.lib, required, optional)

    @cached_property
    def camera_observers(self) -> Observers:
        # Native filter callbacks must stay pinned through context shutdown.
        return Observers(self)

    def monitor(self, source: Any, *, enabled: bool = True) -> None:
        def configure() -> None:
            self.lib.obs_source_set_audio_mixers(source._ptr, 0)
            self.lib.obs_source_set_monitoring_enabled(source._ptr, enabled)

        if self._tasks:
            self._tasks.run(configure)
        else:
            configure()

    def limit_frame_rate(self, encoder: Any) -> None:
        """Encode at the output rate. Call before the encoder is initialized."""
        if not self.lib.obs_encoder_set_frame_rate_divisor(encoder._ptr, OUTPUT_DIVISOR):
            raise RuntimeError("Encoder rejected the output frame rate")

    @contextmanager
    def graphics(self) -> Iterator[None]:
        self.lib.obs_enter_graphics()
        try:
            yield
        finally:
            self.lib.obs_leave_graphics()

    def close(self) -> None:
        self._lifetime.close()
