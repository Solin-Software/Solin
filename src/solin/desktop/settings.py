"""Settings presentation for a Quick session with an activated language profile."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtCore import QCoreApplication, QObject, Property, Signal, Slot

from solin.core.foundation.settings_keys import SettingsKey
from solin.core.i18n.meeting_schedule import meeting_not_configured_label, meeting_weekday_names
from solin.core.meetings.schedule import (
    DEFAULT_MIDWEEK_TIME,
    DEFAULT_WEEKEND_TIME,
    MIDWEEK,
    UNCONFIGURED_WEEKDAY,
    WEEKEND,
    minutes_to_time_text,
    parse_time_text,
)
from solin.core.meetings.schedule_settings import MeetingScheduleSettingsStore
from solin.styles.themes.registry import THEMES, available_themes, get_theme, normalize_theme_id
from solin.version import VERSION

if TYPE_CHECKING:
    from solin.core.foundation.settings_store import ProfileAppSettingsStore
    from solin.core.i18n.manager import LanguageManager
    from solin.core.profiles.settings import ProfileSettings

log = logging.getLogger(__name__)
_REDUCE_MOTION = "desktop/sidebar/reduce_motion"
_MEETING_TIMES = {MIDWEEK: DEFAULT_MIDWEEK_TIME, WEEKEND: DEFAULT_WEEKEND_TIME}


def create_settings_page_model(
    settings: ProfileSettings,
    language: LanguageManager,
    *,
    parent: QObject,
) -> SettingsPageModel:
    """Use the host's language manager, already activated for this Quick profile."""
    return SettingsPageModel(
        settings.app_settings(),
        MeetingScheduleSettingsStore.for_profile_settings(settings),
        language,
        parent=parent,
    )


