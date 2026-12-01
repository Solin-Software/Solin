from __future__ import annotations

import logging
import os
from dataclasses import replace
from uuid import uuid4

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QGuiApplication, QKeySequence, QWindow
from PySide6.QtQml import QQmlApplicationEngine

from solin.bootstrap.config import AppConfig, default_app_config
from solin.bootstrap.qml_imports import configure_qml_import_root
from solin.bootstrap.single_instance import SingleInstanceServer, try_forward_to_running
from solin.bootstrap.startup_timeline import startup_timeline
from solin.bootstrap.translations import prepare_application_catalogs
from solin.core.foundation.constants import IPC_SERVER_NAME, QSETTINGS_GLOBAL_APP
from solin.core.foundation.resources import package_root
from solin.core.foundation.runtime_paths import RuntimePaths
from solin.core.foundation.settings_store import GlobalSettingsStore, SettingsStore
from solin.core.i18n.manager import LanguageManager
from solin.core.jw.language_settings import JWLanguageSettingsStore
from solin.desktop.session import DesktopSession

log = logging.getLogger(__name__)
_MODULE_URI = "Solin.Desktop"


def _language_manager(app: QGuiApplication, config: AppConfig) -> LanguageManager:
    global_settings = GlobalSettingsStore(
        SettingsStore.for_namespace(config.qt_organization_name, QSETTINGS_GLOBAL_APP),
    )
    return LanguageManager(
        parent=app,
        catalog_directory=prepare_application_catalogs(),
        global_settings=global_settings,
        jw_languages_cache_file=RuntimePaths.from_standard_locations().cache_dir / "jw_languages.json",
        jw_language_settings_store_factory=JWLanguageSettingsStore.for_profile_settings,
    )


def _run_window(
    app: QGuiApplication, config: AppConfig, window_ref: list[QWindow | None],
) -> int:
    engine = QQmlApplicationEngine(app)
    try:
        configure_qml_import_root(engine, package_root() / "qml", _MODULE_URI)
    except RuntimeError as error:
        log.error("%s", error)
        return 1

    language = _language_manager(app, config)
    session = DesktopSession(
        "preview", config.qt_organization_name, RuntimePaths.from_standard_locations(), language, parent=engine,
    )
    try:
        language.language_changed.connect(engine.retranslate)
        backspace = QKeySequence(Qt.Key.Key_Backspace)
        if app.platformName() == "windows":
            # Qt draws the native caption foreground from the application color scheme.
            def sync_caption_theme() -> None:
                scheme = Qt.ColorScheme.Dark if session.settings.palette["isDark"] else Qt.ColorScheme.Light
                app.styleHints().setColorScheme(scheme)

            session.settings.themeChanged.connect(sync_caption_theme)
            sync_caption_theme()
        engine.setInitialProperties({
            "desktopSession": session,
            "backShortcuts": [
                binding.toString(QKeySequence.SequenceFormat.PortableText)
                for binding in QKeySequence.keyBindings(QKeySequence.StandardKey.Back)
                if binding != backspace
            ],
        })
        # The selected import root is local, so loading is synchronous.
        engine.loadFromModule(_MODULE_URI, "Workspace")
        roots = engine.rootObjects()
        if len(roots) != 1 or not isinstance(roots[0], QWindow):
            log.error("%s.Workspace did not create a window", _MODULE_URI)
            return 1
        window_ref[0] = roots[0]
        startup_timeline().mark("qml_root_created")
        return app.exec()
    finally:
        window_ref[0] = None
        session.close()
        # Destroy the Quick scene and its native children on the GUI thread
        # while the application still owns a live platform integration.
        engine.deleteLater()
        QCoreApplication.sendPostedEvents(engine, QEvent.Type.DeferredDelete)
        language.shutdown()


def run_application(argv: list[str]) -> int:
    """Launch the Qt Quick shell with activation-only IPC until its media and profile UI exists."""
    app = QGuiApplication(argv)
    startup_timeline().mark("qt_application_created")
    if app.arguments()[1:]:
        log.error("The Qt Quick entry does not accept files or profile arguments.")
        return 2
    base_config = default_app_config()
    config = replace(
        base_config,
        qt_application_name=f"{base_config.qt_application_name}Qml",
        qt_organization_name=f"{base_config.qt_organization_name}Qml",
    )
    config.apply_to(app)
    app.setApplicationDisplayName(config.display_name)

    ipc_scope = os.environ.get("SOLIN_IPC_SERVER_NAME", "").strip() or IPC_SERVER_NAME
    ipc_name = f"{ipc_scope}_Qml"
    request_id = uuid4().hex
    if try_forward_to_running([], server_name=ipc_name, request_id=request_id):
        return 0

    window_ref: list[QWindow | None] = [None]
    server = SingleInstanceServer(app, window_ref, [], server_name=ipc_name, accept_media=False)
    try:
        if not server.start():
            if try_forward_to_running(
                [], server_name=ipc_name, request_id=request_id, wait_for_owner=True,
            ):
                return 0
            log.error("Could not acquire the Qt Quick single-instance endpoint.")
            return 1
        return _run_window(app, config, window_ref)
    finally:
        server.close()
