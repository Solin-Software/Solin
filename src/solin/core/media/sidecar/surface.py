"""Render the borrowed scene into a reusable OBS target. No pixels cross Python."""

import ctypes
import logging
import sys
from collections.abc import Callable
from contextlib import ExitStack
from importlib import import_module

from ..paths import runtime_root
from .graph import Graph
from .runtime import Runtime

_LOG = logging.getLogger(__name__)
# Qt's D3D11 native texture wrapper creates an RGBA8 shader resource view.
_TARGET_FORMAT = 3 if sys.platform == "win32" else 5
_COLOR = 1


class _Publisher:
    def __init__(self, endpoint: str, width: int, height: int):
        suffix = {"win32": ".dll", "darwin": ".dylib"}.get(sys.platform, ".so")
        native = ctypes.CDLL(str(runtime_root() / ("solin-producer" + suffix)))
        ptr = ctypes.c_void_p
        native.solin_create.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_int]
        native.solin_create.restype = ptr
        native.solin_publish.argtypes = [ptr, ptr]
        native.solin_publish.restype = ctypes.c_bool
        native.solin_destroy.argtypes = [ptr]
        native.solin_destroy.restype = None
        obs = ctypes.CDLL(import_module("pylibobs._lib").find_libobs())
        self.texture = obs.gs_texture_get_obj
        self.texture.argtypes = [ptr]
        self.texture.restype = ptr
        self._publish = native.solin_publish
        self._destroy = native.solin_destroy
        self._handle = native.solin_create(endpoint.encode(), width, height)
        if not self._handle:
            raise RuntimeError("Cannot connect GPU surface")

    def publish(self, texture: int) -> bool:
        return self._publish(self._handle, self.texture(texture))

    def close(self) -> None:
        self._destroy(self._handle)


class Surface:
    def __init__(
        self,
        runtime: Runtime,
        graph: Graph,
        endpoint: str,
        width: int,
        height: int,
        on_error: Callable[[str], None],
        *,
        audience: bool = False,
        editor: bool = False,
        awaiting_scene: bool = False,
        feed: str = "",
    ):
        if (
            not isinstance(endpoint, str)
            or not endpoint
            or any(type(value) is not int or not 0 < value <= 3840 for value in (width, height))
        ):
            raise ValueError("Invalid surface")
        self._runtime = runtime
        self._program = graph if audience or editor or feed else None
        self._last_static: object | None = None
        self._target = runtime.ffi.NULL
        self._black = runtime.ffi.new("struct vec4 *", {"w": 1.0})
        self._failed = False
        with ExitStack() as stack:
            self._view = graph.add(
                width,
                height,
                on_error,
                audience=audience,
                editor=editor,
                awaiting_scene=awaiting_scene,
                feed=feed,
            )
            stack.callback(graph.remove, self._view)
            if feed:
                # A fresh endpoint is already blank. Do not signal frameReady for a placeholder.
                self._last_static = self._view
            with runtime.graphics():
                self._publisher = _Publisher(endpoint, width, height)
                stack.callback(self._release)
                self._target = runtime.lib.gs_texrender_create(_TARGET_FORMAT, 0)
                if not self._target:
                    raise RuntimeError("Cannot allocate surface texture")
            handle = runtime.ob.add_main_render_callback(self._render)
            stack.callback(runtime.ob.remove_main_render_callback, handle)
            self._lifetime = stack.pop_all()

    def _release(self) -> None:
        with self._runtime.graphics():
            if self._target:
                self._runtime.lib.gs_texrender_destroy(self._target)
            self._publisher.close()

    def _render(self, _cx: int, _cy: int) -> None:
        # OBS already holds its graphics lock. Graph publication uses the same lock.
        if self._failed:
            return
        try:
            w, h = self._view.size
            source, static = (
                self._program.program_frame(self._view) if self._program else (self._view.source, None)
            )
            if static:
                if self._last_static is static:
                    return
                self._last_static = static
            elif source is None:
                # Preserve the last frame during a seek or while the next input opens.
                return
            else:
                self._last_static = None
            lib, target = self._runtime.lib, self._target
            lib.gs_texrender_reset(target)
            if not lib.gs_texrender_begin(target, w, h):
                raise RuntimeError("Cannot render surface")
            try:
                lib.gs_clear(_COLOR, self._black, 0, 0)
                lib.gs_ortho(0, w, 0, h, -100, 100)
                lib.gs_blend_state_push()
                try:
                    lib.gs_reset_blend_state()
                    if source is not None:
                        lib.obs_source_video_render(source._ptr)
                finally:
                    lib.gs_blend_state_pop()
            finally:
                lib.gs_texrender_end(target)
            address = int(self._runtime.ffi.cast("uintptr_t", lib.gs_texrender_get_texture(target)))
            if not self._publisher.publish(address):
                # The receiver may already be gone while a detach command is in flight.
                # The control thread checks the binding before reporting the disconnect.
                self._failed = True
                self._view.on_error("surface_disconnected")
        except Exception:  # noqa: BLE001 - never propagate through the native callback
            self._failed = True
            _LOG.exception("Surface presentation failed")
            self._view.on_error("surface_disconnected")

    def close(self) -> None:
        self._lifetime.close()
