"""Own one interruptible media worker through queued delivery or shutdown."""

from collections.abc import Callable

from PySide6.QtCore import Property, QCoreApplication, QObject, Qt, QThread, Signal, Slot


class MediaScan[Worker: QThread](QObject):
    busyChanged = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._scan: Worker | None = None
        self._closed = False
        self._cancel_epoch = 0
        self._batch_epoch = 0
        app = QCoreApplication.instance()
        if app is None:
            raise RuntimeError("Media scanning requires a Qt application")
        app.aboutToQuit.connect(self.shutdown)
        if parent is not None:
            parent.destroyed.connect(self.shutdown)

    @Property(bool, notify=busyChanged)
    def busy(self) -> bool:
        return self._scan is not None

    def _begin(self, create: Callable[[], Worker]) -> None:
        if self._closed or self.busy:
            return
        self._scan = create()
        self._batch_epoch = self._cancel_epoch
        self._scan.finished.connect(self._complete, Qt.ConnectionType.QueuedConnection)
        self._scan.start()
        self.busyChanged.emit()

    def cancel(self) -> None:
        """Discard the batch and remain busy until the worker exits."""
        # A result can still be awaiting publication inside an idle notification.
        self._cancel_epoch += 1
        if self._scan is not None:
            self._scan.requestInterruption()
            self._scan.quit()

    @Slot()
    def shutdown(self) -> None:
        """Stop permanently when the owner can no longer dispatch queued signals."""
        self._closed = True
        scan = self._scan
        if scan is not None:
            self.cancel()
            scan.wait()
            self._set_idle()

    def _set_idle(self) -> None:
        if self._scan is not None:
            self._scan = None
            self.busyChanged.emit()

    @Slot()
    def _complete(self) -> None:
        scan = self._scan
        if scan is None or self.sender() is not scan:
            return
        # Model and busy notifications can cancel, shut down or start a new job.
        epoch = self._batch_epoch
        if epoch == self._cancel_epoch:
            self._commit(scan)
        self._set_idle()
        if epoch == self._cancel_epoch and not self._closed:
            self._publish(scan)

    def _commit(self, scan: Worker) -> None:
        """Apply any model updates on the owning thread before becoming idle."""

    def _publish(self, scan: Worker) -> None:
        raise NotImplementedError
