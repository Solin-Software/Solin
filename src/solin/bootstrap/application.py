import os
import logging
import sys
from functools import partial
from uuid import uuid4

from solin.core.foundation.qt_logging import (
    configure_qt_logging_rules,
    install_qt_message_handler,
)

configure_qt_logging_rules()

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt, QCoreApplication, QTimer

install_qt_message_handler()

# Pure constants only; no dependencies on paths or QApplication.
from solin.bootstrap.config import default_app_config
from solin.bootstrap.container import initialize_application_container
from solin.bootstrap.file_open import (
    ApplicationFileOpenRouter,
)

log = logging.getLogger(__name__)
from solin.core.foundation.resources import application_asset_path
from solin.bootstrap.profile_flow import wire_profile_switch
from solin.bootstrap.profile_handoff import wait_for_profile_handoff
from solin.bootstrap.runtime_args import RuntimeArgs, parse_runtime_args
from solin.bootstrap.single_instance import (
    SingleInstanceServer,
    try_forward_to_running,
)
from solin.core.foundation.constants import IPC_SERVER_NAME
from solin.core.profiles.application import ProfileRegistryLoadError
from solin.bootstrap.startup_timeline import startup_timeline
from solin.bootstrap.translations import prepare_application_catalogs


def _bind_source_credential_resolver(scene_engine, credentials) -> None:
    """Let the engine turn a stored credential reference into a login."""
    binder = getattr(scene_engine, "set_credential_resolver", None)
    if not callable(binder):
        return

    def resolve(reference: str):
        resolved = credentials.resolve(reference)
        if resolved is None:
            return None
        return resolved.username, resolved.password

    binder(resolve)


def _build_main_window_profile_settings(profile_settings):
    from solin.controllers.main_window_profile_settings import MainWindowProfileSettings
    from solin.core.ingest.watched_folder_settings import WatchedFolderSettingsStore
    from solin.core.integrations.automation.settings import (
        AutoKeySettingsStore,
        AutoShareSettingsStore,
        ControlShortcutSettingsStore,
        OBSSettingsStore,
        ZoomSettingsStore,
    )
    from solin.core.jw.background_song_settings import BackgroundSongSettingsStore
    from solin.core.jw.yeartext_settings import YeartextSettingsStore
    from solin.core.media.settings import (
        MediaSettingsStore,
        ProjectionPlaybackSettingsStore,
    )
    from solin.core.meetings.schedule_settings import MeetingScheduleSettingsStore
    from solin.core.timer.media_countdown_settings import (
        MediaCountdownSettingsStore,
    )
    from solin.core.network.browser_settings import BrowserSettingsStore
    from solin.core.projection.monitor_allocation import MonitorAllocationStore
    from solin.core.remote.notification_settings import NotificationSettingsStore
    from solin.core.remote_control.security import RemoteControlCredentialsStore
    from solin.core.remote_control.settings import RemoteControlSettingsStore
    from solin.core.hosted_meeting.settings import HostedMeetingSettingsStore
    from solin.core.talk_theme.settings import TalkThemeSettingsStore
    from solin.core.windowing.settings import WindowGeometrySettingsStore

    return MainWindowProfileSettings(
        app=profile_settings.app_settings(),
        media=MediaSettingsStore.for_profile_settings(profile_settings),
        browser=BrowserSettingsStore.for_profile_settings(profile_settings),
        obs=OBSSettingsStore.for_profile_settings(profile_settings),
        zoom=ZoomSettingsStore.for_profile_settings(profile_settings),
        hosted_meeting=HostedMeetingSettingsStore.for_profile_settings(profile_settings),
        auto_share=AutoShareSettingsStore.for_profile_settings(profile_settings),
        auto_key=AutoKeySettingsStore.for_profile_settings(profile_settings),
        projection_playback=ProjectionPlaybackSettingsStore.for_profile_settings(profile_settings),
        meeting_schedule=MeetingScheduleSettingsStore.for_profile_settings(profile_settings),
        media_countdown=(MediaCountdownSettingsStore.for_profile_settings(profile_settings)),
        watched_folder=WatchedFolderSettingsStore.for_profile_settings(profile_settings),
        yeartext=YeartextSettingsStore.for_profile_settings(profile_settings),
        background_song=BackgroundSongSettingsStore.for_profile_settings(profile_settings),
        monitor_allocation=MonitorAllocationStore.for_profile_settings(profile_settings),
        window_geometry=WindowGeometrySettingsStore.for_profile_settings(profile_settings),
        notification=NotificationSettingsStore.for_profile_settings(profile_settings),
        talk_theme=TalkThemeSettingsStore.for_profile_settings(profile_settings),
        remote_control=RemoteControlSettingsStore.create(profile_settings.app_settings()),
        remote_media_credentials=RemoteControlCredentialsStore.for_media(
            profile_settings.app_settings()
        ),
        remote_timer_credentials=RemoteControlCredentialsStore.for_timer(
            profile_settings.app_settings()
        ),
        control_shortcut=ControlShortcutSettingsStore.for_profile_settings(profile_settings),
    )


