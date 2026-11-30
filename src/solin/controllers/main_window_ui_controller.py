from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import os
from typing import Any, TYPE_CHECKING

from PySide6.QtCore import QObject, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..core.meetings.preparation import MeetingPreparationService
from ..widgets.navigation_shell import NavigationShell
from ..widgets.navigation_sidebar import NavigationSidebar
from ..ui.media_info import MediaInfoQueue, MediaInfoService
from ..widgets.meetings.widget import MeetingsWidget
from ..widgets.library_widget import LibraryWidget
from ..widgets.playlist.widget import PlaylistWidget
from ..widgets.projection.bar import ProjectionBar
from ..widgets.quick_access_toolbar import QuickAccessToolbar
from ..widgets.deferred_scenes_widget import DeferredScenesWidget
from ..widgets.deferred_talk_theme_widget import DeferredTalkThemeWidget
from ..widgets.settings_widget import SettingsWidget
from ..widgets.timer_widget import TimerWidget
from .lazy_page_controller import (
    LazyPageContext,
    LazyPageController,
    LazyPageHandlers,
)
from .main_window_nav import MainPage
from .navigation_controller import NavigationController
from .ui_preparation_coordinator import UiPreparationCoordinator
from ..ui.async_load import AsyncLoadHandle
from .lazy_page_controller import load_browser_widget_type

if TYPE_CHECKING:
    from ..core.media.browser_downloads import BrowserDownloadService
    from ..core.network.browser_images import BrowserImageFetchService
    from .projection_playback_operations import ProjectionPlaybackOperations


@dataclass(frozen=True, slots=True)
class MainWindowUiContext:
    parent: QWidget
    event_filter: QObject
    set_central_widget: Callable[[QWidget], None]
    active_profile_id: str
    active_profile_name: str
    translate: Callable[[str], str]
    lang_manager: Any
    notifications: Any
    profile_paths: Any
    projection_session: Any
    scene_runtime: Any
    program_recording: Any
    ptz_credentials: Any
    runtime_paths: Any
    media_cache_manager: Any
    media_tree_runtime: Any
    media_controller: Any
    screen_manager: Any
    obs_service: Any
    ndi_service: Any
    zoom_service: Any
    zoom_meetings: Any
    timer_hand_alert: Any
    app_settings: Any
    about_settings_factory: Callable[[QObject], Any]
    obs_settings: Any
    zoom_settings: Any
    auto_share_settings: Any
    auto_key_settings: Any
    media_settings: Any
    playback_protection: Any
    projection_playback: ProjectionPlaybackOperations
    browser_settings: Any
    meeting_schedule_settings: Any
    watched_folder_settings: Any
    remote_control_settings: Any
    remote_media_credentials: Any
    remote_timer_credentials: Any
    yeartext_settings: Any
    yeartext_service_factory: Callable[[QObject], Any]
    congregation_lookup_factory: Callable[[QObject], Any]
    font_manager: Any
    yearly_projection_text: Callable[[], tuple[str, str, str]]
    auto_share_accessibility_trusted: Callable[[], bool]
    background_song_settings: Any
    projection_playback_settings: Any
    talk_theme_settings: Any
    talk_theme_output_settings: Any
    projection_aspect_ratio_provider: Callable[[], Any]
    background_song_service: Any
    timer_bridge: Any
    playlist_storage_paths: Any
    playlist_repository: Any
    meeting_tree_store: Any
    meeting_linked_folder_sync: Any
    profile_media_store: Any
    jwpub_import_thread_factory: Any
    jwpub_selection_factory: Any
    document_conversion_service: Any
    clip_fetch_thread_factory: Any
    cache_scan_session_factory: Any
    cache_deletion_session_factory: Any
    qr_generation_session_factory: Any
    playlist_thumbnail_store: Any
    meeting_thumbnail_store: Any
    watched_folder_file_store: Any
    watched_folder_playlist_store: Any
    wifi_receive_server_factory: Callable[[QObject], Any]
    watched_folder_watcher_factory: Callable[[QObject], Any]
    playlist_cleanup_queue_factory: Callable[..., Any]
    jw_catalog_service_factory: Callable[[QObject], Any]
    jw_catalog_thumbnail_session_factory: Any
    jw_songs_store: Any
    jwpub_service_factory: Callable[[QObject], Any]
    memorial_service_factory: Callable[[QObject], Any]


