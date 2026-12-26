"""Profile-scoped Zoom commands and projections. No dependency on a mounted tool panel."""

from typing import TYPE_CHECKING

from PySide6.QtCore import Property, QObject, Signal, Slot

from solin.core.releases.runtime import preview_tools_available

from ..playback.audio import PlaybackAudio
from ..profiles.preferences import Preferences
from ..timer.clock_output import ClockOutput
from .meeting import MeetingCommands, MeetingPhase
from .service import ZoomService
from .state import (
    AudioState,
    ParticipantAction,
    ParticipantActionResult,
    RaisedHand,
    RaisedHandsSnapshot,
    RaisedHandsStatus,
    SequenceResult,
)

if TYPE_CHECKING:
    from ..background_songs.service import BackgroundSongs


_COMBINED_ACTIONS = {"zoom.start": MeetingPhase.START, "zoom.beforeAfter": MeetingPhase.BEFORE}
_SPLIT_ACTIONS = {
    "zoom.before": MeetingPhase.BEFORE,
    "zoom.start": MeetingPhase.START,
    "zoom.after": MeetingPhase.AFTER,
}


_SAMPLE_NAMES = (
    "Ana Ribeiro",
    "João Martins",
    "Beatriz Costa",
    "Mateus Lima",
    "Lúcia Ferreira",
    "Rafael Melo",
    "Isabela Santos",
    "Gabriel Rocha",
    "Marina Alves",
    "Daniel Souza",
    "Camila Dias",
    "Lucas Freitas",
    "Helena Duarte",
    "Tiago Nunes",
    "Sofia Mendes",
)
_SAMPLE_HANDS = RaisedHandsSnapshot(
    RaisedHandsStatus.READY,
    tuple(RaisedHand(name, AudioState.UNKNOWN, None) for name in _SAMPLE_NAMES),
    chronological=True,
)