def _meeting_weekday_resolver(schedule_settings):
    from solin.core.meetings.schedule import UNCONFIGURED_WEEKDAY

    def weekday_for_pub_type(pub_type: str) -> int:
        schedule = schedule_settings.load()
        if pub_type == "mwb":
            weekday = schedule.midweek.weekday
        elif pub_type == "wt":
            weekday = schedule.weekend.weekday
        else:
            return UNCONFIGURED_WEEKDAY
        if 0 <= weekday <= 6:
            return weekday
        return UNCONFIGURED_WEEKDAY

    return weekday_for_pub_type


def _scene_seed_names():
    from solin.core.scenes.presets import SceneSeedNames

    return SceneSeedNames(
        content_source=QCoreApplication.translate("_Scenes", "Solin Content"),
        default_camera_source=QCoreApplication.translate("_Scenes", "Default camera"),
        no_signal_source=QCoreApplication.translate("_Scenes", "No signal background"),
        content_scene=QCoreApplication.translate("_Scenes", "Media"),
        camera_scene=QCoreApplication.translate("_Scenes", "Camera"),
        content_camera_pip_scene=QCoreApplication.translate("_Scenes", "Content + camera"),
        no_signal_scene=QCoreApplication.translate("_Scenes", "No signal"),
        content_layer=QCoreApplication.translate("_Scenes", "Solin Content"),
        camera_layer=QCoreApplication.translate("_Scenes", "Camera"),
        background_layer=QCoreApplication.translate("_Scenes", "Background"),
    )


def _build_scene_workspace(profile_paths):
    from solin.core.scenes.workspace import SceneWorkspaceService

    return SceneWorkspaceService(
        profile_paths,
        seed_names=_scene_seed_names(),
    )


def _import_main_window_class():
    timeline = startup_timeline()
    timeline.mark("main_window_import_started")
    from solin.main_window import MainWindow

    timeline.mark("main_window_imported")
    return MainWindow


def _prepare_profile_main_window(profile_paths, cancellation=None, *, asset_lifecycle=None):
    """Prepare code and fail-closed housekeeping before profile UI is mutable."""

    main_window_class = _import_main_window_class()
    if asset_lifecycle is not None:
        try:
            if cancellation is None:
                asset_lifecycle.maintain()
            else:
                cancellation.run_if_active(asset_lifecycle.maintain)
        except (OSError, UnicodeError, ValueError):
            log.warning("Publication image migration/collection deferred", exc_info=True)
    from solin.core.playlists.cleanup import (
        ProfileMaintenanceCancelled,
        ProfileMaintenanceService,
    )
    from solin.core.foundation.resource_lanes import ResourceLaneRegistry
    from solin.core.meetings.meeting_weeks import meeting_week_bounds
    from solin.core.meetings.tree_store import MeetingTreeStore
    from solin.core.playlists.storage import PlaylistRepository, PlaylistStoragePaths

    storage_paths = PlaylistStoragePaths(
        playlists_file=profile_paths.playlists_file,
        pending_deletions_file=profile_paths.pending_deletions_file,
    )
    lanes = ResourceLaneRegistry()
    meeting_tree_store = MeetingTreeStore(
        profile_paths.meeting_trees_file,
        resource_lanes=lanes,
    )
    playlist_repository = PlaylistRepository.from_paths(
        storage_paths,
        resource_lanes=lanes,
    )

    # Schema validation and migration are startup gates. Let failures reach the
    # async-load error boundary so the UI cannot mutate unsupported/corrupt data.
    playlist_repository.migrate_strict()
    meeting_tree_store.migrate_strict()
    scene_workspace = _build_scene_workspace(profile_paths)
    scene_workspace.close()

    try:
        maintenance = ProfileMaintenanceService(
            storage_paths=storage_paths,
            playlist_repository=playlist_repository,
            meeting_tree_store=meeting_tree_store,
            profile_paths=profile_paths,
            resource_lanes=lanes,
        )
        lanes.run(
            maintenance.resource_claim,
            lambda: maintenance.run(cancellation),
        )

        def prune_expired_trees() -> None:
            meeting_tree_store.prune_before(meeting_week_bounds()[0])

        if cancellation is None:
            prune_expired_trees()
        else:
            cancellation.run_if_active(prune_expired_trees)
    except ProfileMaintenanceCancelled:
        pass
    except Exception:  # noqa: BLE001 - best-effort cleanup boundary
        from solin.core.foundation.exception_logging import log_ignored_exception

        log_ignored_exception(__name__, "Pre-UI profile maintenance failed")
    return main_window_class


