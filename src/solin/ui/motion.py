"""Desktop preference for reduced motion."""

from __future__ import annotations

from functools import cache
import sys

from PySide6.QtWidgets import QApplication, QStyle


_SPI_GETCLIENTAREAANIMATION = 0x1042


@cache
def _windows_system_parameters_info():
    if sys.platform != "win32":
        raise OSError("Windows motion preference API is unavailable on this platform")
    import ctypes
    from ctypes import wintypes as wt

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    func = user32.SystemParametersInfoW
    func.argtypes = (wt.UINT, wt.UINT, ctypes.c_void_p, wt.UINT)
    func.restype = wt.BOOL
    return func


def prefers_reduced_motion() -> bool:
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes as wt

        try:
            animations = wt.BOOL()
            if _windows_system_parameters_info()(
                _SPI_GETCLIENTAREAANIMATION, 0, ctypes.byref(animations), 0
            ):
                return not bool(animations.value)
        except (AttributeError, OSError):
            pass
    elif sys.platform == "darwin":
        from importlib import import_module

        try:
            workspace = import_module("AppKit").NSWorkspace.sharedWorkspace()
            return bool(workspace.accessibilityDisplayShouldReduceMotion())
        except (ImportError, AttributeError):
            pass

    if isinstance(QApplication.instance(), QApplication):
        return QApplication.style().styleHint(QStyle.StyleHint.SH_Widget_Animation_Duration) <= 0
    return True