@dataclass(frozen=True, slots=True)
class MainWindowUiHandlers:
    project_image: Callable[..., Any]
    project_video: Callable[..., Any]
    stop_projection: Callable[..., Any]
    project_tab_frame: Callable[..., Any]
    browser_media_destination: Callable[..., Any]
    wifi_media_received: Callable[..., Any]
    wifi_add_single: Callable[..., Any]
    wifi_add_all: Callable[..., Any]
    wifi_play: Callable[..., Any]
    monitor_manager_requested: Callable[..., Any]
    quick_obs_scene_change: Callable[..., Any]
    quick_obs_return_scene_change: Callable[..., Any]
    project_obs_stream: Callable[..., Any]
    profile_switch_requested: Callable[..., Any]


@dataclass(frozen=True, slots=True)
class MainWindowUiResources:
    stack: QStackedWidget
    lazy_pages: LazyPageController
    navigation: NavigationController
    preparation: UiPreparationCoordinator
    right_col: QWidget
    projection_bar: ProjectionBar
    library_widget: LibraryWidget
    settings_widget: SettingsWidget
    timer_widget: TimerWidget
    talk_theme_widget: DeferredTalkThemeWidget
    playlist_widget: PlaylistWidget
    meetings_widget: MeetingsWidget
    scenes_widget: DeferredScenesWidget
    quick_toolbar: QuickAccessToolbar
    navigation_shell: NavigationShell


@dataclass(frozen=True, slots=True)
class _PageResources:
    library_widget: LibraryWidget
    settings_widget: SettingsWidget
    timer_widget: TimerWidget
    talk_theme_widget: DeferredTalkThemeWidget
    playlist_widget: PlaylistWidget
    meetings_widget: MeetingsWidget
    scenes_widget: DeferredScenesWidget