def _build_main_window_service_factories(
    lang_manager,
    runtime_paths,
    profile_settings,
    jwpub_checksum_store,
    installation_settings,
    application_maintenance,
    *,
    publication_assets,
    meeting_content_policy,
    meeting_asset_lifecycle,
    meeting_tree_store,
):
    startup_timeline().mark("service_factories_started")
    from solin.controllers.main_window_service_factories import (
        MainWindowServiceFactories,
    )
    from solin.core.foundation.identity import get_install_id
    from solin.core.foundation.thread_workers import ThreadedWorkerPool
    from solin.core.integrations.automation.obs import OBSWebSocketService
    from solin.core.integrations.automation.shortcuts import AutoKeyDispatcher
    from solin.core.integrations.automation.zoom.service import ZoomService
    from solin.core.integrations.ndi import NDIReceiverService
    from solin.core.jw.background_song_service import BackgroundSongService
    from solin.core.jw.congregation_lookup_service import CongregationLookupService
    from solin.core.jw.yeartext import YeartextService
    from solin.core.meetings.memorial import MemorialService
    from solin.core.meetings.publications import JwpubService

    install_id_provider = lambda: get_install_id(installation_settings)

    def create_about_settings(parent):
        from solin.core.foundation.constants import APP_VERSION
        from solin.core.remote.github_updates import GitHubReleases
        from solin.core.remote.release_target import current_release_target
        from solin.ui.qml.settings.about import AboutSettings

        return AboutSettings(
            installation_settings=installation_settings,
            history_client_factory=lambda cancelled: GitHubReleases(
                runtime_paths.cache_dir / "update-check", cancelled,
            ),
            language_code_provider=lambda: lang_manager.current_code,
            installed_version=APP_VERSION,
            target_provider=current_release_target,
            parent=parent,
        )

    def create_remote_services(parent):
        from typing import cast

        from PySide6.QtWidgets import QWidget
        from solin.controllers.remote_services_controller import (
            RemoteNotificationQueue as RemoteNotificationQueuePort,
            RemoteNotificationService,
            RemoteServicesController,
            RemoteUpdateService,
            UpdateDialogPresenter,
        )
        from solin.core.remote.notifications import NotificationService
        from solin.core.remote.update_download import UpdateDownloadWorker
        from solin.core.remote.update_installer import (
            UpdateInstaller,
            windows_installation_present,
            windows_auto_update_available,
        )
        from solin.core.remote.update_policy import UpdateInfo
        from solin.core.remote.updates import UpdateService
        from solin.ui.dialogs.notifications import RemoteNotificationQueue
        from solin.ui.dialogs.update import UpdateDialog

        def create_update_dialog(info):
            installer = UpdateInstaller(parent)
            closing_for_update = False
            dialog = UpdateDialog(
                cast(UpdateInfo, info), parent,
                downloader_factory=lambda update, owner: UpdateDownloadWorker(
                    update, owner, directory=runtime_paths.cache_dir / "updates",
                ),
                launch_installer=installer.start,
            )
            installer.failed.connect(dialog.installation_failed)

            def abort_abandoned_install(_result):
                if not closing_for_update:
                    installer.abort()

            dialog.finished.connect(abort_abandoned_install)

            def close_for_update():
                nonlocal closing_for_update
                # The visible shell owns close confirmation, geometry and runtime shutdown.
                closing_for_update = True
                installation_settings.set_pending_update_cleanup_path(dialog.downloaded_path)
                window = parent.window()
                if window.close():
                    installer.accept_shutdown()
                else:
                    closing_for_update = False
                    installation_settings.clear_pending_update_cleanup_path()
                    installer.abort()
                    dialog.installation_failed("Application close was cancelled.")

            installer.ready.connect(close_for_update)
            return cast(UpdateDialogPresenter, dialog)

        return RemoteServicesController(
            cast(QWidget, parent),
            notification_service=cast(
                RemoteNotificationService,
                NotificationService(
                    lang_manager,
                    profile_settings.notification,
                    install_id_provider,
                    parent,
                ),
            ),
            notification_queue=cast(
                RemoteNotificationQueuePort,
                RemoteNotificationQueue(lang_manager, parent),
            ),
            update_service=cast(
                RemoteUpdateService,
                UpdateService(
                    lambda: lang_manager.current_code,
                    installation_settings.update_channel,
                    runtime_paths.cache_dir / "update-check",
                    parent,
                    installed_windows_provider=windows_installation_present,
                    automatic_windows_provider=windows_auto_update_available,
                ),
            ),
            update_dialog_factory=create_update_dialog,
        )

    def create_publication_service(parent):
        service = JwpubService(
            runtime_paths.jwpub_cache_dir,
            jwpub_checksum_store,
            parent,
            asset_store=publication_assets,
            content_policy=meeting_content_policy,
            protected_publication_sources=meeting_asset_lifecycle.protected_publication_sources,
        )
        service.content_settled.connect(meeting_asset_lifecycle.request_collection)
        return service

    def create_memorial_service(parent):
        service = MemorialService(
            runtime_paths.jwpub_cache_dir,
            jwpub_checksum_store,
            parent,
            asset_store=publication_assets,
            content_policy=meeting_content_policy,
            protected_publication_sources=meeting_asset_lifecycle.protected_publication_sources,
            tree_store=meeting_tree_store,
        )
        service.content_settled.connect(meeting_asset_lifecycle.request_collection)
        return service

    factories = MainWindowServiceFactories(
        auto_key_dispatcher=AutoKeyDispatcher,
        obs_websocket=OBSWebSocketService,
        ndi_receiver=NDIReceiverService,
        zoom=partial(ZoomService, raised_hands_enabled=True),
        background_song=BackgroundSongService,
        yeartext=lambda parent: YeartextService(
            cache_file=runtime_paths.cache_dir / "yeartext_cache.json",
            parent=parent,
        ),
        congregation_lookup=CongregationLookupService,
        jwpub=create_publication_service,
        memorial=create_memorial_service,
        remote_services=create_remote_services,
        about_settings=create_about_settings,
        auto_share_workers=ThreadedWorkerPool,
        application_maintenance=application_maintenance,
    )
    startup_timeline().mark("service_factories_ready")
    return factories


