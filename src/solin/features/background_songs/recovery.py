"""One cancellable fallback probe per burst of decoder failures."""

from PySide6.QtCore import QObject, QTimer, Signal, Slot

from solin.core.media.catalog import MediaCatalog
from solin.core.tasks import Tasks


class Recovery(QObject):
    ready = Signal()

    def __init__(self, catalog: MediaCatalog, parent: QObject):
        super().__init__(parent)
        self.tasks = Tasks(self, concurrency=1)
        self._catalog = catalog
        self._timer = QTimer(self, singleShot=True)
        self._timer.timeout.connect(self._resume)
        self._checking = False
        self._failures = 0
        self.preferred: frozenset[str] = frozenset()

    @property
    def pending(self) -> bool:
        return self._timer.isActive() or self._checking

    def failed(self, urls: tuple[str, ...], rejected: str) -> None:
        self._timer.start(min(30_000, 400 << min(self._failures, 7)))
        self._failures += 1
        self.preferred = self.preferred.difference((rejected,))
        # Avoid hammering storage when every URL is unreachable.
        if self._failures == 1 or self._failures % 8 == 0:
            self._checking = True
            catalog = self._catalog
            self.tasks.start(
                lambda _: frozenset(catalog.cached_paths(urls)).difference((rejected,)),
                self._checked,
            )

    def _checked(self, preferred: frozenset[str] | None) -> None:
        self._checking = False
        self.preferred = preferred or frozenset()
        self._resume()

    @Slot()
    def _resume(self) -> None:
        if not self.pending:
            self.ready.emit()

    def reset(self) -> None:
        self._timer.stop()
        self.tasks.close()
        self._checking = False
        self._failures = 0
        self.preferred = frozenset()