class MainWindowUiController:
    """Builds the main-window widget tree from explicit UI dependencies."""

    def __init__(
        self,
        context: MainWindowUiContext,
        handlers: MainWindowUiHandlers,
        *,
        media_info_queue_factory: Callable[[QObject], MediaInfoQueue],
        media_info_service_factory: Callable[[QObject], MediaInfoService],
        browser_download_service_factory: Callable[[], BrowserDownloadService],
        browser_image_fetch_service_factory: Callable[[], BrowserImageFetchService],
    ) -> None:
        self._context = context
        self._handlers = handlers
        self._media_info_queue_factory = media_info_queue_factory
        self._media_info_service_factory = media_info_service_factory
        self._browser_download_service_factory = browser_download_service_factory
        self._browser_image_fetch_service_factory = browser_image_fetch_service_factory

    def build_ui(self) -> MainWindowUiResources:
        context = self._context
        right_col = QWidget()
        sidebar = NavigationSidebar(
            None,
            active_profile_id=context.active_profile_id,
            active_profile_name=context.active_profile_name,
            translate=context.translate,
            native_overlay=QGuiApplication.platformName() == "windows",
        )
        shell = NavigationShell(
            right_col,
            sidebar,
            translate=context.translate,
            dim_workspace=os.getenv("SOLIN_NAVIGATION_SCRIM") == "1",
            parent=context.parent,
        )
        context.set_central_widget(shell)
        self._mark_startup("main_sidebar_constructed")

        stack = QStackedWidget()
        stack.setObjectName("ContentArea")
        lazy_pages = self._build_lazy_pages(stack)
        pages = self._build_pages(stack, lazy_pages)
        right_col.setContentsMargins(0, 0, 0, 0)
        right_layout = QVBoxLayout(right_col)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)
        right_layout.addWidget(stack, stretch=1)
        self._mark_startup("main_stack_installed")

        bottom_bar, projection_bar = self._build_bottom_bar(right_col)
        self._mark_startup("projection_bar_constructed")
        right_layout.addWidget(bottom_bar)
        quick_toolbar = self._build_quick_toolbar(right_col)
        self._mark_startup("quick_toolbar_constructed")
        # The native ancestor contract must be established before the main
        # window handoff. Doing it later causes a visible one-frame stall when
        # Chromium creates its first child surface.
        self._prime_native_cursor_hosts(shell, right_col, stack)
        browser_preparation = AsyncLoadHandle(
            load_browser_widget_type,
            lazy_pages.set_browser_widget_type,
            context.parent,
            thread_name_prefix="solin-browser-import",
        )
        lazy_pages.set_browser_preparation(browser_preparation)
        on_demand_tasks = {
            -1: projection_bar.overlay_preparation_handle,
            -2: quick_toolbar.preparation_handle,
            int(MainPage.LIBRARY): pages.library_widget.qml_load_handle,
            int(MainPage.TIMER): pages.timer_widget.qml_load_handle,
            int(MainPage.TALK_THEME): pages.talk_theme_widget.preparation_handle,
            int(MainPage.SETTINGS): pages.settings_widget.qml_load_handle,
            int(MainPage.PLAYLISTS): pages.playlist_widget.preparation_handle,
        }
        on_demand_tasks[int(MainPage.SCENES)] = pages.scenes_widget.preparation_handle
        preparation = UiPreparationCoordinator(
            {
                -4: quick_toolbar.qml_load_handle,
                int(MainPage.MEETINGS): pages.meetings_widget.preparation_handle,
                int(MainPage.BROWSER): browser_preparation,
            },
            context.parent,
            on_demand_tasks=on_demand_tasks,
        )
        navigation = NavigationController(
            stack,
            lazy_pages,
            shell=shell,
            projection_bar=projection_bar,
            quick_toolbar=quick_toolbar,
            prepare_page=preparation.prioritize,
            back_pages=(pages.meetings_widget, pages.playlist_widget, pages.settings_widget),
        )
        lazy_pages.set_browser_installed_callback(navigation.update_quick_toolbar_browser_style)
        stack.currentChanged.connect(sidebar.set_current_page)
        sidebar.page_requested.connect(navigation.activate_page)
        sidebar.profile_requested.connect(shell.close_for_navigation)
        sidebar.profile_requested.connect(self._handlers.profile_switch_requested)
        stack.setCurrentIndex(int(MainPage.MEETINGS))
        navigation.update_quick_toolbar_browser_style()
        right_col.installEventFilter(context.event_filter)

        return MainWindowUiResources(
            stack=stack,
            lazy_pages=lazy_pages,
            navigation=navigation,
            preparation=preparation,
            right_col=right_col,
            projection_bar=projection_bar,
            library_widget=pages.library_widget,
            settings_widget=pages.settings_widget,
            timer_widget=pages.timer_widget,
            talk_theme_widget=pages.talk_theme_widget,
            playlist_widget=pages.playlist_widget,
            meetings_widget=pages.meetings_widget,
            scenes_widget=pages.scenes_widget,
            quick_toolbar=quick_toolbar,
            navigation_shell=shell,
        )

    @staticmethod
    def _mark_startup(name: str) -> None:
        from ..bootstrap.startup_timeline import startup_timeline

        startup_timeline().mark(name)

    def _build_lazy_pages(self, stack: QStackedWidget) -> LazyPageController:
        context = self._context
        handlers = self._handlers
        return LazyPageController(
            LazyPageContext(
                parent=context.parent,
                stack=stack,
                lang_manager=context.lang_manager,
                notifications=context.notifications,
                profile_paths=context.profile_paths,
                browser_settings=context.browser_settings,
                playback_protection=context.playback_protection,
                profile_media_store=context.profile_media_store,
                jwpub_import_thread_factory=context.jwpub_import_thread_factory,
                document_conversion_service=context.document_conversion_service,
                qr_generation_session_factory=context.qr_generation_session_factory,
                wifi_receive_server_factory=context.wifi_receive_server_factory,
                browser_download_service_factory=(self._browser_download_service_factory),
                browser_image_fetch_service_factory=(self._browser_image_fetch_service_factory),
                projection_aspect_ratio_provider=(context.projection_aspect_ratio_provider),
                media_info_service_factory=self._media_info_service_factory,
            ),
            LazyPageHandlers(
                project_image=handlers.project_image,
                project_video=handlers.project_video,
                stop_projection=handlers.stop_projection,
                project_tab_frame=handlers.project_tab_frame,
                browser_media_destination=handlers.browser_media_destination,
                wifi_media_received=handlers.wifi_media_received,
                wifi_add_single=handlers.wifi_add_single,
                wifi_add_all=handlers.wifi_add_all,
                wifi_play=handlers.wifi_play,
            ),
        )

    def _build_pages(
        self,
        stack: QStackedWidget,
        lazy_pages: LazyPageController,
    ) -> _PageResources:
        from ..bootstrap.startup_timeline import startup_timeline

        timeline = startup_timeline()
        context = self._context
        library_widget = LibraryWidget(
            context.lang_manager,
            context.media_cache_manager,
            context.jw_songs_store,
            context.runtime_paths.cache_dir,
            context.clip_fetch_thread_factory,
            context.cache_scan_session_factory,
            context.cache_deletion_session_factory,
            self._media_info_service_factory,
            defer_qml=True,
            parent=context.parent,
        )
        timeline.mark("page_library_constructed")
        settings_widget = SettingsWidget(
            context.lang_manager,
            context.screen_manager,
            obs_service=context.obs_service,
            ndi_service=context.ndi_service,
            app_settings=context.app_settings,
            about_settings_factory=context.about_settings_factory,
            obs_settings=context.obs_settings,
            zoom_settings=context.zoom_settings,
            auto_share_settings=context.auto_share_settings,
            auto_key_settings=context.auto_key_settings,
            media_settings=context.media_settings,
            playback_protection=context.playback_protection,
            meeting_schedule_settings=context.meeting_schedule_settings,
            watched_folder_settings=context.watched_folder_settings,
            remote_control_settings=context.remote_control_settings,
            remote_media_credentials=context.remote_media_credentials,
            remote_timer_credentials=context.remote_timer_credentials,
            qr_generation_session_factory=context.qr_generation_session_factory,
            yeartext_settings=context.yeartext_settings,
            yeartext_service_factory=context.yeartext_service_factory,
            congregation_lookup_factory=context.congregation_lookup_factory,
            auto_share_accessibility_trusted=context.auto_share_accessibility_trusted,
            background_song_settings=context.background_song_settings,
            defer_build=True,
            parent=context.parent,
        )
        timeline.mark("page_settings_constructed")
        timer_widget = TimerWidget(
            context.lang_manager,
            bridge=context.timer_bridge,
            defer_qml=True,
            parent=context.parent,
        )
        timeline.mark("page_timer_constructed")
        talk_theme_widget = DeferredTalkThemeWidget(
            context.lang_manager,
            profile_paths=context.profile_paths,
            notifications=context.notifications,
            projection_session=context.projection_session,
            settings=context.talk_theme_settings,
            output_settings=context.talk_theme_output_settings,
            parent=context.parent,
        )
        timeline.mark("page_theme_constructed")
        watched_folder = context.watched_folder_settings.path()
        playlist_widget = PlaylistWidget(
            context.lang_manager,
            media_ctrl=context.media_controller,
            watched_folder=watched_folder,
            notifications=context.notifications,
            playback_protection=context.playback_protection,
            profile_paths=context.profile_paths,
            document_conversion_service=context.document_conversion_service,
            storage_paths=context.playlist_storage_paths,
            playlist_repository=context.playlist_repository,
            profile_media_store=context.profile_media_store,
            jwpub_selection_factory=context.jwpub_selection_factory,
            playlist_thumbnail_store=context.playlist_thumbnail_store,
            watched_folder_file_store=context.watched_folder_file_store,
            watched_folder_playlist_store=context.watched_folder_playlist_store,
            watched_folder_watcher_factory=context.watched_folder_watcher_factory,
            playlist_cleanup_queue_factory=context.playlist_cleanup_queue_factory,
            media_cache_manager=context.media_cache_manager,
            media_tree_runtime=context.media_tree_runtime,
            jw_catalog_service_factory=context.jw_catalog_service_factory,
            jw_catalog_thumbnail_session_factory=(context.jw_catalog_thumbnail_session_factory),
            jw_songs_store=context.jw_songs_store,
            media_info_queue_factory=self._media_info_queue_factory,
            projection_aspect_ratio_provider=(context.projection_aspect_ratio_provider),
            defer_editor_qml=True,
            defer_build=True,
            parent=context.parent,
        )
        timeline.mark("page_playlist_constructed")
        meeting_publication_service = context.jwpub_service_factory(context.parent)
        meeting_publication_service.asset_changed.connect(
            context.media_cache_manager.notify_cached_threadsafe
        )
        meeting_preparation_service = MeetingPreparationService(
            meeting_publication_service,
            context.meeting_tree_store,
            context.media_cache_manager,
            parent=context.parent,
        )
        meetings_widget = MeetingsWidget(
            context.lang_manager,
            notifications=context.notifications,
            playback_protection=context.playback_protection,
            meeting_tree_store=context.meeting_tree_store,
            profile_media_store=context.profile_media_store,
            jwpub_import_thread_factory=context.jwpub_import_thread_factory,
            jwpub_selection_factory=context.jwpub_selection_factory,
            document_conversion_service=context.document_conversion_service,
            meeting_thumbnail_store=context.meeting_thumbnail_store,
            watched_folder_file_store=context.watched_folder_file_store,
            watched_folder_watcher_factory=context.watched_folder_watcher_factory,
            profile_paths=context.profile_paths,
            runtime_paths=context.runtime_paths,
            cache_manager=context.media_cache_manager,
            media_tree_runtime=context.media_tree_runtime,
            jw_catalog_service_factory=context.jw_catalog_service_factory,
            jw_catalog_thumbnail_session_factory=(context.jw_catalog_thumbnail_session_factory),
            jw_songs_store=context.jw_songs_store,
            media_settings=context.media_settings,
            meeting_linked_folder_sync=context.meeting_linked_folder_sync,
            publication_service=meeting_publication_service,
            preparation_service=meeting_preparation_service,
            active_media_paths_provider=lambda: tuple(
                path for path in (
                    context.media_controller.current_url,
                    context.media_controller.local_path,
                ) if path
            ),
            memorial_service_factory=context.memorial_service_factory,
            media_info_queue_factory=self._media_info_queue_factory,
            projection_aspect_ratio_provider=(context.projection_aspect_ratio_provider),
            parent=context.parent,
        )
        meetings_widget.assets_collection_requested.connect(
            meeting_publication_service.content_settled
        )
        timeline.mark("page_meetings_constructed")
        scenes_widget = DeferredScenesWidget(
            context.scene_runtime,
            recording=context.program_recording,
            credentials=context.ptz_credentials,
            notifications=context.notifications,
            parent=context.parent,
        )
        timeline.mark("page_scenes_constructed")
        meetings_widget.set_watched_folder(watched_folder)
        settings_widget.general.meetings_auto_download_toggled.connect(
            meetings_widget.set_automatic_download_enabled
        )

        stack.addWidget(library_widget)
        stack.addWidget(meetings_widget)
        stack.addWidget(lazy_pages.placeholder())
        stack.addWidget(timer_widget)
        stack.addWidget(talk_theme_widget)
        stack.addWidget(settings_widget)
        stack.addWidget(playlist_widget)
        stack.addWidget(lazy_pages.placeholder())
        stack.addWidget(scenes_widget)

        return _PageResources(
            library_widget=library_widget,
            settings_widget=settings_widget,
            timer_widget=timer_widget,
            talk_theme_widget=talk_theme_widget,
            playlist_widget=playlist_widget,
            meetings_widget=meetings_widget,
            scenes_widget=scenes_widget,
        )

    def _build_bottom_bar(self, right_col: QWidget) -> tuple[QFrame, ProjectionBar]:
        context = self._context
        bar = QFrame()
        bar.setObjectName("StatusBar")
        bar.setFixedHeight(48)
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        projection_bar = ProjectionBar(
            context.media_controller,
            playback_settings=context.projection_playback_settings,
            playback=context.projection_playback,
            profile_paths=context.profile_paths,
            profile_media_store=context.profile_media_store,
            media_cache_dir=context.media_cache_manager.media_cache_dir,
            media_info_queue_factory=self._media_info_queue_factory,
            projection_aspect_ratio_provider=context.projection_aspect_ratio_provider,
            font_manager=context.font_manager,
            yearly_text_provider=context.yearly_projection_text,
            lang_manager=context.lang_manager,
            container=right_col,
        )
        projection_bar.setFixedHeight(48)
        projection_bar.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Fixed,
        )
        projection_bar.setStyleSheet("QFrame#StatusBar { border: none; background: transparent; }")
        layout.addWidget(projection_bar)
        return bar, projection_bar

    def _build_quick_toolbar(
        self,
        right_col: QWidget,
    ) -> QuickAccessToolbar:
        context = self._context
        handlers = self._handlers
        toolbar = QuickAccessToolbar(
            context.obs_service,
            context.zoom_service,
            right_col,
            obs_settings=context.obs_settings,
            auto_key_settings=context.auto_key_settings,
            app_settings=context.app_settings,
            background_song_service=context.background_song_service,
            scene_runtime=context.scene_runtime,
            program_recording=context.program_recording,
            timer_hand_alert=context.timer_hand_alert,
        )
        toolbar.monitor_clicked.connect(handlers.monitor_manager_requested)
        toolbar.obs_scene_change.connect(handlers.quick_obs_scene_change)
        toolbar.obs_return_scene_change.connect(handlers.quick_obs_return_scene_change)
        toolbar.obs_stream_requested.connect(handlers.project_obs_stream)
        toolbar.zoom_before_meeting_requested.connect(context.zoom_meetings.request_before_meeting)
        toolbar.zoom_meeting_start_requested.connect(context.zoom_meetings.request_meeting_start)
        toolbar.zoom_after_meeting_requested.connect(context.zoom_meetings.request_after_meeting)
        toolbar.zoom_background_song_link_toggled.connect(context.zoom_meetings.set_linked)
        context.zoom_meetings.link_changed.connect(toolbar.set_zoom_song_link)
        context.zoom_meetings.refresh_link()
        toolbar.show()
        toolbar.reposition()
        return toolbar

    @staticmethod
    def _prime_native_cursor_hosts(
        central: QWidget,
        right_col: QWidget,
        stack: QStackedWidget,
    ) -> None:
        platform = QGuiApplication.platformName()
        if platform == "windows":
            # Qt also makes siblings of native widgets native. Keep that
            # promotion inside the content tree so the caption stays part
            # of the top-level window's non-client hit testing.
            central.setAttribute(Qt.WidgetAttribute.WA_DontCreateNativeAncestors)
        elif platform == "cocoa" and (workspace := right_col.parentWidget()) is not None:
            # Keep the browser and any other native descendants in the
            # workspace below the drawer's AppKit scrim.
            workspace.winId()

        for widget in (right_col, stack):
            widget.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, True)
            widget.setAttribute(Qt.WidgetAttribute.WA_DontCreateNativeAncestors, True)
            widget.winId()