def _build_main_window_runtime(
    lang_manager,
    runtime_paths,
    profile_paths,
    profile_settings,
    media,
    font_manager,
    jw_catalog_cache_paths,
    jw_songs_store,
    jwpub_checksum_store,
    installation_settings,
    application_maintenance,
    timer_session,
    active_profile,
    *,
    ensure_remote_code,
    talk_theme_output_settings,
    window_host,
    main_window_class=None,
    publication_assets,
    meeting_content_policy,
    meeting_asset_lifecycle,
):
    """Build application content for an already visible native window host."""
    timeline = startup_timeline()
    MainWindow = main_window_class or _import_main_window_class()
    from solin.core.meetings.tree_store import MeetingTreeStore
    from solin.core.meetings.linked_folder_sync import MeetingLinkedFolderSync
    from solin.core.media.profile_store import ProfileMediaStore
    from solin.core.media.thumbnail_store import ThumbnailStore
    from solin.core.media.cache_scan import CacheScanSessionFactory
    from solin.core.media.cache_delete import CacheDeletionSessionFactory
    from solin.core.jw.clip_fetch import ClipFetchThreadFactory
    from solin.core.jw.catalog_service import JWMediaCatalogService
    from solin.core.jw.jwpub_import_thread import JwpubImportThreadFactory
    from solin.core.jw.thumbnail_fetch import JWCatalogThumbnailSessionFactory
    from solin.core.rendering.document_conversion import DocumentConversionService
    from solin.core.ingest.watched_folder import WatchedFolderWatcher
    from solin.core.ingest.watched_folder_files import WatchedFolderFileStore
    from solin.core.ingest.watched_folder_playlists import WatchedFolderPlaylistStore
    from solin.ui.qr_generation import QrGenerationSessionFactory
    from solin.core.ingest.wifi_server import WifiReceiveServer
    from solin.core.playlists.cleanup import PlaylistCleanupQueue
    from solin.core.playlists.storage import (
        PendingDeletionRepository,
        PlaylistRepository,
        PlaylistStoragePaths,
    )
    from solin.core.foundation.resource_lanes import ResourceLaneRegistry
    from solin.core.scenes.libobs_engine import create_libobs_scene_engine
    from solin.core.scenes.ptz_runtime import create_ptz_runtime_services

    playlist_storage_paths = PlaylistStoragePaths(
        playlists_file=profile_paths.playlists_file,
        pending_deletions_file=profile_paths.pending_deletions_file,
    )
    resource_lanes = ResourceLaneRegistry()
    playlist_repository = PlaylistRepository.from_paths(
        playlist_storage_paths,
        resource_lanes=resource_lanes,
    )
    pending_deletion_repository = PendingDeletionRepository.from_paths(
        playlist_storage_paths,
        resource_lanes=resource_lanes,
    )

    def queue_pending_deletion(path: str) -> None:
        try:
            pending = pending_deletion_repository.load_strict()
        except (OSError, UnicodeError, TypeError, ValueError):
            from solin.core.foundation.exception_logging import log_ignored_exception

            log_ignored_exception(__name__, "Could not load pending deletions queue")
            return
        if path not in pending:
            pending.append(path)
            pending_deletion_repository.save(pending)

    meeting_tree_store = MeetingTreeStore(
        profile_paths.meeting_trees_file,
        resource_lanes=resource_lanes,
    )
    profile_media_store = ProfileMediaStore(
        profile_paths.embedded_dir,
        profile_paths.images_dir,
    )
    jwpub_import_thread_factory = JwpubImportThreadFactory(
        profile_paths.images_dir,
    )
    from solin.core.jw.public_talk_settings import PublicTalkSettingsStore
    from solin.ui.qml.jwpub_selection import JwpubSelectionFactory

    jwpub_selection_factory = JwpubSelectionFactory(
        PublicTalkSettingsStore.for_profile_settings(profile_settings),
    )
    document_conversion_service = DocumentConversionService(
        pdf_pages_dir=profile_paths.pdf_pages_dir,
        pptx_pages_dir=profile_paths.pptx_pages_dir,
        docx_pages_dir=profile_paths.docx_pages_dir,
    )

    def jw_catalog_service_factory(parent):
        return JWMediaCatalogService(jw_catalog_cache_paths, parent)

    jw_catalog_thumbnail_session_factory = JWCatalogThumbnailSessionFactory(
        jw_catalog_cache_paths,
    )
    clip_fetch_thread_factory = ClipFetchThreadFactory()
    cache_scan_session_factory = CacheScanSessionFactory(
        additional_items=(
            publication_assets.list_items
            if meeting_content_policy.keep_images_for_manual_cleanup else None
        ),
    )

    def remove_publication_asset(path: str) -> bool | None:
        if not publication_assets.owns(path):
            return None
        return publication_assets.remove(path)

    cache_deletion_session_factory = CacheDeletionSessionFactory(
        additional_remover=(
            remove_publication_asset
            if meeting_content_policy.keep_images_for_manual_cleanup else None
        ),
    )
    qr_generation_session_factory = QrGenerationSessionFactory()
    playlist_thumbnail_store = ThumbnailStore(profile_paths.thumb_cache_dir)
    meeting_thumbnail_store = ThumbnailStore(
        profile_paths.meeting_thumb_cache_dir,
    )
    watched_folder_file_store = WatchedFolderFileStore()
    watched_folder_playlist_store = WatchedFolderPlaylistStore()
    main_window_profile_settings = _build_main_window_profile_settings(profile_settings)
    scene_workspace = _build_scene_workspace(profile_paths)
    scene_engine = create_libobs_scene_engine(profile_paths.images_dir)
    ptz_services = create_ptz_runtime_services(active_profile.id)
    scene_workspace.set_credential_cleaner(ptz_services.credentials.delete)
    if scene_engine is not None:
        # A camera's stream login lives in the keyring, not in the scene document.
        # The engine client resolves it per hydrate and sends it beside the
        # document, so the secret never reaches disk or the graph-signature cache.
        _bind_source_credential_resolver(scene_engine, ptz_services.credentials)
    meeting_linked_folder_sync = MeetingLinkedFolderSync(
        _meeting_weekday_resolver(main_window_profile_settings.meeting_schedule)
    )
    main_window_service_factories = _build_main_window_service_factories(
        lang_manager,
        runtime_paths,
        main_window_profile_settings,
        jwpub_checksum_store,
        installation_settings,
        application_maintenance,
        publication_assets=publication_assets,
        meeting_content_policy=meeting_content_policy,
        meeting_asset_lifecycle=meeting_asset_lifecycle,
        meeting_tree_store=meeting_tree_store,
    )
    media_controller = media.create_playback(main_window_profile_settings.media)
    background_media_controller = media.create_playback(main_window_profile_settings.media)
    timeline.mark("critical_ui_started")
    try:
        runtime = MainWindow(
            lang_manager,
            runtime_paths,
            profile_paths,
            main_window_profile_settings,
            main_window_service_factories,
            media.cache_manager,
            media_controller,
            background_media_controller,
            media.create_info_queue,
            media.create_info_service,
            media.create_browser_download_service,
            media.create_browser_image_fetch_service,
            font_manager,
            jw_catalog_service_factory,
            jw_catalog_thumbnail_session_factory,
            jw_songs_store,
            jwpub_checksum_store,
            playlist_storage_paths,
            playlist_repository,
            queue_pending_deletion,
            meeting_tree_store,
            resource_lanes,
            meeting_linked_folder_sync,
            profile_media_store,
            jwpub_import_thread_factory,
            document_conversion_service,
            clip_fetch_thread_factory,
            cache_scan_session_factory,
            cache_deletion_session_factory,
            qr_generation_session_factory,
            playlist_thumbnail_store,
            meeting_thumbnail_store,
            watched_folder_file_store,
            watched_folder_playlist_store,
            lambda parent: WifiReceiveServer(
                embedded_dir=profile_paths.embedded_dir,
                parent=parent,
            ),
            WatchedFolderWatcher,
            PlaylistCleanupQueue,
            timer_session,
            active_profile,
            ensure_remote_code=ensure_remote_code,
            talk_theme_output_settings=talk_theme_output_settings,
            jwpub_selection_factory=jwpub_selection_factory,
            scene_workspace=scene_workspace,
            scene_engine=scene_engine,
            ptz_executor=ptz_services.executor,
            ptz_credentials=ptz_services.credentials,
            window_host=window_host,
        )
    except Exception:  # noqa: BLE001 - transactional startup rollback boundary
        ptz_services.executor.close()
        scene_workspace.close()
        window_host.abort_runtime_construction()
        for controller in (media_controller, background_media_controller):
            stop = getattr(controller, "stop", None)
            if not callable(stop):
                continue
            try:
                stop()
            except Exception:  # noqa: BLE001 - startup rollback must preserve root error
                log.warning(
                    "Could not stop media controller after startup failure",
                    exc_info=True,
                )
        raise
    media_controller.setParent(runtime)
    background_media_controller.setParent(runtime)
    timeline.mark("critical_ui_ready")
    return runtime


