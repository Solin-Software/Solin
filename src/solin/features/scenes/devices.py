"""One bounded topology subscription per active scene workspace."""

from logging import getLogger
from threading import Event, Lock

from PySide6.QtCore import QObject, QTimer, Signal

from solin.core.cameras.notifications import Subscription, subscribe
from solin.core.tasks import Tasks


class DeviceWatch(QObject):
    changed = Signal()
    _arrived = Signal()

    def __init__(self, tasks: Tasks, parent: QObject):
        super().__init__(parent)
        self._tasks = tasks
        self._subscription: Subscription | None = None
        self._lock = Lock()
        self._done = False
        self._started = False
        self._delay = QTimer(self, singleShot=True, interval=250)
        self._arrived.connect(self._delay.start)
        self._delay.timeout.connect(self.changed)

    def start(self) -> None:
        if self._started or self._done:
            return
        self._started = True
        self._tasks.start(self._subscribe, lambda _: None)

    def _subscribe(self, _: Event) -> None:
        try:
            subscription = subscribe(self._arrived.emit)
        except (RuntimeError, OSError):
            getLogger(__name__).warning("Camera device notifications unavailable")
            return
        with self._lock:
            if not self._done:
                self._subscription = subscription
                return
        subscription.close()

    def close(self) -> None:
        self._delay.stop()
        with self._lock:
            self._done = True
            subscription, self._subscription = self._subscription, None
        if subscription:
            subscription.close(wait=False)
