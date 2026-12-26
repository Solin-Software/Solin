"""Join countdown ownership, latest-only image work and the player's presentation epoch."""

from functools import partial
from typing import cast

from PySide6.QtCore import QObject, Qt, QUrl, Signal, Slot
from PySide6.QtGui import QImage

from solin.core.projection import ProjectionGeometry
from solin.core.tasks import Tasks

from ..monitors.presenter import Monitors
from ..playback.presenter import Playback
from ..yeartext.presenter import YearText
from .clock_face import digit_family
from .countdown import Countdown
from .countdown_policy import CountdownRun, DestinationState
from .countdown_render import Annual, Artwork, render
from .models import MediaCountdownPresentation


class CountdownOutput(QObject):
    activityChanged = Signal()
    failed = Signal()
    availabilityChanged = Signal()

    def __init__(
        self, clock: Countdown, player: Playback, monitors: Monitors, year: YearText, parent: QObject
    ):
        super().__init__(parent)
        self._clock = clock
        self._player = player
        self._monitors = monitors
        self._geometry = ProjectionGeometry(monitors.output_size)
        self._year = year
        self._tasks = Tasks(self, concurrency=1)
        self._tasks.idle.connect(self.activityChanged)
        self._run: CountdownRun | None = None
        self._presented: CountdownRun | None = None
        self._epoch = 0
        self._opening = False
        self._closed = False
        self._joined = False
        self._latest: Artwork | None = None
        self._annual: Annual | None = None
        self.frozen = False
        clock.changed.connect(self._request)
        player.trackChanged.connect(self._track_changed)
        player.stateChanged.connect(self._state_changed)
        player.lockedChanged.connect(self._protection_changed)
        # QueueBuilder drops busy immediately before publishing the operator's selection.
        player.selectionChanged.connect(self.refresh, Qt.ConnectionType.QueuedConnection)
        player.outputsChanged.connect(self.refresh)
        monitors.changed.connect(self.refresh)
        monitors.failuresChanged.connect(self.refresh)
        year.previewChanged.connect(self._request)

    @property
    def running(self) -> bool:
        return not self._joined and self._tasks.running

    def state(self) -> DestinationState:
        player = self._player
        targets = player.output_ids.intersection(self._monitors.active_handles())
        available = not (self._closed or self.frozen or player.retiring)
        return DestinationState(
            has_window=bool(targets.difference(cast(list[str], self._monitors.failures))),
            busy=bool(player.hasSession or player.selecting),
            allow_manual=available and not player.selecting and not player.locked,
            allow_automatic=available,
            current=self._run,
        )

    def start(self, run: CountdownRun) -> bool:
        state = self.state()
        if not state.allow_manual or (run.occurrence and state.blocking_reason):
            return False
        # A manual restart keeps the previous timer on screen until its replacement is ready.
        self._run = run
        return True

    def stop(self, run: CountdownRun) -> None:
        if run is self._run:
            epoch = self._epoch
            self._forget()
            if epoch:
                self._player.release_presentation(epoch)

    def _forget(self) -> None:
        self._run = self._presented = self._latest = self._annual = None
        self._epoch = 0

    @Slot()
    def _track_changed(self) -> None:
        if not self._opening:
            self._forget()
            self.refresh()

    @Slot()
    def _state_changed(self) -> None:
        if not self._opening and self._epoch and self._player.failed:
            self._fail()

    @Slot()
    def _protection_changed(self) -> None:
        # A pending manual start must not take over later when playback pauses.
        run = self._run
        if (
            run
            and not run.occurrence
            and run is not self._presented
            and not self._player.allow_manual_projection_change()
            and self._run is run
        ):
            self._clock.stop()
        self.availabilityChanged.emit()

    def _fail(self) -> None:
        self._clock.stop()
        self.failed.emit()

    @Slot()
    def refresh(self) -> None:
        if self._closed:
            return
        self._clock.refresh()
        self._request()
        self.availabilityChanged.emit()

    def _can_open(self, run: CountdownRun) -> bool:
        state = self.state()
        if not state.allow_manual:
            return False
        return run.occurrence is None or (state.has_window and not state.busy)

    @Slot()
    def _request(self) -> None:
        frame = self._clock.snapshot().frame
        if self._closed or not frame or frame.run is not self._run:
            return
        if frame.run is not self._presented and not self._can_open(frame.run):
            # Wait for the next eligibility signal without repainting a hidden first frame.
            self._latest = None
            return
        path = ""
        if frame.run.presentation is MediaCountdownPresentation.YEARLY_TEXT:
            path = cast(QUrl, self._year.preview).toLocalFile()
        job = Artwork(frame, self._geometry.aspect_ratio(), path, self._year.footer_layout, digit_family())
        if job != self._latest:
            self._latest = job
            if not self._tasks.running:
                self._paint(job)

    def _paint(self, job: Artwork) -> None:
        self._tasks.start(partial(render, job, self._annual), partial(self._ready, job))
        self.activityChanged.emit()

    def _ready(self, job: Artwork, result: tuple[QImage, Annual | None] | None) -> None:
        if self._latest != job:
            if self._latest:
                self._paint(self._latest)
            return
        if not result or result[0].isNull():
            self._fail()
            return
        image, annual = result
        self._annual = annual
        run = job.frame.run
        if self._presented is run:
            self._player.submit_frame(self._epoch, image)
            return
        # Recheck after rendering. Never cancel a queue that landed during the first paint.
        if not self._can_open(run):
            self._latest = None
            return
        if run.occurrence and run.target.timestamp() <= self._clock.now().timestamp():
            self._clock.stop()
            return
        self._opening = True
        try:
            epoch = self._player.present(run.target.strftime("%H:%M:%S"), image, source="timer")
        finally:
            self._opening = False
        if self._run is not run:
            if epoch:
                self._player.release_presentation(epoch)
        elif not epoch:
            # An observer may have stopped or replaced this presentation inside present().
            self._forget()
            self.refresh()
        else:
            self._presented = run
            self._epoch = epoch
            self._state_changed()

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._clock.bind(None)
            self._tasks.close()
            self._forget()

    def shutdown(self) -> None:
        if not self._joined:
            self.close()
            self._tasks.shutdown()
            self._joined = True
            self.activityChanged.emit()
