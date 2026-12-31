"""User-initiated screen recording authorization in the macOS GUI process."""

from importlib import import_module

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices


def request_macos_screen_access() -> bool:
    """Request access or open the privacy pane when macOS cannot grant it here."""
    try:
        quartz = import_module("Quartz")
        granted = quartz.CGRequestScreenCaptureAccess()
    except Exception:  # noqa: BLE001 - PyObjC can raise native exceptions across the bridge
        granted = False
    if not granted:
        QDesktopServices.openUrl(
            QUrl("x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture")
        )
    return bool(granted)
