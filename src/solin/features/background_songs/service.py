"""Profile-scoped background audio, independent of the operator queue and projection."""

from collections.abc import Callable
from datetime import datetime

from PySide6.QtCore import Property, QLocale, QObject, Qt, QTime, QTimer, Signal, Slot
from PySide6.QtGui import QGuiApplication

from solin.core.clock_text import clock_text
from solin.core.jw.music import MusicCollection
from solin.core.languages import media_language_label, resolve_locale
from solin.core.media.catalog import MediaCatalog

from ..meetings.occurrences import CLOCK_RECHECK_MS
from ..meetings.weeks import MeetingWeeks
from ..music.catalog import Section
from ..music.service import MusicLibrary
from ..playback.presenter import Playback
from ..profiles.preferences import Preferences
from .queue import SongQueue
from .recovery import Recovery
from .schedule import Window, today


class BackgroundSongs(QObject):
    enabledChanged = Signal()
    settingsChanged = Signal()
    changed = Signal()
    scheduledStopStarted = Signal(str)

    def __init__(
        self,
        settings: Preferences,
        music: MusicLibrary,
        catalog: MediaCatalog,
        player: Playback,
        weeks: MeetingWeeks,
        parent: QObject,
        *,
        now: Callable[[], datetime] = datetime.now,
    ):
        super().__init__(parent)
        self._settings = settings
        self._options = settings.data.background_song
        self._music = music
        self._player = player
        self._engine = player.engine
        self._now = now
        self._started = self._closed = self._frozen = False
        self._serial = self._active = 0
        self._requested = self._manual = self._playing = self._offline = False
        self._muted = bool(player.timed)
        self._queue = SongQueue()
        self._collection: MusicCollection | None = None
        self._title = self._url = ""
        self._window: Window | None = None
        self._suppressed: set[str] = set()
        self._notified: set[str] = set()
        self._wake = QTimer(self, singleShot=True)
        self._wake.setTimerType(Qt.TimerType.PreciseTimer)
        self._wake.timeout.connect(self.refresh)
        self._recovery = Recovery(catalog, self)
        self.tasks = self._recovery.tasks
        self._recovery.ready.connect(self.refresh)
        self._engine.backgroundChanged.connect(self._event)
        player.trackChanged.connect(self._foreground)
        settings.backgroundSongChanged.connect(self._configure)
        settings.scheduleChanged.connect(self.refresh)
        settings.languageChanged.connect(self.refresh)
        weeks.weeksChanged.connect(self.refresh)
        weeks.dayChanged.connect(self.refresh)
        music.changed.connect(self._catalog)
        music.tasks.idle.connect(self._catalog)
        app = QGuiApplication.instance()
        if isinstance(app, QGuiApplication):
            app.applicationStateChanged.connect(self.refresh)

    def start(self) -> None:
        if not self._started and not self._closed:
            self._started = True
            self._catalog()

    def freeze(self, frozen: bool) -> None:
        self._frozen = frozen
        self.refresh()

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._wake.stop()
            self._stop(0)
            self.changed.emit()

    @Property(bool, notify=enabledChanged)
    def enabled(self) -> bool:
        return self._options.enabled

    @Property(int, notify=settingsChanged)
    def volume(self) -> int:
        return self._options.volume

    @Property(int, notify=settingsChanged)
    def fadeSeconds(self) -> int:
        return self._options.fade_seconds

    @Property(int, notify=settingsChanged)
    def stopBeforeSeconds(self) -> int:
        return self._options.stop_before_seconds

    @Slot(bool)
    def setEnabled(self, value: bool) -> None:
        if not self._closed:
            self._settings.set_background_song(enabled=value)

    @Slot(int)
    def setVolume(self, value: int) -> None:
        if not self._closed:
            self._settings.set_background_song(volume=value)

    @Slot(int)
    def setFadeSeconds(self, value: int) -> None:
        if not self._closed:
            self._settings.set_background_song(fade_seconds=value)

    @Slot(int)
    def setStopBeforeSeconds(self, value: int) -> None:
        if not self._closed:
            self._settings.set_background_song(stop_before_seconds=value)

    @Property(bool, notify=changed)
    def requested(self) -> bool:
        return self._requested

    @Property(bool, notify=changed)
    def playing(self) -> bool:
        return self._playing

    @Property(str, notify=changed)
    def trackTitle(self) -> str:
        return self._title

    @Property(str, notify=changed)
    def fallbackLanguage(self) -> str:
        snapshot = self._music.snapshot(Section.AUDIO)
        if snapshot and snapshot.fallback and snapshot.collection:
            return media_language_label(snapshot.collection.key.language)
        return ""

    @Property(str, notify=changed)
    def stopTime(self) -> str:
        if not self._window or not self._window.stop_in_ms or self._window.key in self._suppressed:
            return ""
        point = self._window.cutoff
        locale = QLocale(resolve_locale(self._settings.data.options.language or QLocale.system().name()))
        return clock_text(locale, QTime(point.hour, point.minute, point.second))

    @property
    def _unavailable(self) -> bool:
        sections = self._music.available_sections
        return sections is not None and Section.AUDIO not in sections

    @property
    def _failed(self) -> bool:
        snapshot = self._music.snapshot(Section.AUDIO)
        if snapshot:
            return not self._queue and not snapshot.refreshing
        return self._music.language_unavailable

    @Property(str, notify=changed)
    def status(self) -> str:
        if self._unavailable:
            return "unavailable"
        if self._active and not self._requested:
            return "stopping"
        if self._playing:
            return "muted" if self._muted else "playing"
        if self._offline:
            return "offline"
        if self._failed:
            return "error"
        if self._recovery.pending:
            return "retrying"
        if self._window and not self._window.stop_in_ms:
            return "cutoff"
        if self._requested or not self._queue:
            return "loading"
        if self._window and self._window.key in self._suppressed:
            return "stopped"
        return "waiting" if self._settings.data.schedule else "ready"

    @Property(list, notify=changed)
    def availableCommands(self) -> list[str]:
        return self._commands()

    def _commands(self) -> list[str]:
        if not self._started or self._closed or self._frozen or not self.enabled or self._unavailable:
            return []
        if self._active and not self._requested:
            return []
        commands = ["background.stop"] if self._requested else []
        if self._window and not self._window.stop_in_ms:
            return commands
        if self._failed or self._offline:
            commands.append("background.retry")
        elif not self._requested:
            commands.append("background.start")
        if self._queue:
            commands.append("background.next")
        return commands

    @Slot(str, result=bool)
    def execute(self, key: str) -> bool:
        if key not in self._commands():
            return False
        window = self._today(self._now())
        if key == "background.stop":
            if window:
                self._suppressed.add(window.key)
            self._stop(self._options.fade_seconds * 1000)
        else:
            if window and not window.stop_in_ms:
                self.refresh()
                return False
            if window:
                self._suppressed.discard(window.key)
            self._offline = False
            self._manual = self._requested = True
            self._recovery.reset()
            if key == "background.next":
                self._clear_track()
            if not self._queue and self._failed:
                self._music.refresh(Section.AUDIO)
        self.refresh()
        return True

    @Slot()
    def _configure(self) -> None:
        previous, self._options = self._options, self._settings.data.background_song
        if previous.enabled != self.enabled:
            self.enabledChanged.emit()
            self._catalog()
        elif previous.volume != self._options.volume:
            if self._active and self._requested:
                self._engine.background_volume(self._active, self._options.volume / 100)
        else:
            self.refresh()
        self.settingsChanged.emit()

    @Slot()
    def _foreground(self) -> None:
        muted = bool(self._player.timed)
        if muted == self._muted or self._closed:
            return
        self._muted = muted
        # Foreground release must never raise the gain of an outgoing fade.
        if self._active and (muted or self._requested):
            self._engine.background_mute(self._active, muted)
            self.changed.emit()

    @Slot()
    def _catalog(self) -> None:
        if self._closed or not self._started:
            return
        snapshot = self._music.snapshot(Section.AUDIO) if self.enabled else None
        collection = snapshot.collection if snapshot else None
        if self._collection is not collection:
            if self._collection and (not collection or self._collection.key != collection.key):
                # A language switch invalidates the decoder and every pending retry.
                resume = self._requested and bool(self.enabled)
                manual = self._manual
                self._stop(0)
                self._requested, self._manual = resume, resume and manual
                self._queue.replace(None)
            self._collection = collection
            self._queue.replace(collection)
        if self._failed and not self._active:
            self._requested = self._manual = False
        self.refresh()

    def _today(self, now: datetime) -> Window | None:
        return today(
            self._settings.data.schedule, now, self._options.fade_seconds, self._options.stop_before_seconds
        )

    @Slot()
    def refresh(self) -> None:
        if self._closed or not self._started:
            return
        self._wake.stop()
        if not self.enabled or self._unavailable:
            self._window = None
            self._stop(0)
        else:
            self._evaluate(self._now())
        self.changed.emit()

    def _evaluate(self, now: datetime) -> None:
        previous, window = self._window, self._today(now)
        self._window = window
        if previous and (not window or previous.key != window.key) and self._requested:
            if previous.occurrence.starts_at.timestamp() <= now.timestamp():
                self._stop(0)
                if previous.on_time(now):
                    self._notify(previous)
            elif not self._manual and not window:
                self._stop(self._options.fade_seconds * 1000)

        if window:
            suppressed = window.key in self._suppressed
            delay = window.next_check(now, suppressed=suppressed)
            self._wake.start(min(CLOCK_RECHECK_MS, max(1, delay)))
            if not window.stop_in_ms:
                if self._requested:
                    self._scheduled_stop(window)
                elif self._active:
                    self._stop(0)
                return
            if (
                not suppressed
                and not self._offline
                and not self._frozen
                and not self._active
                and not self._failed
            ):
                self._requested = True

        if (
            self._requested
            and not self._active
            and self._queue
            and not self._frozen
            and not self._recovery.pending
        ):
            if window and not window.until_fade_ms:
                self._open(window.stop_in_ms)
                self._scheduled_stop(window, opening=True)
            else:
                self._open()
        elif window and not window.until_fade_ms and self._requested:
            if self._active or self._recovery.pending:
                self._scheduled_stop(window)
            elif previous and previous.key == window.key and previous.until_fade_ms:
                # A pending catalog can still arrive during the fade. Keep its remaining budget.
                self._notify(window)

    def _scheduled_stop(self, window: Window, *, opening: bool = False) -> None:
        self._suppressed.add(window.key)
        if opening:
            self._requested = self._manual = False
        else:
            self._stop(window.stop_in_ms, scheduled=True)
        self._notify(window)

    def _notify(self, window: Window) -> None:
        if window.key not in self._notified and not self._frozen:
            self._notified.add(window.key)
            self.scheduledStopStarted.emit(window.key)

    def _open(self, fade_ms: int | None = None) -> None:
        item = self._queue.take(self._recovery.preferred)
        self._serial += 1
        self._active = self._serial
        self._title, self._url = item.title, item.url
        self._playing = False
        self._engine.background_open(
            self._active, item.url, self._options.volume / 100, self._muted, fade_ms=fade_ms
        )

    def _stop(self, fade_ms: int, *, scheduled: bool = False) -> None:
        self._requested = self._manual = False
        self._recovery.reset()
        if self._active:
            if not self._playing and not scheduled:
                fade_ms = 0
            self._engine.background_stop(self._active, fade_ms)
            if not fade_ms:
                self._clear_track()

    def _clear_track(self) -> None:
        self._active = 0
        self._title = self._url = ""
        self._playing = False

    @Slot(int, str)
    def _event(self, serial: int, state: str) -> None:
        if self._closed or not self._active or serial != self._active:
            return
        if state == "playing":
            self._playing = True
            self._recovery.reset()
            self.changed.emit()
            return
        url = self._url
        self._clear_track()
        if state == "offline":
            self._offline = True
            self._requested = self._manual = False
        elif state == "error" and self._requested:
            self._recovery.failed(self._queue.urls, url)
        self.refresh()
