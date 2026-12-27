"""Profile-owned transport and queue. Only the active epoch may publish playback events."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from math import floor, isfinite
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QSize, Signal, Slot
from PySide6.QtGui import QImage

from solin.core.media import protocol
from solin.core.media.catalog import MediaCatalog
from solin.core.media.diagnostics import MediaSource
from solin.core.media.engine import PlaybackEngine
from solin.core.media.framing import ImageTransform
from solin.core.projection import ProjectionGeometry

from ..profiles.model import Options
from .audio import PlaybackAudio
from .preparation import ActiveStill, QueueBuilder, RenderedStill, StillLoader
from .queue import Order, Queue, Track
from .start import LEAD_IN_MS, MIN_DURATION_MS, Announcement, Hold, OpenReason, PlaybackStart

if TYPE_CHECKING:
    from ..profiles.preferences import Preferences


@dataclass(frozen=True, slots=True)
class Presentation:
    source: str
    title: str


class PlaybackService(QObject):
    """Session-thread command target. Queue and transport state outlive any view."""

    lockedChanged = Signal()
    controlsChanged = Signal()
    manualChangeBlocked = Signal()
    sourceReleasing = Signal()
    stillLoaded = Signal(int, QImage, object)
    pageThumbnail = Signal(int, QImage)
    reframed = Signal(object)
    trackChanged = Signal()
    orderChanged = Signal()
    selectionChanged = Signal()
    silenceChanged = Signal()
    stateChanged = Signal()
    timelineChanged = Signal()
    outputsChanged = Signal()
    outputFailed = Signal(str, str, arguments=["target_id", "reason"])
    activityChanged = Signal()

    def __init__(
        self,
        settings: "Preferences",
        parent: QObject,
        *,
        downloads: MediaCatalog | None = None,
        geometry: ProjectionGeometry | None = None,
        composed_outputs: bool = False,
        animate_framing: Callable[[], bool] | None = None,
    ):
        super().__init__(parent)
        self._settings = settings
        self._muted = False
        self._last_audible = self.volume or Options().volume
        self._queue: Queue | None = None
        self._requested_order = Order(settings.data.options.play_order)
        self._last_order = self._requested_order.value
        self._presentation: Presentation | None = None
        self._geometry = geometry or ProjectionGeometry()
        self._animate_framing = animate_framing
        self._still_size = (0, 0)
        self._applied = ImageTransform()
        self._last_controls = (False, False, False)
        self._automation_locked = False
        self.video_hold_required: Callable[[], bool] = lambda: False
        self._start_policy = PlaybackStart()
        self._requested_pause = False
        self._epoch = 0
        self._digest = b""
        self._state = "stopped"
        self._transport_confirmed = False
        self._error = ""
        self._video_size = QSize()
        self._position = self._duration = 0
        self._outputs: set[str] = set()
        self._composed_outputs = composed_outputs
        self._retiring = False
        self._builder = QueueBuilder(self)
        self._builder.ready.connect(self._start)
        self._builder.busyChanged.connect(self.activityChanged)
        self._builder.busyChanged.connect(self.selectionChanged)
        self._stills = StillLoader(self)
        self._stills.ready.connect(self._still_ready)
        self._stills.busyChanged.connect(self.activityChanged)
        self.audio = PlaybackAudio(self)
        self.audio.demandChanged.connect(self._monitor_audio)
        self._engine = PlaybackEngine(self, downloads=downloads)
        self._engine.stateChanged.connect(self._update)
        self._engine.outputFailed.connect(self._output_error)
        self._engine.finished.connect(self.activityChanged)
        settings.volumeChanged.connect(self._volume_changed)
        settings.rateChanged.connect(self._rate_changed)
        settings.orderChanged.connect(self._order_changed)
        settings.playbackProtectionChanged.connect(self._publish_controls)
        self.stateChanged.connect(self._publish_controls)
        self.trackChanged.connect(self._publish_order)

    @property
    def locked(self) -> bool:
        # Opening and buffering accept Pause but are not confirmed playback.
        return self._automation_locked or (
            self.timed and self._state == "playing" and bool(self._settings.playbackProtection)
        )

    def set_automation_locked(self, locked: bool) -> None:
        self._automation_locked = locked
        self._publish_controls()

    @property
    def transport_blocked(self) -> bool:
        return self._start_policy.transport_blocked

    @property
    def seek_blocked(self) -> bool:
        return self.locked or self._start_policy.seek_blocked

    @Slot()
    def _publish_controls(self) -> None:
        previous = self._last_controls
        current = self.locked, self.transport_blocked, self.seek_blocked
        if current == previous:
            return
        self._last_controls = current
        if current[0] != previous[0]:
            self.lockedChanged.emit()
        self.controlsChanged.emit()

    def allow_manual_projection_change(self, *, notify: bool = True) -> bool:
        if self._retiring or self._automation_locked:
            return False
        if not self.locked:
            return True
        if notify:
            self.manualChangeBlocked.emit()
        return False

    @property
    def visual_state(self) -> bool | None:
        """Do not leave the media scene while the next visual is still opening."""
        if self._state in ("opening", "buffering") and not self.has_video:
            return None
        return self.has_video

    @property
    def projecting(self) -> bool:
        return bool(self._outputs)

    @property
    def output_ids(self) -> frozenset[str]:
        return frozenset(self._outputs)

    @property
    def engine(self) -> PlaybackEngine:
        return self._engine

    @property
    def retiring(self) -> bool:
        return self._retiring

    @property
    def selecting(self) -> bool:
        return bool(self._builder.busy)

    @property
    def running(self) -> bool:
        return self._engine.running or bool(self._builder.busy) or bool(self._stills.busy)

    @property
    def tracks(self) -> tuple[Track, ...]:
        return self._queue.tracks if self._queue else ()

    @property
    def current(self) -> Track | None:
        return self.tracks[self.index] if self._queue else None

    @property
    def presentation(self) -> Presentation | None:
        return self._presentation

    @property
    def has_session(self) -> bool:
        return self._queue is not None or self._presentation is not None

    @property
    def is_image(self) -> bool:
        return self._queue is not None and self._queue.tracks[self._queue.index].media_type == "image"

    @property
    def timed(self) -> bool:
        return self._queue is not None and not self.is_image

    @property
    def index(self) -> int:
        return self._queue.index if self._queue else -1

    @property
    def epoch(self) -> int:
        return self._epoch

    @property
    def state(self) -> str:
        return self._state

    @property
    def playing(self) -> bool:
        if self._state in ("opening", "buffering") and not self._transport_confirmed:
            return not self._start_policy.paused
        return self._state in ("playing", "buffering")

    @property
    def error(self) -> str:
        return self._error

    @property
    def failed(self) -> bool:
        return self._state == "error"

    @property
    def has_video(self) -> bool:
        return not self._video_size.isEmpty()

    @property
    def video_size(self) -> QSize:
        return QSize(self._video_size)

    @property
    def duration(self) -> float:
        return self._duration

    @property
    def position(self) -> float:
        return self._position

    @property
    def volume(self) -> float:
        return self._settings.data.options.volume

    @property
    def silent(self) -> bool:
        return self._muted or self.volume == 0

    @property
    def _volume(self) -> float:
        return 0.0 if self._muted or self._start_policy.suppressed else self.volume

    def toggle_mute(self) -> None:
        if self._retiring:
            return
        if not self.volume:
            self.adjust_volume(self._last_audible)
        else:
            self._muted = not self._muted
            self._volume_changed()

    def adjust_volume(self, value: float) -> None:
        if self._retiring or not isfinite(value):
            return
        # Match the slider's positive half-up rounding, including the end stops.
        volume = floor(max(0.0, min(1.0, value)) * 100 + 0.5) / 100
        muted, self._muted = self._muted, False
        if volume != self.volume:
            self._settings.setVolume(volume)
        elif muted:
            self._volume_changed()

    @Slot()
    def _volume_changed(self) -> None:
        if self.volume > 0:
            self._last_audible = self.volume
        if self.timed and self._active:
            self._engine.command(self._epoch, "volume", volume=self._volume)
        self._publish_audio()
        self.silenceChanged.emit()

    @Slot(bool)
    def _monitor_audio(self, enabled: bool) -> None:
        if self.timed and self._active:
            self._engine.command(self._epoch, "monitor_audio", enabled=enabled)
        self._publish_audio()

    def _publish_audio(self, *, silent: bool | None = None) -> None:
        # A deliberately paused open must not inherit audio activity from the previous track.
        audible = self.timed and self.playing and bool(self._volume)
        self.audio.update(self._state, audible, silent=silent)

    @Slot()
    def _rate_changed(self) -> None:
        if self.timed and self._active:
            self._engine.command(self._epoch, "rate", rate=self._settings.data.options.rate)

    @property
    def order(self) -> int:
        return self._queue.order.value if self._queue else self._settings.data.options.play_order

    @Slot(int)
    def set_order(self, value: int) -> None:
        if self._retiring or self._settings.frozen or value not in Order:
            return
        if value == self._settings.data.options.play_order:
            # Choosing the saved default can still replace a queue or pending override.
            self._order_changed()
        else:
            self._settings.setOrder(int(value))

    @Slot()
    def _order_changed(self) -> None:
        self._requested_order = Order(self._settings.data.options.play_order)
        if self._queue and self._queue.order != self._requested_order:
            self._queue.set_order(self._requested_order)
        self._publish_order()

    @Slot()
    def _publish_order(self) -> None:
        # Notify observers only once the new track can safely accept commands.
        if self.order != self._last_order:
            self._last_order = self.order
            self.orderChanged.emit()

    @property
    def _active(self) -> bool:
        return self._queue is not None and self._state not in ("error", "stopped", "ended")

    @property
    def has_source(self) -> bool:
        return self._active or self._presentation is not None

    def _active_still(self) -> ActiveStill | None:
        if self._queue and self.is_image and self._active and self.has_video and self._digest:
            track = self._queue.tracks[self._queue.index]
            return ActiveStill(self._epoch, track.context, track.key, track.path, self._digest, self._applied)
        return None

    def request(
        self, tracks: Iterable[Track], key: str, *, order: Order | None = None, start_paused: bool = False
    ) -> None:
        """Use an empty key for a random start. Only the latest selection can publish."""
        if self.allow_manual_projection_change():
            self._requested_pause = start_paused
            self._requested_order = Order(self._settings.data.options.play_order) if order is None else order
            self._builder.request(tracks, key, self._requested_order, self._active_still())

    def cancel_selection(self) -> None:
        self._builder.cancel()

    def present(self, title: str, image: QImage, *, source: str) -> int:
        """Switch only when the first usable frame arrives. Return its presentation epoch."""
        if not source or not title or image.isNull() or not self.allow_manual_projection_change():
            return 0
        self.cancel_selection()
        self._queue = None
        presentation = Presentation(source, title)
        self._presentation = presentation
        self._open(image)
        return self._epoch if self._presentation is presentation else 0

    def release_presentation(self, epoch: int) -> None:
        """A retiring frame publisher must not cancel an incoming queue selection."""
        if self._presentation and self._epoch == epoch:
            self._clear()

    def submit_frame(self, epoch: int, frame: QImage) -> None:
        if self._presentation and self._epoch == epoch and not frame.isNull() and not self._retiring:
            self._engine.submit_frame(epoch, frame)

    @Slot(object, object)
    def _start(self, queue: Queue, reuse: ActiveStill | None) -> None:
        if not self.allow_manual_projection_change():
            return
        # The current presentation can change while the worker checks the file.
        same = reuse is not None and reuse == self._active_still()
        self._presentation = None
        # A manual choice may have superseded the worker's snapshot.
        if queue.order != self._requested_order:
            queue.set_order(self._requested_order)
        self._queue = queue
        if same:
            target = self._prepared(queue.tracks[queue.index].framing)
            if not target.equivalent(self._applied):
                animate = self._animate_framing is None or self._animate_framing()
                self.project(self._epoch, target, animate)
                self.trackChanged.emit()
                return
        self._open(reason=OpenReason.SELECTION, start_paused=self._requested_pause)

    def _open(
        self,
        first_frame: QImage | None = None,
        *,
        reason: OpenReason = OpenReason.NAVIGATION,
        start_paused: bool = False,
    ) -> None:
        self._stills.cancel()
        self._digest = b""
        self._start_policy = PlaybackStart()
        self.sourceReleasing.emit()
        self._epoch += 1
        self._state = "opening"
        self._position = self._duration = 0
        self._video_size = QSize()
        self._error = ""
        self._transport_confirmed = False
        if first_frame is not None:
            self._engine.open_content(self._epoch)
            self._engine.submit_frame(self._epoch, first_frame)
        else:
            assert self._queue
            track = self._queue.tracks[self._queue.index]
            if self.is_image:
                self._engine.open_content(self._epoch, framing=track.framing)
                source = track.image if isinstance(track, RenderedStill) else track.path
                if isinstance(source, QImage):
                    self._still_ready(self._epoch, source, b"", QImage())
                else:
                    self._stills.request(self._epoch, source)
            else:
                self._start_policy = PlaybackStart.for_track(
                    track,
                    self._settings.data.options,
                    reason,
                    start_paused=start_paused,
                    hold=track.media_type == "video" and self.video_hold_required(),
                )
                self._engine.open(
                    self._epoch,
                    track.path,
                    self._volume,
                    self._settings.data.options.rate,
                    start_paused=self._start_policy.paused,
                    monitor_audio=self.audio.monitored,
                    start_trim_ticks=track.start_trim_ticks,
                    end_trim_ticks=track.end_trim_ticks,
                    base_duration_ticks=track.base_duration_ticks,
                    checksum=track.checksum,
                )
        self._publish_audio(silent=False)
        self.trackChanged.emit()
        self.stateChanged.emit()
        self.timelineChanged.emit()

    @Slot(int, QImage, bytes, QImage)
    def _still_ready(self, epoch: int, image: QImage, digest: bytes, thumbnail: QImage) -> None:
        if epoch != self._epoch or not self.is_image or not self._active:
            return
        if image.isNull():
            if track := self.current:
                source = (
                    MediaSource() if isinstance(track, RenderedStill) else MediaSource.classify(track.path)
                )
                source.failed("image.failed")
            self._state, self._error = "error", "image"
            self._engine.command(epoch, "stop")
            self.stateChanged.emit()
            return
        assert self._queue
        self._digest = digest
        self._still_size = image.width(), image.height()
        self._applied = self._prepared(self._queue.tracks[self._queue.index].framing)
        self._engine.submit_frame(epoch, image)
        if epoch != self._epoch or not self._active:
            return
        self.stillLoaded.emit(epoch, image, self._applied)
        if not thumbnail.isNull() and epoch == self._epoch and self._active:
            self.pageThumbnail.emit(self.index, thumbnail)

    def _prepared(self, transform: ImageTransform) -> ImageTransform:
        return transform.adjusted(self._still_size, self._geometry.aspect_ratio(), constrain=True)

    @Slot(int, object, bool)
    def project(self, epoch: int, target: ImageTransform, animate: bool) -> None:
        if self.is_image and self._active and self._epoch == epoch:
            self._applied = target
            self._engine.command(
                epoch, "framing", zoom=target.zoom, x=target.norm_x, y=target.norm_y, animate=animate
            )
            self.reframed.emit(target)

    def skip(self, offset: int) -> None:
        if not self.allow_manual_projection_change():
            return
        self.cancel_selection()
        if self._queue:
            self._queue.select(self._queue.index + offset)
            self._open()

    @Slot(int)
    def toggle(self, index: int) -> None:
        if not self._queue or not 0 <= index < len(self._queue.tracks):
            return
        if index == self.index and self.transport_blocked:
            return
        replace = index != self._queue.index or not self._active
        if replace and not self.allow_manual_projection_change():
            return
        self.cancel_selection()
        if replace:
            replay = index == self.index and self._start_policy.announcement is Announcement.ENDED
            self._queue.select(index)
            self._open(reason=OpenReason.REPLAY if replay else OpenReason.NAVIGATION)
        elif self.timed:
            policy = self._start_policy
            if not policy.suppressed:
                self._engine.command(self._epoch, "pause" if self.playing else "play")
                return
            if policy.announcement is Announcement.WAITING_FOR_PLAY:
                policy.announcement = Announcement.LEAD_IN
                policy.pause_regular = False
            else:
                self._finish_announcement(rewind=True)
            self._engine.command(self._epoch, "play")
            self.stateChanged.emit()

    def resolve_video_hold(self, epoch: int, success: bool) -> bool:
        """Accept one result for the current hold, even before the first paused sample."""
        policy = self._start_policy
        if epoch != self._epoch or policy.hold is not Hold.WAITING or not self._active:
            return False
        policy.hold = Hold.RESOLVED
        policy.pause_regular |= not success
        if self._state == "paused":
            self._release_hold()
            self.stateChanged.emit()
        return True

    def _release_hold(self) -> None:
        policy = self._start_policy
        policy.hold = Hold.OFF
        if not policy.paused:
            self._engine.command(self._epoch, "play")

    def _finish_announcement(self, *, rewind: bool) -> None:
        if rewind:
            self._engine.command(self._epoch, "seek", position=0)
        self._start_policy.announcement = Announcement.OFF
        self._engine.command(self._epoch, "volume", volume=self._volume)

    def _update_start(self) -> bool:
        """Apply the decoder sample before publishing command availability."""
        policy = self._start_policy
        if self._state in ("error", "stopped"):
            self._start_policy = PlaybackStart()
            return True
        changed = False
        if policy.suppressed and 0 < self._duration <= MIN_DURATION_MS:
            # At EOF the decoder can no longer seek. Wait for the terminal sample.
            if self._position >= self._duration:
                return False
            started = policy.hold is Hold.OFF and policy.announcement is not Announcement.WAITING_FOR_PLAY
            ready = policy.announcement is Announcement.READY
            if started and policy.pause_regular:
                self._engine.command(self._epoch, "pause")
            self._finish_announcement(rewind=started and (policy.pause_regular or self._position > 0))
            if ready and not policy.pause_regular:
                self._engine.command(self._epoch, "play")
            changed = True
        if policy.hold is Hold.RESOLVED and self._state == "paused":
            self._release_hold()
            return True
        if (
            policy.hold is Hold.OFF
            and policy.announcement is Announcement.LEAD_IN
            and self._position >= LEAD_IN_MS
        ):
            policy.announcement = Announcement.READY
            self._engine.command(self._epoch, "pause")
            return True
        return changed

    @Slot(float)
    def seek(self, position: float) -> None:
        if self.timed and self._active and self._duration and not self.seek_blocked and isfinite(position):
            self._engine.command(self._epoch, "seek", position=round(max(0, min(position, self._duration))))

    def stop(self) -> None:
        self.cancel_selection()
        if not self.timed:
            self._clear()
        else:
            self._stop()

    def _stop(self) -> None:
        if not self.has_session:
            return
        self._stills.cancel()
        self._digest = b""
        self._start_policy = PlaybackStart()
        self.sourceReleasing.emit()
        active = self.has_source
        self._state = "stopped"
        self._publish_audio(silent=False)
        self._video_size = QSize()
        self._position = self._duration = 0
        self._error = ""
        if active:
            self._engine.command(self._epoch, "stop")
        self.stateChanged.emit()
        self.timelineChanged.emit()

    @Slot()
    def close_session(self) -> None:
        self.cancel_selection()
        self._clear()

    def _clear(self) -> None:
        if self.has_session:
            epoch = self._epoch
            self._stop()
            if self._epoch != epoch:
                return
            self._presentation = None
            self._queue = None
            self.trackChanged.emit()

    def shutdown(self) -> None:
        if not self._retiring:
            self._retiring = True
            self.close_session()
            self._engine.shutdown()

    def wait_for_shutdown(self) -> None:
        """Final application teardown only, after queued delivery has stopped."""
        self.shutdown()
        self._builder.shutdown()
        self._stills.shutdown()
        if self._engine.running:
            self._engine.wait_for_shutdown()

    @Slot(str, str, int, int)
    def output(self, target_id: str, endpoint: str, width: int, height: int) -> None:
        """Bind a persistent audience output independently of the operator transport."""
        if not target_id or self._retiring:
            return
        if not endpoint:
            self.detach_output(target_id)
        elif width > 0 and height > 0:
            if target_id == protocol.EDITOR or len(target_id) > protocol.MAX_TARGET_LENGTH:
                self.outputFailed.emit(target_id, "invalid_target")
                return
            if target_id not in self._outputs and len(self._outputs) >= protocol.MAX_OUTPUTS:
                self.outputFailed.emit(target_id, "output_limit")
                return
            added = target_id not in self._outputs
            self._outputs.add(target_id)
            self._engine.command(
                self._epoch,
                "output",
                target=target_id,
                endpoint=endpoint,
                width=width,
                height=height,
                composed=self._composed_outputs,
            )
            if added:
                self.outputsChanged.emit()

    @Slot(str)
    def detach_output(self, target_id: str) -> None:
        if target_id in self._outputs:
            self._outputs.remove(target_id)
            self._engine.command(self._epoch, "output", target=target_id, endpoint="", width=0, height=0)
            self.outputsChanged.emit()

    @Slot(int, str, str)
    def _output_error(self, epoch: int, target: str, reason: str) -> None:
        if epoch == self._epoch and target in self._outputs:
            self._outputs.remove(target)
            self.outputsChanged.emit()
            self.outputFailed.emit(target, reason)

    @Slot(dict)
    def _update(self, message: dict) -> None:
        if message["epoch"] != self._epoch or not self.has_source:
            return
        state = message["state"]
        if not self.timed:
            if state == "ended":
                return
            if state in ("error", "stopped"):
                self._stills.cancel()
            size = QSize(message["videoWidth"], message["videoHeight"]) if state != "error" else QSize()
            if (state, size, message["error"]) != (self._state, self._video_size, self._error):
                self._state, self._video_size, self._error = state, size, message["error"]
                self.stateChanged.emit()
            return
        if state == "ended":
            self._state = state
            if self._start_policy.suppressed:
                # The decoder has retired its lease. Play will reopen this occurrence.
                self._start_policy = PlaybackStart(announcement=Announcement.ENDED)
                self._video_size = QSize()
                self._publish_audio(silent=False)
                self.stateChanged.emit()
                return
            if self._queue:
                previous = self.index
                if self._queue.advance(self._settings.data.options.loop):
                    self._open(reason=OpenReason.REPLAY if self.index == previous else OpenReason.NAVIGATION)
                else:
                    self._clear()
            return

        # Commit the whole sample before any observer can issue a command.
        timeline = message["position"], message["duration"]
        moved = timeline != (self._position, self._duration)
        self._position, self._duration = timeline

        video = (
            QSize(message["videoWidth"], message["videoHeight"])
            if state not in ("error", "stopped")
            else QSize()
        )
        changed = (state, video, message["error"]) != (self._state, self._video_size, self._error)
        if changed:
            self._state, self._video_size, self._error = state, video, message["error"]
        if state in ("paused", "playing"):
            self._transport_confirmed = True
        changed = self._update_start() or changed
        self._publish_audio(silent=message["audioSilent"])
        if changed:
            self.stateChanged.emit()
        if moved and message["epoch"] == self._epoch and self._state == state:
            self.timelineChanged.emit()
