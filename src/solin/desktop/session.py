"""Profile-scoped services owned by the Qt Quick workspace."""

from __future__ import annotations

from PySide6.QtCore import QObject, Property

from solin.core.foundation.runtime_paths import ProfilePaths, RuntimePaths
from solin.core.i18n.manager import LanguageManager
from solin.core.profiles.settings import ProfileSettings
from solin.desktop.browser import create_browser_session


class DesktopSession(QObject):
    def __init__(
        self, profile_id: str, organization: str, paths: RuntimePaths,
        language: LanguageManager, *, parent: QObject,
    ) -> None:
        super().__init__(parent)
        self._language = language
        self._settings = ProfileSettings(profile_id, f"{organization}_{profile_id}")
        self._paths = ProfilePaths.from_roots(
            data_dir=paths.data_dir, cache_dir=paths.cache_dir, profile_id=profile_id,
        )
        self._browser = create_browser_session(profile_id, runtime_paths=paths)
        self._browser.setParent(self)
        self._timer = None

    @Property(QObject, constant=True)
    def browser(self) -> QObject:
        return self._browser

    @Property(QObject, constant=True)
    def timer(self) -> QObject:
        if self._timer is None:
            from solin.desktop.timer import create_timer_page_model

            self._timer = create_timer_page_model(
                self._settings, self._paths, parent=self,
                time_format=lambda: self._language.time_with_seconds_format,
            )
            self._language.language_changed.connect(self._timer.retranslate)
        return self._timer
