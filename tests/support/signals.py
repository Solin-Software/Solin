"""Signal-driven waits with a single deadline and deterministic Qt teardown."""

from collections.abc import Callable

from PySide6.QtCore import QEventLoop, Qt, QTimer, SignalInstance

from tests.support.qt import dispose


def wait_until(
    signal: SignalInstance,
    ready: Callable[[], bool] | None,
    *,
    timeout_ms: int = 5000,
    queued: bool = False,
) -> bool:
    """Wait for a condition or, without a predicate, the next notification."""
    # Let Python workers acquire the GIL while Qt dispatches their results.
    loop = QEventLoop()
    try:
        timeout = QTimer(loop, singleShot=True, interval=timeout_ms)
        timeout.timeout.connect(loop.quit)
        connection = Qt.ConnectionType.QueuedConnection if queued else Qt.ConnectionType.AutoConnection
        signal.connect(loop.quit, connection)
        timeout.start()
        while timeout.isActive():
            if ready is not None and ready():
                return True
            loop.exec()
            if ready is None:
                return timeout.isActive()
        return False
    finally:
        # The loop is the receiver and owns the deadline, even if a predicate raises.
        dispose(loop)


def wait_for_signal(signal: SignalInstance) -> None:
    if not wait_until(signal, None):
        raise AssertionError("Timed out waiting for notification")
