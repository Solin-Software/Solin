"""Profile-scoped services owned by the Qt Quick workspace."""

from __future__ import annotations

from contextlib import ExitStack
import logging

from PySide6.QtCore import QObject, Property

from solin.core.foundation.runtime_paths import ProfilePaths, RuntimePaths
from solin.core.i18n.manager import LanguageManager
from solin.core.profiles.settings import ProfileSettings
from solin.core.projection.result import ProjectionResult, ProjectionResultStatus
from solin.desktop.browser import create_browser_session

log = logging.getLogger(__name__)

class DesktopSession(QObject):
    def __init__(
        self, profile_id: str, organization: str, paths: RuntimePaths,
        language: LanguageManager, *, parent: QObject,
    ) -> None:
        super().__init__(parent)
        self._language = language
        self._runtime_paths = paths
        self._organization = organization
        self._cleanup = ExitStack()
        self._settings = ProfileSettings(profile_id, f"{organization}_{profile_id}")
        self._language.activate_profile(self._settings)
        self._paths = ProfilePaths.from_roots(
            data_dir=paths.data_dir, cache_dir=paths.cache_dir, profile_id=profile_id,
        )
        self._browser = create_browser_session(profile_id, runtime_paths=paths)
        self._browser.setParent(self)
        self._timer = None
        self._preferences = None
        self._media = None
        self._meetings = None
        self._playlists = None
        self._library = None
        self._talk_theme = None
        self._scenes = None
        self._projection = None
        self._outputs = None

    def close(self) -> None:
        self._cleanup.close()

    @Property(QObject, constant=True)
    def browser(self) -> QObject:
        return self._browser

    @Property(QObject, constant=True)
    def settings(self) -> QObject:
        if self._preferences is None:
            from solin.desktop.settings import create_settings_page_model

            self._preferences = create_settings_page_model(self._settings, self._language, parent=self)
            self._cleanup.callback(self._preferences.close)
        return self._preferences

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

    def _get_media(self):
        if self._media is None:
            from solin.bootstrap.media import MediaComposition

            paths = self._runtime_paths
            self._media = MediaComposition(self, paths.media_cache_dir, paths.thumb_cache_dir)
            self._cleanup.callback(self._media.shutdown)
            self._cleanup.callback(self._media.cache_manager.cancel_all)
        return self._media

    @Property(QObject, constant=True)
    def playlists(self) -> QObject:
        if self._playlists is None:
            from solin.core.playlists.storage import PlaylistRepository
            from solin.desktop.playlists import create_playlists_page_model

            repository = PlaylistRepository(self._paths.playlists_file)
            self._playlists = create_playlists_page_model(repository, parent=self)
            self._language.language_changed.connect(self._playlists.retranslate)
            self._cleanup.callback(self._playlists.close)
        return self._playlists

    @Property(QObject, constant=True)
    def meetings(self) -> QObject:
        if self._meetings is None:
            from solin.core.media.publication_assets import PublicationAssetStore
            from solin.core.meetings.asset_lifecycle import MeetingAssetLifecycle
            from solin.core.meetings.content_policy import MeetingContentPolicy
            from solin.core.meetings.jwpub_cache import JwpubChecksumStore
            from solin.core.meetings.publications import JwpubService
            from solin.core.meetings.tree_store import MeetingTreeStore
            from solin.desktop.meetings import create_meetings_page_model

            paths = self._runtime_paths
            cache_manager = self._get_media().cache_manager
            assets = PublicationAssetStore(paths.publication_assets_dir)
            policy = MeetingContentPolicy.from_defaults()
            lifecycle = MeetingAssetLifecycle(paths, assets, policy)
            with ExitStack() as cleanup:
                cleanup.callback(lifecycle.shutdown)
                cleanup.callback(lifecycle.register_profile_owner(self._settings.profile_id))
                store = MeetingTreeStore(self._paths.meeting_trees_file)
                service = JwpubService(
                    paths.jwpub_cache_dir, JwpubChecksumStore(paths.jwpub_cache_dir / "checksums.json"),
                    self, asset_store=assets, content_policy=policy,
                    protected_publication_sources=lifecycle.protected_publication_sources,
                )
                service.content_settled.connect(lifecycle.request_collection)
                with ExitStack() as opening:
                    opening.callback(service.shutdown)
                    self._meetings = create_meetings_page_model(
                        self._settings, self._language, store=store, publication_service=service,
                        cache_manager=cache_manager, parent=self,
                    )
                    opening.pop_all()
                cleanup.callback(self._meetings.close)
                self._cleanup.callback(cleanup.pop_all().close)
        return self._meetings

    @Property(QObject, constant=True)
    def library(self) -> QObject:
        if self._library is None:
            from solin.core.jw.songs import JWSongsStore
            from solin.desktop.library import create_library_page_model

            paths = self._runtime_paths
            media = self._get_media()
            songs = JWSongsStore(paths.cache_dir, self)
            self._cleanup.callback(songs.shutdown)
            self._library = create_library_page_model(
                self._language, paths, parent=self, cache_manager=media.cache_manager, songs_store=songs,
            )
            self._cleanup.callback(self._library.close)
        return self._library

    @Property(QObject, constant=True)
    def talkTheme(self) -> QObject:
        if self._talk_theme is None:
            from solin.core.foundation.constants import QSETTINGS_GLOBAL_APP
            from solin.core.foundation.settings_store import SettingsStore
            from solin.core.talk_theme.settings import TalkThemeOutputSettingsStore, TalkThemeSettingsStore
            from solin.desktop.theme import create_theme_session

            settings = SettingsStore.for_namespace(self._organization, QSETTINGS_GLOBAL_APP)
            self._talk_theme = create_theme_session(
                self._paths, output_settings=TalkThemeOutputSettingsStore(settings),
                color_settings=TalkThemeSettingsStore.for_profile_settings(self._settings),
                project=self._project_theme, parent=self,
            )
            self._language.language_changed.connect(self._talk_theme.retranslate)
            self._cleanup.callback(self._talk_theme.cancelRender)
        return self._talk_theme

    @Property(QObject, constant=True)
    def scenes(self) -> QObject:
        if self._scenes is None:
            from solin.core.i18n.scene_names import scene_seed_names
            from solin.core.projection.application import ProjectionSession
            from solin.core.scenes.libobs_engine import create_libobs_scene_engine
            from solin.desktop.scenes import create_scenes_page_model

            self._projection = ProjectionSession()
            self._scenes = create_scenes_page_model(
                self._paths, seed_names=scene_seed_names(), parent=self, projection=self._projection,
                engine=create_libobs_scene_engine(self._paths.images_dir),
            )
            self._cleanup.callback(self._scenes.close)
            self._language.language_changed.connect(self._scenes.retranslate)
        return self._scenes

    def _get_outputs(self):
        if self._outputs is None:
            from solin.desktop.outputs import create_desktop_outputs

            scenes = self.scenes
            runtime = scenes.runtime_controller
            if runtime is None:
                return None
            try:
                self._outputs = create_desktop_outputs(self._projection, runtime, parent=self)
            except (OSError, RuntimeError):
                log.exception("Could not open the desktop Program channels")
                return None
            self._cleanup.callback(self._outputs.close)
        return self._outputs

    @Property(QObject)
    def browserProgram(self) -> QObject | None:
        outputs = self._get_outputs()
        return outputs.browser_command if outputs is not None else None

    def _project_theme(self, title: str, data: bytes, metadata: dict[str, str]) -> ProjectionResult:
        outputs = self._get_outputs()
        if outputs is None:
            return ProjectionResult(ProjectionResultStatus.FAILED)
        if self._talk_theme is not None:
            self._talk_theme.set_projection_command(outputs.image)
        return outputs.image.start(title, data, metadata)