class ZoomAutomation(QObject):
    preferencesChanged = Signal()
    statusChanged = Signal()
    availabilityChanged = Signal()
    handsChanged = Signal()
    handTestChanged = Signal()
    activityChanged = Signal()
    meetingCompleted = Signal(str)

    def __init__(
        self,
        settings: Preferences,
        audio: PlaybackAudio,
        clock: ClockOutput,
        parent: QObject,
        *,
        songs: "BackgroundSongs | None" = None,
    ):
        super().__init__(parent)
        self._settings = settings
        self._audio = audio
        self._clock = clock
        self._test_available = preview_tools_available()
        self._testing = False
        self._service = ZoomService(self)
        self._meeting = MeetingCommands(self._service, songs, self)
        self._meeting.completed.connect(self.meetingCompleted)
        self._split = False
        if songs is not None:
            songs.enabledChanged.connect(self._sync_link)
            songs.scheduledStopStarted.connect(self._meeting.scheduled_stop)
        self._started = self._closed = self._frozen = False
        self._step = self._feedback = self._issue = ""
        self._service.connection_changed.connect(self._connection)
        self._service.busy_changed.connect(self._busy)
        self._service.raised_hands_changed.connect(self._hands)
        self._service.sequence_progress.connect(self._progress)
        self._service.operation_finished.connect(self._finished)
        self._service.participant_action_finished.connect(self._participant_finished)
        self._service.microphone_changed.connect(self._microphone)
        self._service.worker_failure_changed.connect(self._worker_failure)
        self._service.drained.connect(self.activityChanged)
        settings.zoomChanged.connect(self._apply)
        clock.handAlertsAvailableChanged.connect(self._timer)
        audio.expectedChanged.connect(self._sync_audio)

    def start(self) -> None:
        self._started = True
        self._apply()

    def freeze(self, frozen: bool) -> None:
        self._frozen = frozen
        self._sync_link()
        self.availabilityChanged.emit()

    @property
    def running(self) -> bool:
        return self._service.running

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._apply()

    def shutdown(self) -> None:
        self.close()
        self._service.stop(wait=True, timeout=2)

    @Slot()
    def _apply(self) -> None:
        if self._started and self.enabled:
            self._service.start()
            self._service.set_raised_hands_monitoring(self._settings.data.zoom.monitoring)
        else:
            self._set_hand_test(False)
            self._service.stop()
            self._step = self._feedback = self._issue = ""
        self._audio.monitor(self, self._service.is_enabled and self._settings.data.zoom.mute_during_playback)
        self._sync_audio()
        self._timer()
        self._sync_link()
        self.statusChanged.emit()
        self.availabilityChanged.emit()

    @Slot()
    def _sync_link(self) -> None:
        self._meeting.set_linked(
            self._started and not self._frozen and bool(self.enabled and self.backgroundSongLink)
        )
        self.preferencesChanged.emit()

    @Slot()
    def _sync_audio(self) -> None:
        self._service.set_microphone_demand(
            self._service.is_enabled
            and self._settings.data.zoom.mute_during_playback
            and self._audio.expected
        )

    @Slot()
    def _timer(self) -> None:
        if not self._clock.handAlertsAvailable:
            return
        hands = self._displayed_hands()
        names = ()
        if (
            self.enabled
            and (self._testing or self.timerIntegration)
            and hands.status == RaisedHandsStatus.READY
        ):
            names = tuple(hand.name for hand in hands.hands)
        self._clock.set_hand_names(names, owner=self)

    @Property(bool, notify=preferencesChanged)
    def enabled(self) -> bool:
        return self._settings.data.zoom.enabled and not self._closed

    @Property(int, notify=preferencesChanged)
    def dock(self) -> int:
        return self._settings.data.zoom.dock

    @Property(bool, notify=preferencesChanged)
    def backgroundSongAvailable(self) -> bool:
        return self._meeting.available

    @Property(bool, notify=preferencesChanged)
    def backgroundSongLink(self) -> bool:
        return self._meeting.available and self._settings.data.zoom.background_song_link

    @Slot(bool)
    def setBackgroundSongLink(self, enabled: bool) -> None:
        if self.enabled and self._meeting.available and not self._frozen:
            self._settings.set_zoom(background_song_link=enabled)

    @Property(bool, notify=preferencesChanged)
    def muteDuringPlayback(self) -> bool:
        return self._settings.data.zoom.mute_during_playback

    @Property(bool, notify=preferencesChanged)
    def monitoring(self) -> bool:
        return self._settings.data.zoom.monitoring

    @Property(bool, notify=preferencesChanged)
    def timerIntegration(self) -> bool:
        return self._settings.data.zoom.timer_integration

    @Property(QObject, constant=True)
    def clock(self) -> ClockOutput:
        return self._clock

    @Slot(bool)
    def setEnabled(self, enabled: bool) -> None:
        if not self._closed and not self._frozen:
            self._settings.set_zoom(enabled=enabled)

    @Slot(int)
    def setDock(self, dock: int) -> None:
        if self.enabled and not self._frozen:
            self._settings.set_zoom(dock=dock)

    @Slot(bool)
    def setMuteDuringPlayback(self, enabled: bool) -> None:
        if self.enabled and not self._frozen:
            self._settings.set_zoom(mute_during_playback=enabled)

    @Slot(bool)
    def setMonitoring(self, enabled: bool) -> None:
        if self.enabled and not self._frozen:
            self._settings.set_zoom(monitoring=enabled)

    @Slot(bool)
    def setTimerIntegration(self, enabled: bool) -> None:
        if self.enabled and self._clock.handAlertsAvailable and not self._frozen:
            self._settings.set_zoom(timer_integration=enabled)

    @Property(bool, notify=statusChanged)
    def connected(self) -> bool:
        return self._service.is_connected

    @Property(bool, notify=statusChanged)
    def busy(self) -> bool:
        return self._service.is_busy

    @Property(str, notify=statusChanged)
    def step(self) -> str:
        return self._step

    @Property(str, notify=statusChanged)
    def issue(self) -> str:
        return self._issue

    @Property(str, notify=statusChanged)
    def feedback(self) -> str:
        return self._feedback

    @Property(bool, constant=True)
    def handTestAvailable(self) -> bool:
        return self._test_available

    @Property(bool, notify=handTestChanged)
    def testingHands(self) -> bool:
        return self._testing

    @Slot(bool)
    def setHandTest(self, active: bool) -> None:
        if self._test_available and self.enabled and not self._frozen:
            self._set_hand_test(active)

    def _set_hand_test(self, active: bool) -> None:
        if self._testing == active:
            return
        self._testing = active
        self.handTestChanged.emit()
        self._hands()

    def _displayed_hands(self) -> RaisedHandsSnapshot:
        # The worker retains the live roster. A simulation supplies no actionable references.
        return _SAMPLE_HANDS if self._testing else self._service.raised_hands_snapshot

    @Property(str, notify=handsChanged)
    def handsStatus(self) -> str:
        return self._displayed_hands().status.value

    @Property(list, notify=handsChanged)
    def hands(self) -> list[dict[str, str]]:
        return [
            dict(name=h.name, audio=h.audio.value, reference=h.reference or "")
            for h in self._displayed_hands().hands
        ]

    @Property(bool, notify=availabilityChanged)
    def splitMeetingActions(self) -> bool:
        return self._split

    def set_split_meeting_actions(self, split: bool) -> None:
        if not self._closed and self._split != split:
            self._split = split
            self.availabilityChanged.emit()

    @Property(list, notify=availabilityChanged)
    def availableCommands(self) -> list[str]:
        return self._commands()

    def _meeting_actions(self) -> dict[str, MeetingPhase]:
        return _SPLIT_ACTIONS if self._split else _COMBINED_ACTIONS

    def _commands(self) -> list[str]:
        if self._frozen or not self.enabled or not self._service.is_enabled:
            return []
        if self.busy:
            return ["zoom.cancel"]
        return list(self._meeting_actions()) if self.connected else []

    @Slot(str, result=bool)
    def execute(self, key: str) -> bool:
        if key not in self._commands():
            return False
        if key == "zoom.cancel":
            self._service.cancel()
            return True
        return self._meeting.request(self._meeting_actions()[key])

    @Slot(str, str, result=bool)
    def participant(self, action: str, reference: str) -> bool:
        if self._testing or self._frozen or not self.enabled:
            return False
        try:
            request = ParticipantAction(action)
        except ValueError:
            return False
        return self._service.request_participant_action(request, reference)

    @Slot(bool)
    def _connection(self, connected: bool) -> None:
        self._feedback = ""
        if connected:
            self._issue = ""
        self.statusChanged.emit()
        self.availabilityChanged.emit()

    @Slot(bool)
    def _busy(self, busy: bool) -> None:
        if busy:
            self._issue = self._feedback = ""
        self._step = ""
        self.statusChanged.emit()
        self.availabilityChanged.emit()

    @Slot()
    def _hands(self) -> None:
        self.handsChanged.emit()
        self._timer()

    @Slot(str)
    def _progress(self, step: str) -> None:
        self._step = step
        self.statusChanged.emit()

    @Slot(object)
    def _finished(self, result: SequenceResult) -> None:
        if not result.cancelled and not result.ok:
            self._issue = "partial_failure"
            self.statusChanged.emit()

    @Slot(object)
    def _participant_finished(self, result: ParticipantActionResult) -> None:
        if result.cancelled:
            return
        if result.ok:
            self._feedback = {
                ParticipantAction.REQUEST_UNMUTE: "unmute_requested",
                ParticipantAction.LOWER_HAND: "lowered",
                ParticipantAction.MUTE_AND_LOWER: "muted_lowered",
            }[result.action]
        else:
            self._feedback = (
                "mute_only" if any(step.step == "mute" for step in result.completed_steps) else "failed"
            )
        self.statusChanged.emit()

    @Slot(bool)
    def _microphone(self, success: bool) -> None:
        if not success or self._issue == "microphone_failed":
            self._issue = "" if success else "microphone_failed"
            self.statusChanged.emit()

    @Slot(bool)
    def _worker_failure(self, failed: bool) -> None:
        if failed or self._issue == "worker_failed":
            self._issue = "worker_failed" if failed else ""
            self.statusChanged.emit()