def _launch_zoom_poll_window(filepath: str, lang_manager):
    from solin.widgets.zoom_poll_widget import launch_zoom_poll

    return launch_zoom_poll(filepath, lang_manager)


def _run_zoom_poll_standalone(app, filepath: str, lang_manager) -> int:
    app._solin_zoom_poll_window = _launch_zoom_poll_window(filepath, lang_manager)
    return app.exec()


def _create_profile_screen(container, lang_manager):
    from solin.core.jw.congregation_lookup_service import CongregationLookupService
    from solin.ui.profile_screen import ProfileScreen
    from solin.widgets.screen_picker_overlay import ScreenPickerOverlay

    congregation_lookup = CongregationLookupService()
    container.lifecycle.register_cleanup(congregation_lookup.shutdown)
    return ProfileScreen(
        lang_manager,
        profile_service=container.profile_service,
        profile_settings_for=lambda profile_id: (
            container.profile_runtime.create(profile_id).settings
        ),
        onboarding_service=container.onboarding_service,
        congregation_lookup=congregation_lookup,
        target_picker_factory=ScreenPickerOverlay,
    )


def _launch_profile_window(
    container,
    lang_manager,
    file_args,
    profile_id: str,
):
    from solin.styles.theme import (
        activate_theme,
        app_stylesheet,
        apply_application_palette,
    )

    profile_context = container.profile_runtime.create(profile_id)
    active_profile = container.profile_service.get_profile(profile_id)
    if active_profile is None:
        raise RuntimeError(f"Profile disappeared during startup: {profile_id}")

    lang_manager.activate_profile(profile_context.settings)
    theme = activate_theme(profile_context.settings.app_settings().app_theme_id())
    apply_application_palette(container.app, theme)
    container.app.setStyleSheet(app_stylesheet(theme))
    startup_timeline().mark("profile_ready")

    from solin.core.windowing.settings import WindowGeometrySettingsStore
    from solin.bootstrap.application_window import ApplicationWindow

    geometry_settings = WindowGeometrySettingsStore.for_profile_settings(profile_context.settings)
    width, height = geometry_settings.initial_size(1200, 760)
    window = ApplicationWindow(
        width=width,
        height=height,
        geometry=geometry_settings.geometry(),
        save_geometry=geometry_settings.save_geometry,
        pending_files=file_args,
    )
    container.window_ref[0] = window

    def build_main_window(main_window_class=None):
        from solin.core.meetings.meeting_weeks import current_monday
        from solin.core.meetings.schedule_settings import MeetingScheduleSettingsStore
        from solin.core.timer.application import TimerSession
        from solin.core.timer.infrastructure import JsonCustomTimerRepository, QSettingsTimerRepository

        release_profile_owner = container.meeting_asset_lifecycle.register_profile_owner(profile_id)

        def close_profile_owner() -> None:
            container.meeting_asset_lifecycle.shutdown()
            release_profile_owner()

        container.lifecycle.register_cleanup(close_profile_owner)
        timer_session = TimerSession(
            QSettingsTimerRepository.for_profile_settings(profile_context.settings),
            current_week_monday=current_monday(),
            custom_repository=JsonCustomTimerRepository(profile_context.paths.timer_schedules_dir),
            meeting_schedule=MeetingScheduleSettingsStore.for_profile_settings(profile_context.settings).load,
            current_week=current_monday,
        )
        runtime = _build_main_window_runtime(
            lang_manager,
            container.runtime_paths,
            profile_context.paths,
            profile_context.settings,
            container.media,
            container.font_manager,
            container.jw_catalog_cache_paths,
            container.jw_songs_store,
            container.jwpub_checksum_store,
            container.installation_settings,
            container.deferred_maintenance.start,
            timer_session,
            active_profile,
            ensure_remote_code=lambda: container.profile_service.ensure_remote_code(profile_id),
            talk_theme_output_settings=container.talk_theme_output_settings,
            window_host=window,
            main_window_class=main_window_class,
            publication_assets=container.publication_assets,
            meeting_content_policy=container.meeting_content_policy,
            meeting_asset_lifecycle=container.meeting_asset_lifecycle,
        )
        window.install_runtime(runtime)
        wire_profile_switch(
            container.app,
            container.window_ref,
            container.profile_service,
            shutdown=container.lifecycle.shutdown,
            notify_failure=runtime.notify_profile_transition_failed,
        )
        return runtime

    def install_main_window(main_window_class) -> None:
        if not window.begin_hydration():
            return
        build_main_window(main_window_class)

    def finish_startup_handoff() -> None:
        window.complete_startup_handoff()

    window.application_frame_presented.connect(
        finish_startup_handoff,
        Qt.ConnectionType.QueuedConnection,
    )

    def start_runtime_preparation() -> None:
        from solin.bootstrap.application_window import ApplicationWindowState
        from solin.core.foundation.thread_workers import CancellationFlag
        from solin.ui.async_load import AsyncLoadHandle

        if window.state is not ApplicationWindowState.LOADING:
            return
        startup_cancellation = CancellationFlag()
        load_handle = AsyncLoadHandle(
            lambda: _prepare_profile_main_window(
                profile_context.paths,
                startup_cancellation,
                asset_lifecycle=container.meeting_asset_lifecycle,
            ),
            install_main_window,
            window,
            thread_name_prefix="solin-startup-import",
            cancel_load=startup_cancellation.set,
        )
        window.set_load_handle(load_handle)

        def show_startup_error(message: str) -> None:
            from PySide6.QtWidgets import QMessageBox

            QMessageBox.critical(window, "Solin", message)
            window.set_load_handle(None)
            window.close()

        load_handle.failed.connect(show_startup_error)
        load_handle.start()

    window.loading_frame_presented.connect(
        start_runtime_preparation,
        Qt.ConnectionType.QueuedConnection,
    )
    window.show()
    startup_timeline().mark("show_returned")
    return window


