"""Canonical navigation text sources for the main window chrome."""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from typing import cast

from PySide6.QtCore import QT_TRANSLATE_NOOP

from ..styles.icons import (
    ICON_CLAPPERBOARD,
    ICON_NAV_BROWSER,
    ICON_NAV_LIBRARY,
    ICON_NAV_MEETINGS,
    ICON_NAV_PLAYLIST,
    ICON_NAV_SETTINGS,
    ICON_NAV_THEME,
    ICON_NAV_TIMER,
    ICON_NAV_WIFI,
)


WINDOW_TITLE_SOURCE = cast(str, QT_TRANSLATE_NOOP("MainWindow", "Solin"))
SWITCH_PROFILE_SOURCE = cast(str, QT_TRANSLATE_NOOP("MainWindow", "Switch profile"))
COLLAPSE_SIDEBAR_SOURCE = cast(str, QT_TRANSLATE_NOOP("MainWindow", "Collapse sidebar"))
EXPAND_SIDEBAR_SOURCE = cast(str, QT_TRANSLATE_NOOP("MainWindow", "Expand sidebar"))


class MainPage(IntEnum):
    LIBRARY = 0
    MEETINGS = 1
    BROWSER = 2
    TIMER = 3
    TALK_THEME = 4
    SETTINGS = 5
    PLAYLISTS = 6
    WIFI = 7
    SCENES = 8


@dataclass(frozen=True, slots=True)
class NavigationItem:
    page: MainPage
    label: str
    icon: str
    footer: bool = False


NAV_ITEMS = (
    NavigationItem(MainPage.MEETINGS, cast(str, QT_TRANSLATE_NOOP("MainWindow", "Meetings")), ICON_NAV_MEETINGS),
    NavigationItem(MainPage.BROWSER, cast(str, QT_TRANSLATE_NOOP("MainWindow", "Browser")), ICON_NAV_BROWSER),
    NavigationItem(MainPage.SCENES, cast(str, QT_TRANSLATE_NOOP("MainWindow", "Scenes")), ICON_CLAPPERBOARD),
    NavigationItem(MainPage.TIMER, cast(str, QT_TRANSLATE_NOOP("MainWindow", "Timer")), ICON_NAV_TIMER),
    NavigationItem(MainPage.PLAYLISTS, cast(str, QT_TRANSLATE_NOOP("MainWindow", "Playlists")), ICON_NAV_PLAYLIST),
    NavigationItem(MainPage.LIBRARY, cast(str, QT_TRANSLATE_NOOP("MainWindow", "Library")), ICON_NAV_LIBRARY),
    NavigationItem(MainPage.TALK_THEME, cast(str, QT_TRANSLATE_NOOP("MainWindow", "Talk theme")), ICON_NAV_THEME),
    NavigationItem(MainPage.WIFI, cast(str, QT_TRANSLATE_NOOP("MainWindow", "Receive via Wi-Fi")), ICON_NAV_WIFI),
    NavigationItem(MainPage.SETTINGS, cast(str, QT_TRANSLATE_NOOP("MainWindow", "Settings")), ICON_NAV_SETTINGS, footer=True),
)
