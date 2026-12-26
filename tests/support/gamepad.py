"""Feed controller edges to tests without attaching physical hardware."""

from PySide6.QtCore import QObject, Signal


class FakeGamepad(QObject):
    pressed = Signal(int, str)
    epoch: int | None = None

    def listen(self, epoch: int | None) -> None:
        self.epoch = epoch

    def shutdown(self) -> None:
        self.epoch = None
