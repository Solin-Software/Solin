"""Qt boundary for session preferences and the last submitted storage snapshot."""

from dataclasses import replace
from pathlib import Path
from threading import Event
from weakref import ref

from PySide6.QtCore import Property, QLocale, QObject, QThreadPool, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices

from solin.core.hosted_meeting.settings import HostedMeetingSettingsStore, RoomSettings
from solin.core.jw.quality import HEIGHTS
from solin.core.languages import LANGUAGES, resolve_locale
from solin.core.remote_control.settings import RemoteControlSettingsSnapshot

from ..automations.model import Automation
from ..meetings.model import Schedule
from ..obs.model import ObsSettings
from .model import (
    BIBLE_DEFAULT_THEME,
    BIBLE_THEMES,
    MONITOR_OVERRIDES,
    PANEL_FIELDS,
    RATES,
    BibleFont,
    BibleStyle,
    Changes,
    Options,
    ProfileData,
    WindowPlacement,
    normalize_browser_zoom,
    valid_dock,
    valid_linked_folder,
    valid_panel_order,
    valid_panel_size,
    valid_panel_tool,
    valid_screen_key,
    valid_share_coordinate,
    valid_sidebar_layout,
)


class _OpenFolder(QObject):
    """Keep the request alive independently of the profile while a provider responds."""

    finished = Signal(object, bool)

    def __init__(self, path: str):
        super().__init__()
        self.path = Path(path)
        self.cancelled = Event()

    @Slot()
    def cancel(self) -> None:
        self.cancelled.set()

    def run(self) -> None:
        try:
            available = not self.cancelled.is_set() and self.path.is_dir()
            if self.cancelled.is_set():
                return
            opened = available and QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.path)))
        except (OSError, ValueError):
            opened = False
        self.finished.emit(self, opened)