class SettingsPageModel(QObject):
    themeChanged = Signal()
    layoutChanged = Signal()
    languagesChanged = Signal()
    mediaLanguagesChanged = Signal()
    meetingScheduleChanged = Signal()
    errorChanged = Signal()

    def __init__(
        self,
        app_settings: ProfileAppSettingsStore,
        schedule_settings: MeetingScheduleSettingsStore,
        language: LanguageManager,
        *,
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self._settings = app_settings
        self._schedule = schedule_settings
        self._language = language
        self._media = language.jw_lang_service
        self._theme_id = normalize_theme_id(app_settings.app_theme_id())
        self._reduce_motion = bool(app_settings.settings.value(_REDUCE_MOTION, False, bool))
        self._languages = [
            {"value": code, "label": name} for code, name in language.available_languages()
        ]
        self._media_options: list[dict[str, str]] = []
        self._update_media_options()
        self._media_error = False
        self._started = False
        self._closed = False
        self._error = ""
        self._connections = (
            (language.language_changed, self._on_interface_language),
            (self._media.media_language_changed, self._on_media_language),
            (self._media.fetch_started, self._on_media_started),
            (self._media.fetch_failed, self._on_media_failed),
            (self._media.languages_ready, self._on_media_ready),
        )
        for signal, slot in self._connections:
            signal.connect(slot)

    @Property(str, notify=themeChanged)
    def themeId(self) -> str:
        return self._theme_id

    @Property("QVariantMap", notify=themeChanged)
    def palette(self) -> dict[str, object]:
        return get_theme(self._theme_id).qml_palette()

    @Property("QVariantList", notify=languagesChanged)
    def themeOptions(self) -> list[dict[str, str]]:
        labels = {
            "dark": QCoreApplication.translate("SettingsWidget", "Dark"),
            "light": QCoreApplication.translate("SettingsWidget", "Light"),
        }
        return [
            {"value": theme.id, "label": labels.get(theme.id, theme.display_name)}
            for theme in available_themes()
        ]

    @Property(bool, notify=layoutChanged)
    def reduceMotion(self) -> bool:
        return self._reduce_motion

    @Property(str, notify=languagesChanged)
    def interfaceLanguage(self) -> str:
        return self._language.current_code

    @Property("QVariantList", constant=True)
    def interfaceLanguageOptions(self) -> list[dict[str, str]]:
        return self._languages

    @Property(str, notify=mediaLanguagesChanged)
    def mediaLanguage(self) -> str:
        return self._media.media_api_code

    @Property("QVariantList", notify=mediaLanguagesChanged)
    def mediaLanguageOptions(self) -> list[dict[str, str]]:
        current = self.mediaLanguage
        options = [
            {
                "value": "",
                "label": QCoreApplication.translate("SettingsWidget", "(same as interface)"),
            }
        ]
        if current and self._media.get_language(current) is None:
            options.append({"value": current, "label": current})
        return options + self._media_options

    @Property(bool, notify=mediaLanguagesChanged)
    def mediaLanguagesLoading(self) -> bool:
        return self._media.is_loading

    @Property(bool, notify=mediaLanguagesChanged)
    def mediaLanguagesFailed(self) -> bool:
        return self._media_error

    @Property("QVariantList", notify=languagesChanged)
    def weekdayOptions(self) -> list[dict]:
        return [{"value": UNCONFIGURED_WEEKDAY, "label": meeting_not_configured_label()}] + [
            {"value": day, "label": label} for day, label in enumerate(meeting_weekday_names())
        ]

    @Property("QVariantMap", notify=meetingScheduleChanged)
    def meetings(self) -> dict[str, dict]:
        return {kind: self._meeting_values(kind) for kind in _MEETING_TIMES}

    @Property(str, constant=True)
    def version(self) -> str:
        return VERSION

    @Property(str, notify=errorChanged)
    def error(self) -> str:
        return self._error

    @Slot()
    def activate(self) -> None:
        if not self._started and not self._closed:
            self._started = True
            self._media.fetch_if_needed()

    @Slot()
    def refreshMediaLanguages(self) -> None:
        if not self._closed:
            self._media.force_refresh()

    @Slot(str)
    def setTheme(self, theme_id: str) -> None:
        if self._closed or theme_id not in THEMES or theme_id == self._theme_id:
            return
        if self._save(
            lambda: self._settings.settings.set_value(
                SettingsKey.APP_THEME,
                theme_id,
                checked=True,
            )
        ):
            self._theme_id = theme_id
            self.themeChanged.emit()

    @Slot(bool)
    def setReduceMotion(self, reduce: bool) -> None:
        if self._closed or reduce == self._reduce_motion:
            return
        if self._save(
            lambda: self._settings.settings.set_value(_REDUCE_MOTION, reduce, checked=True)
        ):
            self._reduce_motion = reduce
            self.layoutChanged.emit()

    @Slot(str)
    def setInterfaceLanguage(self, code: str) -> None:
        if not self._closed and any(option["value"] == code for option in self._languages):
            self._save(lambda: self._language.set_language(code))

    @Slot(str)
    def setMediaLanguage(self, code: str) -> None:
        if not self._closed and (not code or self._media.get_language(code) is not None):
            self._save(lambda: self._media.set_media_api_code(code))

    @Slot(str, int)
    def setMeetingDay(self, kind: str, day: int) -> None:
        if self._closed or kind not in _MEETING_TIMES or not UNCONFIGURED_WEEKDAY <= day <= 6:
            return
        current = self._meeting_values(kind)
        if current["day"] == day:
            return
        time = current["time"] if day != UNCONFIGURED_WEEKDAY else ""
        self._save_meeting(kind, day, time)

    @Slot(str, str, result=bool)
    def setMeetingTime(self, kind: str, text: str) -> bool:
        if self._closed or kind not in _MEETING_TIMES:
            return False
        current = self._meeting_values(kind)
        if current["day"] == UNCONFIGURED_WEEKDAY:
            return False
        parsed = parse_time_text(text)
        if parsed is None:
            self._set_error("invalidTime")
            return False
        time = minutes_to_time_text(parsed)
        if current["time"] == time:
            self._set_error("")
            return True
        return self._save_meeting(kind, current["day"], time)

    def _meeting_values(self, kind: str) -> dict:
        day, time = self._schedule.slot_values(kind)
        return {
            "day": day,
            "time": minutes_to_time_text(parse_time_text(time), _MEETING_TIMES[kind]),
        }

    def _save_meeting(self, kind: str, day: int, time: str) -> bool:
        if not self._save(lambda: self._schedule.set_slot(kind, day, time)):
            return False
        self.meetingScheduleChanged.emit()
        return True

    def _save(self, write: Callable[[], None]) -> bool:
        try:
            write()
        except (OSError, RuntimeError, ValueError):
            log.exception("Could not save a Quick setting")
            self._set_error("writeFailed")
            return False
        self._set_error("")
        return True

    def _set_error(self, error: str) -> None:
        if self._error != error:
            self._error = error
            self.errorChanged.emit()

    def _update_media_options(self) -> None:
        options = {}
        for item in self._media.languages:
            if not isinstance(item, dict):
                continue
            code = item.get("code")
            if not isinstance(code, str) or not code:
                continue
            name = item.get("name")
            label = item.get("vernacular")
            description = name if isinstance(name, str) else ""
            options[code] = {
                "value": code,
                "label": label if isinstance(label, str) and label else description or code,
                "description": description,
            }
        self._media_options = sorted(options.values(), key=lambda item: item["label"].casefold())

    @Slot(str)
    def _on_interface_language(self, _code: str) -> None:
        if not self._closed:
            self.languagesChanged.emit()
            self.mediaLanguagesChanged.emit()

    @Slot(str)
    def _on_media_language(self, _code: str) -> None:
        if not self._closed:
            self.mediaLanguagesChanged.emit()

    @Slot()
    def _on_media_started(self) -> None:
        if not self._closed:
            self._media_error = False
            self.mediaLanguagesChanged.emit()

    @Slot(str)
    def _on_media_failed(self, _message: str) -> None:
        if not self._closed:
            self._media_error = True
            self.mediaLanguagesChanged.emit()

    @Slot(list)
    def _on_media_ready(self, _languages: list) -> None:
        if not self._closed:
            self._update_media_options()
            self.mediaLanguagesChanged.emit()

    @Slot()
    def close(self) -> None:
        """Release subscriptions. The host owns and shuts down the language service."""
        if not self._closed:
            self._closed = True
            for signal, slot in self._connections:
                signal.disconnect(slot)
