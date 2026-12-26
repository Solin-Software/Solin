"""Request OS capture permission in the GUI process before starting a sidecar input."""

import sys
from collections.abc import Callable

from PySide6.QtCore import QCoreApplication, QMicrophonePermission, QObject, QPermission, Qt


def request(owner: QObject, completed: Callable[[QPermission], None]) -> Qt.PermissionStatus:
    """Return the immediate decision. Only Undetermined carries a subsequent callback."""
    if sys.platform != "darwin":
        return Qt.PermissionStatus.Granted
    app = QCoreApplication.instance()
    if not app:
        return Qt.PermissionStatus.Denied
    permission = QMicrophonePermission()
    status = app.checkPermission(permission)
    if status == Qt.PermissionStatus.Undetermined:
        try:
            app.requestPermission(permission, owner, completed)
        except (TypeError, RuntimeError):
            return Qt.PermissionStatus.Denied
    return status