def _start_profile_flow(container, lang_manager, runtime_args: RuntimeArgs, file_args) -> None:
    profiles = container.profile_service
    if not runtime_args.show_profile_selector and not runtime_args.create_profile:
        profile_id = runtime_args.requested_profile_id
        if profile_id and profiles.get_profile(profile_id) is not None:
            pass
        elif len(profiles.profiles) == 1:
            profile_id = profiles.restore_last_active()
            if profile_id is None:
                raise RuntimeError("Profile selection returned no active profile.")
        else:
            profile_id = ""
        if profile_id:
            profiles.set_active(profile_id)
            _launch_profile_window(container, lang_manager, file_args, profile_id)
            return

    screen = _create_profile_screen(container, lang_manager)
    container.window_ref[0] = screen
    screen.setWindowTitle("Solin")
    screen.setMinimumSize(860, 580)
    screen.resize(960, 640)

    from PySide6.QtGui import QGuiApplication

    primary = QGuiApplication.primaryScreen()
    if primary is not None:
        geometry = primary.availableGeometry()
        screen.move(
            geometry.center().x() - screen.width() // 2,
            geometry.center().y() - screen.height() // 2,
        )
    screen.show()

    def on_profile_ready(profile_id: str) -> None:
        screen.hide()
        _launch_profile_window(container, lang_manager, file_args, profile_id)
        QTimer.singleShot(400, screen.close)

    screen.profile_ready.connect(on_profile_ready)
    if runtime_args.create_profile and not runtime_args.show_profile_selector:
        screen.start_new_profile()
    else:
        screen.start(force_selector=runtime_args.show_profile_selector)


