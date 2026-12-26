"""Inspect the actual Qt Quick device on its render thread before exercising shared textures."""

import ctypes
import sys
from dataclasses import dataclass

from PySide6.QtQuick import QQuickWindow


@dataclass(frozen=True, slots=True)
class GraphicsDevice:
    renderer: str
    device: str
    reason: str


def _missing_egl(extensions: set[str]) -> str:
    # Both ends of the Linux transport need the same EGL display capabilities.
    required = {
        "EGL_EXT_image_dma_buf_import",
        "EGL_ANDROID_native_fence_sync",
        "EGL_MESA_image_dma_buf_export",
        "EGL_KHR_gl_texture_2D_image",
    }
    missing = required - extensions
    return "Missing " + ", ".join(sorted(missing)) if missing else ""


def _egl_extensions() -> set[str]:
    egl = ctypes.CDLL("libEGL.so.1")
    egl.eglGetCurrentDisplay.restype = ctypes.c_void_p
    egl.eglQueryString.argtypes = [ctypes.c_void_p, ctypes.c_int]
    egl.eglQueryString.restype = ctypes.c_char_p
    display = egl.eglGetCurrentDisplay()
    extensions = egl.eglQueryString(display, 0x3055) if display else None  # EGL_EXTENSIONS
    if not extensions:
        raise RuntimeError("Cannot inspect the current Qt EGL display")
    return set(extensions.decode("ascii").split())


def _has_metal() -> bool:
    metal = ctypes.CDLL("/System/Library/Frameworks/Metal.framework/Metal")
    metal.MTLCreateSystemDefaultDevice.restype = ctypes.c_void_p
    device = metal.MTLCreateSystemDefaultDevice()
    if not device:
        return False
    objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
    objc.objc_release.argtypes = [ctypes.c_void_p]
    objc.objc_release.restype = None
    objc.objc_release(device)
    return True


def _unsupported(platform: str, api: str, vendor: int, device: int) -> str:
    expected = {"darwin": "Metal", "linux": "OpenGL", "win32": "Direct3D11"}[platform]
    if platform == "darwin" and api == "OpenGL" and not _has_metal():
        return "No Metal device available"
    if api != expected:
        raise RuntimeError(f"Expected Qt Quick {expected}, got {api}")
    if platform == "win32" and (vendor, device) == (0x1414, 0x008C):
        return "Microsoft Basic Render Driver (WARP), no hardware adapter"
    return ""


def inspect_device(window: QQuickWindow) -> GraphicsDevice:
    api = window.rendererInterface().graphicsApi().name
    rhi = window.rhi()
    if not rhi:
        raise RuntimeError(f"Qt Quick {api} has no rendering device")
    info = rhi.driverInfo()
    name = bytes(info.deviceName.data()).decode("utf-8", errors="replace").strip()
    reason = _unsupported(sys.platform, api, info.vendorId, info.deviceId)
    if sys.platform == "linux":
        reason = _missing_egl(_egl_extensions())
    return GraphicsDevice(api, name or f"{info.vendorId:04x}:{info.deviceId:04x}", reason)
