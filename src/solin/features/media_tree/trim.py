"""Occurrence-local trim draft with a private decoder and operator-only GPU target."""

import math
import re
from dataclasses import dataclass, replace
from os.path import abspath
from pathlib import Path

from PySide6.QtCore import Property, QObject, QSize, QUrl, Signal, Slot

from solin.core.media.catalog import MediaCatalog
from solin.core.media.engine import TrimChannel
from solin.core.media.protocol import decode_trim_ms
from solin.core.media.remote import is_remote, valid_url

_TICKS = 10_000
_MINIMUM = 100 * _TICKS
_TIME = re.compile(r"(?:(?:(\d{1,9}):)?([0-5]?\d):)?([0-5]?\d)(?:[.,](\d{1,3}))?")


@dataclass(frozen=True, slots=True)
class _Trim:
    start: int = 0
    tail: int = 0
    base: int = 0

    @property
    def end(self) -> int:
        return self.base - self.tail


def _source(value: str, catalog: MediaCatalog | None) -> str:
    if is_remote(value):
        return value if valid_url(value) else ""
    if value.lower().startswith("file:"):
        value = QUrl(value).toLocalFile()
    if not value or "\0" in value:
        return ""
    path = Path(abspath(value))
    # A direct download path must go through the same supervisor lease as its URL.
    if (
        re.fullmatch("[a-fA-F0-9]{64}", path.stem)
        and path.parent.name.lower() == "media"
        and (catalog is None or path.parent != catalog.downloads)
    ):
        return ""
    return str(path)