class Preferences(QObject):
    changed = Signal()
    languageChanged = Signal()
    themeChanged = Signal()
    volumeChanged = Signal()
    rateChanged = Signal()
    orderChanged = Signal()
    loopChanged = Signal()
    autoShareChanged = Signal()
    shareHotkeyChanged = Signal()
    sharePositionChanged = Signal()
    announceSongsChanged = Signal()
    startVideosPausedChanged = Signal()
    playbackProtectionChanged = Signal()

    @Property(bool, notify=playbackProtectionChanged)
    def playbackProtection(self) -> bool:
        return self.data.options.playback_protection

    @Slot(bool)
    def setPlaybackProtection(self, enabled: bool) -> None:
        if self._publish_options(replace(self.data.options, playback_protection=enabled)):
            self.playbackProtectionChanged.emit()

    def remember_publication(self, path: str) -> None:
        self._publish_options(replace(self.data.options, public_talk_path=path))

    scheduleChanged = Signal()
    meetingsAutoDownloadChanged = Signal()
    mediaLanguageChanged = Signal()
    videoQualityChanged = Signal()
    bibleStyleChanged = Signal()
    linkedFolderPathChanged = Signal()
    linkedFolderOpened = Signal(bool)
    monitorAllocationsChanged = Signal()
    windowedPreviewChanged = Signal()
    remoteChanged = Signal()
    roomChanged = Signal()
    zoomChanged = Signal()
    backgroundSongChanged = Signal()
    browserZoomChanged = Signal()
    panelSizesChanged = Signal()
    timerPanelChanged = Signal()
    mediaPanelChanged = Signal()
    panelOrderChanged = Signal()
    sidebarLayoutChanged = Signal()
    rightPanelToolChanged = Signal()
    bottomPanelToolChanged = Signal()
    automationChanged = Signal()
    obsChanged = Signal()

    def __init__(self, data: ProfileData, parent: QObject):
        super().__init__(parent)
        self._submitted = self.data = data
        self._opening: _OpenFolder | None = None
        self.frozen = False
        owner = ref(self)

        def publish_room(snapshot: RoomSettings) -> bool:
            prefs = owner()
            if prefs is not None and prefs._publish(replace(prefs.data, room=snapshot)):
                prefs.roomChanged.emit()
                return True
            return False

        self.room = HostedMeetingSettingsStore(data.room, data.schedule, publish=publish_room)

    @property
    def pending(self) -> bool:
        return self._submitted != self.data

    def take_changes(self) -> Changes:
        changes = Changes(self._submitted, self.data)
        self._submitted = self.data
        return changes

    def restore(self, failed: Changes) -> None:
        # Roll back only the checkpoint. Edits made during the write remain current.
        self._submitted = failed.before

    def _publish(self, data: ProfileData) -> bool:
        if self.frozen or data == self.data:
            return False
        self.data = data
        if data.room is not self.room.snapshot or data.schedule is not self.room.schedule():
            self.room.sync(data.room, data.schedule)
        self.changed.emit()
        return True

    def _publish_options(self, options: Options) -> bool:
        return self._publish(replace(self.data, options=options))

    def set_window(self, placement: WindowPlacement) -> None:
        if placement != self.data.window:
            self._publish(replace(self.data, window=placement))

    @property
    def remote_code(self) -> str:
        return self.data.remote_code

    @property
    def remote(self) -> RemoteControlSettingsSnapshot:
        return self.data.remote

    def set_remote(self, remote: RemoteControlSettingsSnapshot) -> bool:
        if not self._publish(replace(self.data, remote=remote)):
            return False
        self.remoteChanged.emit()
        return True

    @Property(str, notify=languageChanged)
    def language(self) -> str:
        return self.data.options.language

    @Slot(str)
    def setLanguage(self, value: str) -> None:
        # Preserve the effective JW language for profiles saved without a code.
        if self._publish_options(replace(self.data.options, language=value, media_language=self.media_code)):
            self.languageChanged.emit()

    @Property(int, notify=themeChanged)
    def theme(self) -> int:
        return self.data.options.theme

    @Slot(int)
    def setTheme(self, value: int) -> None:
        if self._publish_options(replace(self.data.options, theme=value)):
            self.themeChanged.emit()

    @Property(list, constant=True)
    def rates(self) -> list[float]:
        return list(RATES)

    @Property(float, notify=volumeChanged)
    def volume(self) -> float:
        return self.data.options.volume

    @Slot(float)
    def setVolume(self, value: float) -> None:
        if self._publish_options(replace(self.data.options, volume=value)):
            self.volumeChanged.emit()

    @Property(float, notify=rateChanged)
    def rate(self) -> float:
        return self.data.options.rate

    @Slot(float)
    def setRate(self, value: float) -> None:
        if self._publish_options(replace(self.data.options, rate=value)):
            self.rateChanged.emit()

    @Property(int, notify=orderChanged)
    def order(self) -> int:
        return self.data.options.play_order

    @Slot(int)
    def setOrder(self, value: int) -> None:
        if self._publish_options(replace(self.data.options, play_order=value)):
            self.orderChanged.emit()

    @Property(bool, notify=loopChanged)
    def loop(self) -> bool:
        return self.data.options.loop

    @Slot(bool)
    def setLoop(self, value: bool) -> None:
        if self._publish_options(replace(self.data.options, loop=value)):
            self.loopChanged.emit()

    @Property(bool, notify=autoShareChanged)
    def autoShare(self) -> bool:
        return self.data.options.auto_share

    @Slot(bool)
    def setAutoShare(self, enabled: bool) -> None:
        if self._publish_options(replace(self.data.options, auto_share=enabled)):
            self.autoShareChanged.emit()

    @Property(str, notify=shareHotkeyChanged)
    def shareHotkey(self) -> str:
        return self.data.options.share_hotkey

    @Slot(str)
    def setShareHotkey(self, value: str) -> None:
        if self._publish_options(replace(self.data.options, share_hotkey=value.strip())):
            self.shareHotkeyChanged.emit()

    @Property(int, notify=sharePositionChanged)
    def shareX(self) -> int:
        return self.data.options.share_x

    @Property(int, notify=sharePositionChanged)
    def shareY(self) -> int:
        return self.data.options.share_y

    @Slot(int, int)
    def setSharePosition(self, x: int, y: int) -> None:
        if not valid_share_coordinate(x) or not valid_share_coordinate(y):
            return
        if self._publish_options(replace(self.data.options, share_x=x, share_y=y)):
            self.sharePositionChanged.emit()

    @Property(bool, notify=announceSongsChanged)
    def announceSongs(self) -> bool:
        return self.data.options.announce_songs

    @Slot(bool)
    def setAnnounceSongs(self, enabled: bool) -> None:
        if self._publish_options(replace(self.data.options, announce_songs=enabled)):
            self.announceSongsChanged.emit()

    @Property(bool, notify=startVideosPausedChanged)
    def startVideosPaused(self) -> bool:
        return self.data.options.start_videos_paused

    @Slot(bool)
    def setStartVideosPaused(self, enabled: bool) -> None:
        if self._publish_options(replace(self.data.options, start_videos_paused=enabled)):
            self.startVideosPausedChanged.emit()

    @Property(bool, notify=meetingsAutoDownloadChanged)
    def meetingsAutoDownload(self) -> bool:
        return self.data.options.meetings_auto_download

    @Slot(bool)
    def setMeetingsAutoDownload(self, value: bool) -> None:
        if self._publish_options(replace(self.data.options, meetings_auto_download=value)):
            self.meetingsAutoDownloadChanged.emit()

    @property
    def interface_media_code(self) -> str:
        locale = self.data.options.language or QLocale.system().name()
        return LANGUAGES[resolve_locale(locale)].media_code

    @property
    def media_code(self) -> str:
        return self.data.options.media_language or self.interface_media_code

    @Property(str, notify=mediaLanguageChanged)
    def mediaLanguage(self) -> str:
        return self.media_code

    @Slot(str)
    def setMediaLanguage(self, value: str) -> None:
        if value and self._publish_options(replace(self.data.options, media_language=value)):
            self.mediaLanguageChanged.emit()

    @Property(str, notify=linkedFolderPathChanged)
    def linkedFolderPath(self) -> str:
        return self.data.options.linked_folder_path

    @Slot(str)
    def setLinkedFolderPath(self, path: str) -> None:
        if valid_linked_folder(path) and self._publish_options(
            replace(self.data.options, linked_folder_path=path)
        ):
            if self._opening:
                self._opening.cancel()
                self._opening = None
            self.linkedFolderPathChanged.emit()

    @Slot(QUrl)
    def selectLinkedFolder(self, url: QUrl) -> None:
        if url.isLocalFile() and (path := url.toLocalFile()):
            self.setLinkedFolderPath(path)

    @Slot()
    def openLinkedFolder(self) -> None:
        path = self.data.options.linked_folder_path
        if self.frozen or self._opening or not path:
            return
        self._opening = request = _OpenFolder(path)
        self.destroyed.connect(request.cancel)
        request.finished.connect(self._folder_opened)
        QThreadPool.globalInstance().start(request.run)

    @Slot(object, bool)
    def _folder_opened(self, request: _OpenFolder, opened: bool) -> None:
        if request is self._opening:
            self._opening = None
            self.linkedFolderOpened.emit(opened)

    @Property(list, constant=True)
    def videoQualities(self) -> list[int]:
        return list(HEIGHTS)

    @Property(int, notify=videoQualityChanged)
    def videoQuality(self) -> int:
        return self.data.options.video_quality

    @Slot(int)
    def setVideoQuality(self, value: int) -> None:
        try:
            options = replace(self.data.options, video_quality=value)
        except ValueError:
            return
        if self._publish_options(options):
            self.videoQualityChanged.emit()

    @property
    def bible_style(self) -> BibleStyle:
        options = self.data.options
        font = self.data.bible_font(options.bible_theme)
        return BibleStyle(
            font.theme, font.family, font.scale, options.bible_separate, reference=font.reference
        )

    def set_bible_style(
        self,
        *,
        theme: str | None = None,
        family: str | None = None,
        scale: int | None = None,
        separate: bool | None = None,
        reference: str | None = None,
    ) -> None:
        """Apply quick adjustments to the requested theme. Pagination belongs to the profile."""
        current = self.data.options
        try:
            options = replace(
                current,
                bible_theme=current.bible_theme if theme is None else theme,
                bible_separate=current.bible_separate if separate is None else separate,
            )
            previous = self.data.bible_font(options.bible_theme)
            font = BibleFont(
                options.bible_theme,
                previous.family if family is None else family,
                previous.scale if scale is None else scale,
                reference=previous.reference if reference is None else reference,
            )
        except ValueError:
            return
        fonts = self.data.bible_fonts
        if font != previous:
            fonts = tuple(item for item in fonts if item.theme != font.theme) + (font,)
        if self._publish(replace(self.data, options=options, bible_fonts=fonts)):
            self.bibleStyleChanged.emit()

    def forget_bible_theme(self, key: str) -> None:
        """Discard a deleted personal theme and its overrides in a single edit."""
        if key in BIBLE_THEMES:
            return
        options = self.data.options
        if options.bible_theme == key:
            options = replace(options, bible_theme=BIBLE_DEFAULT_THEME)
        fonts = tuple(font for font in self.data.bible_fonts if font.theme != key)
        if self._publish(replace(self.data, options=options, bible_fonts=fonts)):
            self.bibleStyleChanged.emit()

    def set_download_sort(self, value: str) -> bool:
        try:
            options = replace(self.data.options, download_sort=value)
        except ValueError:
            return False
        return self._publish_options(options)

    def set_windowed_preview(self, enabled: bool) -> None:
        if self._publish_options(replace(self.data.options, windowed_preview=enabled)):
            self.windowedPreviewChanged.emit()

    def monitor_owner(self, screen_key: str) -> str:
        return next((owner for key, owner in self.data.monitor_allocations if key == screen_key), "media")

    def set_monitor_owners(self, keys: tuple[str, ...], owner: str) -> bool:
        """Publish one atomic edit. Media is the default for every unassigned screen."""
        if not isinstance(keys, tuple) or not keys or not all(map(valid_screen_key, keys)):
            return False
        allocations = dict(self.data.monitor_allocations)
        if owner == "media":
            for key in keys:
                allocations.pop(key, None)
        elif owner in MONITOR_OVERRIDES:
            allocations.update(dict.fromkeys(keys, owner))
        else:
            return False
        if not self._publish(replace(self.data, monitor_allocations=tuple(allocations.items()))):
            return False
        self.monitorAllocationsChanged.emit()
        return True

    def set_framing(self, *, match: bool, constrain: bool) -> bool:
        return self._publish_options(
            replace(self.data.options, match_projection_aspect=match, constrain_to_frame=constrain)
        )

    def set_background_song(self, **changes: bool | int) -> bool:
        try:
            song = replace(self.data.background_song, **changes)
        except (TypeError, ValueError):
            return False
        if not self._publish(replace(self.data, background_song=song)):
            return False
        self.backgroundSongChanged.emit()
        return True

    def set_zoom(self, **changes: bool | int) -> bool:
        try:
            zoom = replace(self.data.zoom, **changes)
        except (TypeError, ValueError):
            return False
        if not self._publish(replace(self.data, zoom=zoom)):
            return False
        self.zoomChanged.emit()
        return True

    @Property(float, notify=browserZoomChanged)
    def browserZoom(self) -> float:
        return self.data.options.browser_zoom

    @Slot(float)
    def setBrowserZoom(self, value: float) -> None:
        zoom = normalize_browser_zoom(value)
        if self._publish_options(replace(self.data.options, browser_zoom=zoom)):
            self.browserZoomChanged.emit()

    @Property(dict, notify=panelSizesChanged)
    def panelSizes(self) -> dict[str, int]:
        options = self.data.options
        return {key: getattr(options, field) for key, field in PANEL_FIELDS.items()}

    @Slot(str, int)
    def setPanelSize(self, key: str, size: int) -> None:
        field = PANEL_FIELDS.get(key)
        if (
            field
            and valid_panel_size(size)
            and self._publish_options(replace(self.data.options, **{field: size}))
        ):
            self.panelSizesChanged.emit()

    @Property(bool, notify=timerPanelChanged)
    def timerInRail(self) -> bool:
        return self.data.options.timer_in_rail

    @Slot(bool)
    def setTimerInRail(self, enabled: bool) -> None:
        if self._publish_options(replace(self.data.options, timer_in_rail=enabled)):
            self.timerPanelChanged.emit()

    @Property(int, notify=timerPanelChanged)
    def timerDock(self) -> int:
        return self.data.options.timer_dock

    @Slot(int)
    def setTimerDock(self, dock: int) -> None:
        if valid_dock(dock) and self._publish_options(replace(self.data.options, timer_dock=dock)):
            self.timerPanelChanged.emit()

    @Property(bool, notify=mediaPanelChanged)
    def mediaInRail(self) -> bool:
        return self.data.options.media_in_rail

    @Slot(bool)
    def setMediaInRail(self, enabled: bool) -> None:
        if self._publish_options(replace(self.data.options, media_in_rail=enabled)):
            self.mediaPanelChanged.emit()

    @Property(int, notify=mediaPanelChanged)
    def mediaDock(self) -> int:
        return self.data.options.media_dock

    @Slot(int)
    def setMediaDock(self, dock: int) -> None:
        if valid_dock(dock, bottom=False) and self._publish_options(
            replace(self.data.options, media_dock=dock)
        ):
            self.mediaPanelChanged.emit()

    @Property(list, notify=panelOrderChanged)
    def panelOrder(self) -> list[str]:
        """Tool keys in the order of their docked tabs."""
        return self.data.options.panel_order.split()

    @Slot("QStringList")
    def setPanelOrder(self, keys: list[str]) -> None:
        order = " ".join(keys)
        if valid_panel_order(order) and self._publish_options(replace(self.data.options, panel_order=order)):
            self.panelOrderChanged.emit()

    @Property(str, notify=rightPanelToolChanged)
    def rightPanelTool(self) -> str:
        """Key of the tab last open in this panel."""
        return self.data.options.right_panel_tool

    @Slot(str)
    def setRightPanelTool(self, key: str) -> None:
        if valid_panel_tool(key) and self._publish_options(replace(self.data.options, right_panel_tool=key)):
            self.rightPanelToolChanged.emit()

    @Property(str, notify=bottomPanelToolChanged)
    def bottomPanelTool(self) -> str:
        """Key of the tab last open in this panel."""
        return self.data.options.bottom_panel_tool

    @Slot(str)
    def setBottomPanelTool(self, key: str) -> None:
        if valid_panel_tool(key) and self._publish_options(replace(self.data.options, bottom_panel_tool=key)):
            self.bottomPanelToolChanged.emit()

    @Property(list, notify=sidebarLayoutChanged)
    def sidebarLayout(self) -> list[str]:
        """Section and group keys in menu order. Empty while the menu follows the default order."""
        return self.data.options.sidebar_layout.split()

    @Slot("QStringList")
    def setSidebarLayout(self, entries: list[str]) -> None:
        layout = " ".join(entries)
        if valid_sidebar_layout(layout) and self._publish_options(
            replace(self.data.options, sidebar_layout=layout)
        ):
            self.sidebarLayoutChanged.emit()

    @Property(dict, notify=scheduleChanged)
    def schedule(self) -> dict:
        return self.data.schedule.as_map() if self.data.schedule else {}

    @Slot("QVariantMap")
    def setSchedule(self, value: dict) -> None:
        schedule = Schedule.from_map(value) if value else None
        if self._publish(replace(self.data, schedule=schedule)):
            self.scheduleChanged.emit()

    def set_automation(self, value: Automation) -> bool:
        if not self._publish(replace(self.data, automation=value)):
            return False
        self.automationChanged.emit()
        return True

    def set_obs(self, value: ObsSettings) -> bool:
        if not self._publish(replace(self.data, obs=value)):
            return False
        self.obsChanged.emit()
        return True
