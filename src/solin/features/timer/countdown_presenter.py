"""Profile-scoped operator controls for the independent media countdown."""

from datetime import datetime

from PySide6.QtCore import Property, QDateTime, QObject, Signal, Slot

from ..monitors.presenter import Monitors
from ..playback.presenter import Playback
from ..yeartext.presenter import YearText
from .clock_face import digit_family
from .commands import SetCountdown
from .countdown_output import CountdownOutput
from .countdown_policy import CountdownSettings
from .countdown_render import countdown_text
from .custom_editor_draft import duration
from .models import MediaCountdownPresentation
from .service import Timers


def _local(value: datetime) -> QDateTime:
    return QDateTime.fromMSecsSinceEpoch(round(value.timestamp() * 1000))


class CountdownPresenter(QObject):
    changed = Signal()
    activityChanged = Signal()

    def __init__(
        self, timers: Timers, player: Playback, monitors: Monitors, year_text: YearText, parent: QObject
    ):
        super().__init__(parent)
        self._player = player
        self._timers = timers
        self._clock = timers.countdown
        self._output = CountdownOutput(self._clock, player, monitors, year_text, self)
        self._output.activityChanged.connect(self.activityChanged)
        self._output.availabilityChanged.connect(self.changed)
        self._output.failed.connect(self._failed)
        self._annual = year_text
        self._closed = False
        self._bound = False
        self._saving = False
        self._error = ""
        timers.changed.connect(self._sync)
        timers.saved.connect(self._saved)
        self._clock.changed.connect(self.changed)
        year_text.previewChanged.connect(self.changed)
        self._sync()

    @property
    def running(self) -> bool:
        return self._output.running

    @Slot()
    def _sync(self) -> None:
        if self._closed:
            return
        if not self._bound and self._timers.plan is not None:
            self._bound = True
            self._clock.bind(self._output)
        self.changed.emit()

    @Slot(bool)
    def _saved(self, ok: bool) -> None:
        if self._saving:
            self._saving = False
            self._error = "" if ok else "save"

    @Slot()
    def _failed(self) -> None:
        self._error = "projection"
        self.changed.emit()

    @Property(str, constant=True)
    def digitFamily(self) -> str:
        return digit_family()

    @Property(dict, notify=changed)
    def model(self) -> dict[str, object]:
        snapshot = self._clock.snapshot()
        settings = snapshot.settings
        frame = snapshot.frame
        occurrence = snapshot.next_occurrence
        lead = frame.run.total if frame and frame.run.occurrence else settings.lead_seconds
        state = self._output.state()
        annual = MediaCountdownPresentation.YEARLY_TEXT
        layout = self._annual.footer_layout
        return dict(
            loaded=self._bound,
            editable=self._bound and not self._timers.busy and not self._output.frozen,
            canStart=self._bound and not self._saving and state.allow_manual,
            busy=state.busy and not frame,
            hasTarget=state.has_window,
            error="load" if not self._bound and self._timers.error else self._error,
            annual=settings.presentation is annual,
            preview=self._annual.preview,
            artworkScale=layout.scale,
            footerCenter=layout.center,
            enabled=settings.enabled,
            leadSeconds=settings.lead_seconds,
            status=snapshot.status.value,
            reason=snapshot.blocking_reason.value,
            meeting=_local(occurrence.starts_at) if occurrence else None,
            trigger=_local(occurrence.starts_at).addSecs(-lead) if occurrence else None,
            active=frame is not None,
            automatic=bool(frame and frame.run.occurrence),
            activeAnnual=bool(frame and frame.run.presentation is annual),
            remaining=frame.remaining if frame else 0,
            readout=countdown_text(frame.remaining, frame.run.total) if frame else "",
            blink=bool(frame and frame.blink_on),
            total=frame.run.total if frame else 0,
            fraction=frame.fraction if frame else 1.0,
            target=_local(frame.run.target) if frame else None,
        )

    @Slot(int, result=str)
    def previewDuration(self, seconds: int) -> str:
        return countdown_text(seconds, seconds)

    @Slot(str, result=int)
    def parseDuration(self, value: str) -> int:
        return duration(value)

    @Slot(result=str)
    def suggestion(self) -> str:
        hour, minute, _ = self._clock.suggested_manual_target()
        return f"{hour:02}:{minute:02}"

    @Slot(int, int)
    def startToTime(self, hour: int, minute: int) -> None:
        if self._bound and not self._saving and self._player.allow_manual_projection_change():
            self._error = ""
            if not self._clock.start_to_time(hour, minute):
                self._failed()

    @Slot(int)
    def startDuration(self, seconds: int) -> None:
        if self._bound and not self._saving and self._player.allow_manual_projection_change():
            self._error = ""
            if not self._clock.start_duration(seconds):
                self._failed()

    @Slot()
    def stop(self) -> None:
        if not self._output.frozen:
            self._clock.stop()

    @Slot(bool, bool, int)
    def configure(self, annual: bool, enabled: bool, lead: int) -> None:
        if not self._bound or self._output.frozen or self._timers.busy:
            return
        style = MediaCountdownPresentation.YEARLY_TEXT if annual else MediaCountdownPresentation.CIRCULAR
        settings = CountdownSettings(style, enabled, lead).normalized()
        if settings == self._clock.snapshot().settings:
            return
        self._saving = True
        self._error = ""
        if not self._timers.execute(SetCountdown(settings)):
            self._saved(False)
            self.changed.emit()

    @Slot()
    def reload(self) -> None:
        if not self._closed and self._timers.load():
            self._error = ""
            self.changed.emit()

    def freeze(self, frozen: bool) -> None:
        self._output.frozen = frozen
        self._output.refresh()

    def close(self) -> None:
        self._closed = True
        self._bound = False
        self._output.close()

    def shutdown(self) -> None:
        self.close()
        self._output.shutdown()
