"""Coordinate Zoom meeting sequences with optional background playback."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from PySide6.QtCore import Property, QObject, Signal, Slot

from .service import ZoomService
from .state import SequenceResult


class SongControl(Protocol):
    # PySide types Qt properties as descriptors even on an instance.
    @property
    def enabled(self) -> bool | Property: ...

    @property
    def requested(self) -> bool | Property: ...

    def execute(self, key: str) -> bool: ...


class MeetingPhase(StrEnum):
    BEFORE = "zoom_before_meeting"
    START = "zoom_meeting_started"
    AFTER = "zoom_after_meeting"

    @property
    def sequence(self) -> str:
        return "pre_meeting" if self is MeetingPhase.START else "post_meeting"


@dataclass(slots=True)
class _Intent:
    phase: MeetingPhase
    linked: bool


class MeetingCommands(QObject):
    completed = Signal(str)

    def __init__(self, service: ZoomService, songs: SongControl | None, parent: QObject):
        super().__init__(parent)
        self._service = service
        self._songs = songs
        self._linked = False
        self._pending: _Intent | None = None
        self._seen_stops: set[str] = set()
        service.operation_finished.connect(self._finished)

    @property
    def available(self) -> bool:
        return self._songs is not None and bool(self._songs.enabled)

    def set_linked(self, linked: bool) -> None:
        self._linked = linked
        if not linked and self._pending is not None:
            self._pending.linked = False

    @Slot(str)
    def scheduled_stop(self, slot_id: str) -> None:
        # A missed occurrence must never activate a later meeting.
        if not slot_id or slot_id in self._seen_stops:
            return
        self._seen_stops.add(slot_id)
        if self._linked:
            self.request(MeetingPhase.START, scheduled=True)

    def request(self, phase: MeetingPhase, *, scheduled: bool = False) -> bool:
        if self._pending is not None:
            return False
        # Arm before admission. A broken worker pipe can finish synchronously.
        intent = _Intent(phase, self._linked)
        starting = phase is MeetingPhase.START
        self._pending = intent
        accepted = self._service.request_pre_meeting() if starting else self._service.request_post_meeting()
        if self._pending is intent:
            if not accepted:
                self._pending = None
            elif starting and not scheduled and intent.linked and self._songs is not None:
                self._songs.execute("background.stop")
        return accepted

    @Slot(object)
    def _finished(self, result: SequenceResult) -> None:
        intent = self._pending
        if intent is None or result.sequence != intent.phase.sequence:
            return
        self._pending = None
        if not result.ok:
            return
        self.completed.emit(intent.phase.value)
        if (
            intent.phase is not MeetingPhase.START
            and intent.linked
            and self._linked
            and self._songs is not None
            and not self._songs.requested
        ):
            self._songs.execute("background.start")
