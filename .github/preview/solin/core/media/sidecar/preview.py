"""Render the borrowed scene into a reusable OBS target. No pixels cross Python."""

import ctypes
import logging
import sys
from collections.abc import Callable
from importlib import import_module
from typing import Any

from ..paths import runtime_root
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
            raise RuntimeError("Cannot connect preview surface")

    def publish(self, texture: int) -> bool:
        return self._publish(self._handle, self.texture(texture))

    def close(self) -> None:
        self._destroy(self._handle)


class Preview:
    def __init__(self, runtime: Runtime, resolve: Callable[[int, int], Any], on_error: Callable[[str], None]):
        self._runtime = runtime
        self._resolve = resolve
        self._on_error = on_error
        self._publisher: _Publisher | None = None
        self._callback = None
        self._target = runtime.ffi.NULL
        self._black = runtime.ffi.new("struct vec4 *", {"w": 1.0})
        self._failed = False
        self._size = (0, 0)

    def bind(self, endpoint: str, width: int, height: int) -> None:
        self.close()
        if not endpoint:
            return
        self._failed = False
        self._size = width, height
        try:
            with self._runtime.graphics():
                self._publisher = _Publisher(endpoint, width, height)
                self._target = self._runtime.lib.gs_texrender_create(_TARGET_FORMAT, 0)
                if not self._target:
                    raise RuntimeError("Cannot allocate preview texture")
            self._callback = self._runtime.ob.add_main_render_callback(self._render)
        except (OSError, ValueError, RuntimeError, AttributeError):
            _LOG.exception("Cannot bind preview")
            self.close()
            self._on_error("surface_unavailable")

    def _render(self, _cx: int, _cy: int) -> None:
        # OBS already holds its graphics lock. Graph publication uses the same lock.
        if self._failed or self._publisher is None:
            return
        try:
            w, h = self._size
            source = self._resolve(w, h)
            if source is None:
                return
            lib, target = self._runtime.lib, self._target
            lib.gs_texrender_reset(target)
            if not lib.gs_texrender_begin(target, w, h):
                raise RuntimeError("Cannot render preview")
            try:
                lib.gs_clear(_COLOR, self._black, 0, 0)
                lib.gs_ortho(0, w, 0, h, -100, 100)
                lib.gs_blend_state_push()
                try:
                    lib.gs_reset_blend_state()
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
                self._on_error("surface_disconnected")
        except Exception:  # noqa: BLE001 - never propagate through the native callback
            self._failed = True
            _LOG.exception("Preview presentation failed")
            self._on_error("surface_disconnected")

    def close(self) -> None:
        if self._callback is not None:
            self._runtime.ob.remove_main_render_callback(self._callback)
            self._callback = None
        if self._publisher:
            with self._runtime.graphics():
                if self._target:
                    self._runtime.lib.gs_texrender_destroy(self._target)
                    self._target = self._runtime.ffi.NULL
                self._publisher.close()
                self._publisher = None
