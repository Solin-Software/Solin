"""Shared demand and effective foreground audio, independent of any automation client."""

from PySide6.QtCore import QObject, Signal


class PlaybackAudio(QObject):
    demandChanged = Signal(bool)
    expectedChanged = Signal(bool)

    def __init__(self, parent: QObject):
        super().__init__(parent)
        self._consumers: set[object] = set()
        self._expected = False
        self._source_silent = False

    @property
    def monitored(self) -> bool:
        return bool(self._consumers)

    @property
    def expected(self) -> bool:
        return self._expected

    @property
    def source_silent(self) -> bool:
        """Silence confirmed by the decoder, independent of operator volume."""
        return self._source_silent

    def monitor(self, consumer: object, enabled: bool) -> None:
        """Consumers release their registration on retirement, independent of view lifetime."""
        previous = self.monitored
        if enabled:
            self._consumers.add(consumer)
        else:
            self._consumers.discard(consumer)
        if previous != self.monitored:
            self._source_silent = False
            self.demandChanged.emit(self.monitored)

    def update(self, state: str, audible: bool, *, silent: bool | None = None) -> None:
        if silent is not None:
            self._source_silent = self.monitored and silent and state == "playing"
        # A handoff has no trustworthy audio sample yet. Do not briefly release a mute.
        expected = audible and (
            self._expected
            if state == "opening"
            else state == "buffering" or (state == "playing" and not self._source_silent)
        )
        if self._expected != expected:
            self._expected = expected
            self.expectedChanged.emit(expected)