class TrimEditor(QObject):
    """Own one draft at a time. Only Save crosses the persistence boundary."""

    # PySide accepts Qt type names here. The int overload would truncate persisted ticks.
    saveRequested = Signal(str, "qlonglong", "qlonglong", "qlonglong")  # pyright: ignore[reportArgumentType]
    stateChanged = Signal()
    rangeChanged = Signal()
    positionChanged = Signal()

    def __init__(self, parent: QObject, channel: TrimChannel, *, downloads: MediaCatalog | None = None):
        super().__init__(parent)
        self._downloads = downloads
        self._channel = channel
        channel.stateChanged.connect(self._update)
        channel.previewFailed.connect(self._preview_error)
        self._loaded = False
        self._shutdown = False
        self._epoch = 0
        self._key = self._title = self._source = self._checksum = ""
        self._duration = self._position = 0
        self._initial = self._draft = self._clip = _Trim()
        self._video = QSize()
        self._muted = True
        self._ready = self._failed = self._surface_failed = False
        self._playing = self._ended = False

    @Property(bool, notify=stateChanged)
    def active(self) -> bool:
        return bool(self._key)

    @Property(str, notify=stateChanged)
    def title(self) -> str:
        return self._title

    @Property(bool, notify=stateChanged)
    def ready(self) -> bool:
        return self._ready

    @Property(bool, notify=stateChanged)
    def failed(self) -> bool:
        return self._failed

    @Property(bool, notify=stateChanged)
    def previewFailed(self) -> bool:
        return self._surface_failed

    @Property(QSize, notify=stateChanged)
    def videoSize(self) -> QSize:
        return self._video

    @Property(int, notify=stateChanged)
    def epoch(self) -> int:
        return self._epoch

    @Property(bool, notify=stateChanged)
    def muted(self) -> bool:
        return self._muted

    @Property(bool, notify=stateChanged)
    def playing(self) -> bool:
        return self._playing

    @Property(float, notify=positionChanged)
    def positionMs(self) -> float:
        return self._position

    @Property(float, notify=rangeChanged)
    def durationMs(self) -> float:
        return self._duration / _TICKS

    @Property(float, notify=rangeChanged)
    def startMs(self) -> float:
        return self._draft.start / _TICKS

    @Property(float, notify=rangeChanged)
    def endMs(self) -> float:
        return self._draft.end / _TICKS

    @Property(bool, notify=rangeChanged)
    def canSave(self) -> bool:
        return self._ready and self._draft != self._initial

    def open(
        self,
        key: str,
        title: str,
        source: str,
        media_type: str,
        base_duration_ticks: int = 0,
        start_trim_ticks: int = 0,
        end_trim_ticks: int = 0,
        *,
        checksum: str = "",
    ) -> None:
        if self._shutdown or not key or media_type not in ("audio", "video"):
            return
        self.close()
        self._key, self._title = key, title
        self._source = _source(source, self._downloads)
        self._checksum = checksum
        values = base_duration_ticks, start_trim_ticks, end_trim_ticks
        if not self._source or any(type(t) is not int or not 0 <= t < 2**63 for t in values):
            self._fail()
            return
        self._duration = base_duration_ticks
        self._initial = self._draft = _Trim(start_trim_ticks, end_trim_ticks, base_duration_ticks)
        # The paused decoder probes unknown durations and confirms seek completion.
        self._load(_Trim(), 0, playing=False)
        self.rangeChanged.emit()

    def _load(self, clip: _Trim, position: int, *, playing: bool) -> None:
        self._loaded = True
        self._epoch += 1
        self._clip = clip
        self._ended = self._surface_failed = False
        self._playing = playing
        self._video = QSize()
        self._position = position
        offset = position - decode_trim_ms(clip.start)
        self._channel.open(
            self._epoch,
            self._source,
            start_trim_ticks=clip.start,
            end_trim_ticks=clip.tail,
            base_duration_ticks=clip.base,
            checksum=self._checksum,
        )
        if not playing:
            self._channel.command(self._epoch, "pause")
        if offset:
            self._channel.command(self._epoch, "seek", position=offset)
        if not self._muted:
            self._channel.command(self._epoch, "volume", volume=1.0)
        self.stateChanged.emit()
        self.positionChanged.emit()

    @property
    def _end_ms(self) -> int:
        return self._draft.end // _TICKS

    def _rebase(self, duration: int) -> bool:
        if not _MINIMUM <= duration < 2**63:
            return False
        # Keep sub-millisecond precision when the decoder confirms the stored duration.
        saved = self._initial
        if abs(saved.base - duration) < _TICKS:
            duration = saved.base
        if saved.base and saved.tail:
            if saved.end > duration or saved.end - saved.start < _MINIMUM:
                return False
            # At EOF only the original base and tail distinguish a fixed end from a free end.
            if saved.end < duration:
                saved = _Trim(saved.start, duration - saved.end, duration)
        else:
            saved = replace(saved, base=duration)
        self._duration = duration
        self._initial = saved
        self._draft = saved if saved.end - saved.start >= _MINIMUM else _Trim(base=duration)
        return True

    @Slot(dict)
    def _update(self, message: dict) -> None:
        if not self._loaded or message["epoch"] != self._epoch or self._ended:
            return
        state = message["state"]
        if state in ("error", "stopped") or (state == "ended" and not self._ready):
            self._fail()
            return
        if state == "ended":
            self._ended = True
            self._playing = False
            self._position = self._end_ms
            self._video = QSize()
            self.stateChanged.emit()
            self.positionChanged.emit()
            return
        if state not in ("paused", "playing") or (state == "playing") != self._playing:
            return
        if not self._ready:
            if not self._rebase(message["duration"] * _TICKS):
                self._fail()
                return
            self._ready = True
            self.rangeChanged.emit()
            if self._draft.start:
                self.seek(decode_trim_ms(self._draft.start))
                message = message | {"position": self._position}
        video = QSize(message["videoWidth"], message["videoHeight"])
        if video != self._video:
            self._video = video
            self.stateChanged.emit()
        position = decode_trim_ms(self._clip.start) + message["position"]
        if position != self._position:
            self._position = position
            self.positionChanged.emit()

    @Slot(int, str)
    def _preview_error(self, epoch: int, _reason: str) -> None:
        if self._loaded and epoch == self._epoch:
            self._surface_failed = True
            self.stateChanged.emit()

    @Slot(str, int, int)
    def preview(self, endpoint: str, width: int, height: int) -> None:
        if self._loaded and not self._video.isEmpty():
            self._channel.command(self._epoch, "preview", endpoint=endpoint, width=width, height=height)

    @Slot()
    def toggleMute(self) -> None:
        if self._loaded and self._ready:
            self._muted = not self._muted
            self._channel.command(self._epoch, "volume", volume=0.0 if self._muted else 1.0)
            self.stateChanged.emit()

    @Slot()
    def togglePlay(self) -> None:
        if not self._loaded or not self._ready:
            return
        if not self._playing:
            position = self._position
            if not decode_trim_ms(self._draft.start) <= position < self._end_ms - 1:
                position = decode_trim_ms(self._draft.start)
            # A terminal event releases the lease. Reopen even when replaying the same range.
            clip = self._draft if self._draft.start or self._draft.tail else _Trim()
            if self._ended or self._clip != clip:
                self._load(clip, position, playing=True)
                return
            if self._position != position:
                self.seek(position)
        self._playing = not self._playing
        self._channel.command(self._epoch, "play" if self._playing else "pause")
        self.stateChanged.emit()

    @Slot(float)
    def seek(self, position: float) -> None:
        if not self._ready or not self._loaded or not math.isfinite(position):
            return
        target = min(max(0, round(position)), self._duration // _TICKS - 1)
        if self._ended or self._clip.start or self._clip.tail:
            self._load(_Trim(), target, playing=False)
            return
        if self._playing:
            self.togglePlay()
        self._channel.command(self._epoch, "seek", position=target)
        self._position = target
        self.positionChanged.emit()

    @Slot(float, result=str)
    def formatTime(self, ms: float) -> str:
        seconds, fraction = divmod(round(max(0, ms)), 1000)
        minutes, seconds = divmod(seconds, 60)
        hours, minutes = divmod(minutes, 60)
        return (f"{hours:02}:" if hours else "") + f"{minutes:02}:{seconds:02}.{fraction:03}"

    def _parse(self, start: bool, text: str) -> int | None:
        match = _TIME.fullmatch(text.strip())
        if not match or not self._ready:
            return None
        hours, minutes, seconds, fraction = match.groups("")
        total = (int(hours or 0) * 60 + int(minutes or 0)) * 60 + int(seconds)
        ticks = (total * 1000 + int(fraction.ljust(3, "0"))) * _TICKS
        if start:
            return ticks if ticks + _MINIMUM <= self._draft.end else None
        return ticks if self._draft.start + _MINIMUM <= ticks <= self._duration else None

    @Slot(bool, str, result=bool)
    def validTime(self, start: bool, text: str) -> bool:
        return self._parse(start, text) is not None

    @Slot(bool, str, result=bool)
    def setTime(self, start: bool, text: str) -> bool:
        ticks = self._parse(start, text)
        if ticks is None:
            return False
        self._set_bound(start, ticks)
        return True

    @Slot(bool, float, result=float)
    def bound(self, start: bool, ms: float) -> float:
        if start:
            return max(0, min(round(ms), (self._draft.end - _MINIMUM) // _TICKS))
        return min(self._duration / _TICKS, max(round(ms), decode_trim_ms(self._draft.start + _MINIMUM)))

    @Slot(bool, float)
    def moveHandle(self, start: bool, ms: float) -> None:
        if self._ready and math.isfinite(ms):
            self._set_bound(start, round(self.bound(start, ms) * _TICKS))

    def _set_bound(self, start: bool, ticks: int) -> None:
        if start:
            self._draft = replace(self._draft, start=ticks)
        elif ticks != self._draft.end:
            self._draft = _Trim(self._draft.start, self._duration - ticks, self._duration)
        self.rangeChanged.emit()
        self.seek(decode_trim_ms(self._draft.start) if start else self._end_ms - 1)

    @Slot()
    def reset(self) -> None:
        if self._ready:
            self._draft = _Trim(base=self._duration)
            self.rangeChanged.emit()
            self.seek(0)

    @Slot()
    def save(self) -> None:
        if self.canSave:
            key, draft = self._key, self._draft
            self.close()
            self.saveRequested.emit(key, draft.start, draft.tail, draft.base)

    def _fail(self) -> None:
        self._failed = True
        self._stop()

    def _stop(self) -> None:
        loaded, self._loaded = self._loaded, False
        self._video = QSize()
        self._ready = self._playing = self._surface_failed = False
        self._muted = True
        if loaded:
            self._channel.command(self._epoch, "stop")
        self.stateChanged.emit()
        self.rangeChanged.emit()
        self.positionChanged.emit()

    @Slot()
    def close(self) -> None:
        if self.active:
            self._key = self._source = self._title = self._checksum = ""
            self._failed = False
            self._initial = self._draft = _Trim()
            self._position = self._duration = 0
            self._stop()

    def shutdown(self) -> None:
        self._shutdown = True
        self.close()
