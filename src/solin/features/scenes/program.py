"""Gate program changes on preparation and acknowledged PTZ actions."""

from PySide6.QtCore import QObject, QTimer, Signal

from .ptz import PtzCoordinator


class ProgramGate(QObject):
    changed = Signal()
    rejected = Signal()

    def __init__(self, ptz: PtzCoordinator, parent: QObject):
        super().__init__(parent)
        self._ptz = ptz
        self._deadline = QTimer(self, singleShot=True, interval=15000)
        self._deadline.timeout.connect(self._reject)
        self._generation = 0
        self._pending = ""
        self._holding = ""
        self._target = ""
        self._moving = False

    @property
    def target(self) -> str:
        """The requested scene, retained for retry if entry fails."""
        return self._target

    @property
    def pending(self) -> str:
        return self._pending

    @property
    def desired(self) -> str:
        """Use the active selection on rejection until the operator retries."""
        return self._pending or self.selected

    @property
    def selected(self) -> str:
        return self._holding or self._target

    def cancel(self) -> None:
        self._generation += 1
        self._deadline.stop()
        self._ptz.cancel_take()
        self._pending = ""
        self._moving = False

    def reset(self) -> None:
        """Forget the held destination when its presentation scope is revoked."""
        self.cancel()
        self._target = self._holding = ""

    def request(
        self,
        target: str,
        current: str,
        scenes: list[dict],
        *,
        operate: bool,
        retry: bool = False,
        prepare: bool = True,
    ) -> None:
        # Loading, editing or rebinding a surface is never a motion command.
        if target == self._target and not retry:
            if self._holding and not any(s["id"] == self._holding for s in scenes):
                self.cancel()
                self._holding = ""
            return
        self.cancel()
        self._target, self._holding = target, ""
        if not operate or not target or (prepare and (not current or target == current)):
            return
        if any(s["id"] == target and s.get("entryActions") for s in scenes):
            self._holding = current
            self._pending = target
            if prepare:
                self._deadline.start()
            else:
                # An explicit off-air take has no compositor acknowledgement to wait for.
                self.prepared(target)

    def prepared(self, scene: str) -> None:
        if not scene or scene != self._pending or self._moving:
            return
        self._deadline.stop()
        generation = self._generation
        self._moving = True

        def complete(ok: bool) -> None:
            if generation != self._generation:
                return
            if not ok:
                self._reject()
                return
            self._holding = self._pending = ""
            self._moving = False
            self.changed.emit()

        self._ptz.take(scene, complete)

    def _reject(self) -> None:
        self.cancel()
        self.rejected.emit()
        self.changed.emit()