def main():
    # High-DPI support
    QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)

    from PySide6.QtGui import QSurfaceFormat

    fmt = QSurfaceFormat()
    fmt.setAlphaBufferSize(8)
    QSurfaceFormat.setDefaultFormat(fmt)

    config = default_app_config()
    app = QApplication(sys.argv)
    startup_timeline().mark("qt_application_created")
    config.apply_to(app)
    runtime_args = parse_runtime_args(sys.argv)
    file_args = list(runtime_args.media_files)
    accepted_request_ids = []
    if runtime_args.profile_handoff is not None:
        handoff_files = wait_for_profile_handoff(runtime_args.profile_handoff)
        if handoff_files is None:
            log.error("Profile handoff was not released; startup was cancelled.")
            return
        file_args.extend(path for path in handoff_files.pending_files if path not in file_args)
        accepted_request_ids = handoff_files.accepted_request_ids

    # Admit this process before constructing any shared/profile services. The
    # selector and onboarding retain the same app-owned endpoint as the runtime.
    window_ref = [None]
    file_open_router = ApplicationFileOpenRouter(app, window_ref, file_args)
    csv_args = [
        path for path in runtime_args.media_files
        if os.path.isfile(path) and os.path.splitext(path)[1].lower() == ".csv"
    ]
    single_instance = None
    if not csv_args:
        ipc_name = os.environ.get("SOLIN_IPC_SERVER_NAME", "").strip() or IPC_SERVER_NAME
        request_id = uuid4().hex
        if try_forward_to_running(file_args, server_name=ipc_name, request_id=request_id):
            file_open_router.close()
            return
        single_instance = SingleInstanceServer(app, window_ref, file_args, server_name=ipc_name)
        single_instance.restore_request_ids(accepted_request_ids)
        if not single_instance.start():
            forwarded = try_forward_to_running(
                file_args, server_name=ipc_name, request_id=request_id, wait_for_owner=True,
            )
            if not forwarded:
                log.error("Could not acquire single-instance IPC; startup was cancelled.")
            file_open_router.close()
            return
    try:
        catalog_directory = prepare_application_catalogs()
        container = initialize_application_container(app, config)
    except ProfileRegistryLoadError as exc:
        from PySide6.QtWidgets import QMessageBox

        file_open_router.close()
        if single_instance is not None:
            single_instance.close()
        QMessageBox.critical(
            None,
            "Solin",
            "Solin could not read the profile registry. The existing file was "
            "preserved and no profile data was changed.\n\n"
            f"{exc}",
        )
        return
    except BaseException:  # noqa: BLE001 - release admitted IPC and file routing on any startup failure, then re-raise
        file_open_router.close()
        if single_instance is not None:
            single_instance.close()
        raise
    container.window_ref = window_ref
    # Native file capture must outlive synchronous lifecycle teardown while a
    # profile successor acknowledges the final queued files.
    app.aboutToQuit.connect(file_open_router.close)
    if single_instance is not None:
        container.lifecycle.register_single_instance(single_instance)
    startup_timeline().mark("container_ready")
    # Path-dependent imports
    from solin.core.i18n.manager import LanguageManager

    # Application icon
    icon_path = application_asset_path("icon.ico")
    if icon_path.is_file():
        from PySide6.QtGui import QIcon

        app.setWindowIcon(QIcon(str(icon_path)))

    # ── LanguageManager ───────────────────────────────────────────────────────
    lang_manager = LanguageManager(
        catalog_directory=catalog_directory,
        global_settings=container.global_settings,
        jw_languages_cache_file=container.runtime_paths.cache_dir / "jw_languages.json",
        jw_language_settings_store_factory=(container.jw_language_settings_store_factory),
    )
    container.lifecycle.register_cleanup(lang_manager.shutdown)

    # Zoom CSV remains a separate, standalone window.
    if csv_args:
        sys.exit(_run_zoom_poll_standalone(app, csv_args[0], lang_manager))

    _start_profile_flow(container, lang_manager, runtime_args, file_args)

    sys.exit(app.exec())


def run() -> None:
    main()


if __name__ == "__main__":
    run()
