import argparse
import os
import sys
from logging import getLogger
from pathlib import Path

from PySide6.QtCore import QStandardPaths, qVersion
from PySide6.QtGui import QGuiApplication, QIcon, QWindow
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuickControls2 import QQuickStyle
from sideview.quick import register_types as register_browser_types

from . import languages  # noqa: F401  Register the Solin.I18n QML singleton.
from .core.cameras.discovery import DISCOVERY_ARGUMENT
from .core.media.assets.provider import MediaImageProvider
from .core.media.paths import runtime_root
from .core.media.protocol import SIDECAR_ARGUMENT
from .core.releases.runtime import storage_namespace
from .core.script_fonts import localized_font
from .diagnostics import DesktopLog, desktop_log
from .features.automations.shortcuts import ShortcutKeys
from .features.distribution.controller import Distribution
from .features.meetings.lookup import MeetingLookup
from .features.profiles.controller import ProfileController
from .features.profiles.legacy import LegacySource
from .features.profiles.media_controls import ProfileMediaControls
from .features.profiles.transfer import EXTENSION as PROFILE_EXTENSION
from .features.profiles.window import ProfileWindow
from .features.zoom.protocol import ZOOM_AUTOMATION_ARGUMENT
from .platform import media_controls
from .platform.file_open import FileOpen, arguments
from .platform.file_open.ipc import Instance, endpoint, forward
from .platform.window_frame import WindowFrame
from .version import VERSION

# Keep managed files separate from the JSON profile directories in the same Qt location.
_STORE = "desktop"
UI = Path(__file__).resolve().parent / "ui"


def configure_controls() -> None:
    """Select the process-wide style before any QML view imports Qt Quick Controls."""
    if QQuickStyle.name() != "FluentWinUI3":
        QQuickStyle.setStyle("FluentWinUI3")


def _storage(app: QGuiApplication) -> Path:
    namespace = storage_namespace()
    app.setOrganizationName(namespace)
    app.setApplicationName(namespace)
    app.setApplicationDisplayName("Solin")
    location = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation)
    if not location:
        raise RuntimeError("No local storage location available")
    return Path(location) / _STORE


def create_engine(
    app: QGuiApplication,
    *,
    native_frame: bool = False,
    database: Path | None = None,
    legacy: LegacySource | None = None,
    file_open: FileOpen | None = None,
    diagnostics: DesktopLog | None = None,
) -> QQmlApplicationEngine:
    storage = _storage(app)
    app.setApplicationVersion(VERSION)
    app.setWindowIcon(QIcon(str(UI.parent / "resources/assets/icon.ico")))
    configure_controls()
    register_browser_types()
    engine = QQmlApplicationEngine()
    if diagnostics:
        engine.warnings.connect(diagnostics.qml_warnings)
    # Painted documents and plain windows use this font. Control windows have a style font.
    engine.uiLanguageChanged.connect(lambda: app.setFont(localized_font(app.font(), engine.uiLanguage())))
    engine.addImportPath(str(UI))
    engine.addImportPath(str(runtime_root() / "qml"))
    frame = WindowFrame(app.platformName(), native_frame, engine)
    shortcuts = ShortcutKeys(engine)
    automatic = database is None
    cache = database.parent / "cache" if database else None
    if database is None:
        cache_location = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.CacheLocation)
        if cache_location:
            cache = Path(cache_location) / _STORE
        database = storage / "solin.sqlite3"
    profiles = ProfileController(database, engine, legacy=legacy, cache=cache)
    delivery = Distribution(database, (cache or storage) / "updates", profiles, engine, automatic=automatic)
    app.aboutToQuit.connect(delivery.shutdown)
    engine.destroyed.connect(delivery.shutdown)
    provider = MediaImageProvider()
    engine.addImageProvider("media", provider)

    def bind_assets() -> None:
        session = profiles.property("session")
        provider.active = session.assets if session else None
        if session:
            session.player.editor.publish = provider.publish
            session.bibleProjection.frames.publish = provider.publish
            session.bibleProjection.theme_editor.frames.publish = provider.publish

    profiles.sessionChanged.connect(bind_assets)
    if file_open:

        def bind_files() -> None:
            session = profiles.property("session")
            if profiles.busy:
                file_open.bind(None)
            else:
                file_open.bind(
                    session.open_files if session else None,
                    documents={PROFILE_EXTENSION: profiles.inspectProfile},
                )

        profiles.busyChanged.connect(bind_files)
        profiles.closeReady.connect(file_open.close)
        app.aboutToQuit.connect(file_open.close)
        engine.destroyed.connect(file_open.close)
    app.aboutToQuit.connect(profiles.shutdown)
    engine.setInitialProperties(
        {
            "distribution": delivery,
            "frame": frame,
            "profiles": profiles,
            "fileOpen": file_open,
            "meetingLookup": MeetingLookup(parent=engine),
            "shortcutKeys": shortcuts,
            "backSequences": shortcuts.back_sequences,
        }
    )
    engine.load(UI / "Main.qml")
    if engine.rootObjects():
        window = _window(engine)
        frame.install(window)
        ProfileWindow(window, profiles)
        if controls := media_controls.install(window):
            ProfileMediaControls(profiles, controls)
        if file_open:
            file_open.attach(window)
        profiles.start()
    else:
        profiles.shutdown()
    return engine


def _window(engine: QQmlApplicationEngine) -> QWindow:
    root = engine.rootObjects()[0]
    if not isinstance(root, QWindow):
        raise TypeError("Main.qml must create a window")
    return root


def configure_graphics() -> None:
    if sys.platform == "win32" and qVersion() == "6.12.1":
        # QTBUG-152049 / QTBUG-152348: DXGI can stop delivering window updates
        # after a display change. Use Qt's timer until the next Qt upgrade.
        os.environ.setdefault("QT_D3D_NO_VBLANK_THREAD", "1")
    elif sys.platform.startswith("linux"):
        os.environ.setdefault("QT_XCB_GL_INTEGRATION", "xcb_egl")
        os.environ.setdefault("QSG_RHI_BACKEND", "opengl")
        if os.environ.get("DISPLAY"):
            os.environ.setdefault("QT_QPA_PLATFORM", "xcb")


def main() -> int:
    if any(arg.split("=", 1)[0] == "--verify-https-runtime" for arg in sys.argv[1:]):
        from .platform.https_runtime import main as verify_https

        return verify_https(sys.argv[1:])
    if any(arg.split("=", 1)[0] == "--verify-graphics-runtime" for arg in sys.argv[1:]):
        from .platform.graphics_runtime import main as verify_graphics

        configure_graphics()
        return verify_graphics(sys.argv[1:], UI)
    if any(arg.split("=", 1)[0] == "--verify-browser-runtime" for arg in sys.argv[1:]):
        from .features.browser.verification import main as verify_browser

        configure_graphics()
        return verify_browser(sys.argv[1:])
    if any(arg.split("=", 1)[0] == "--verify-macos-runtime" for arg in sys.argv[1:]):
        from .platform.macos_runtime import main as verify_macos

        return verify_macos(sys.argv[1:], UI)
    if any(arg.split("=", 1)[0] == "--verify-zoom-runtime" for arg in sys.argv[1:]):
        from .platform.windows.zoom.runtime_verification import main as verify_zoom

        return verify_zoom(sys.argv[1:])
    if ZOOM_AUTOMATION_ARGUMENT in sys.argv[1:]:
        if sys.argv[1:] != [ZOOM_AUTOMATION_ARGUMENT] or sys.platform != "win32":
            return 2
        from .platform.windows.zoom.worker import main as automate

        return automate()
    if DISCOVERY_ARGUMENT in sys.argv[1:]:
        from .core.cameras.discovery import main as discover

        return discover()
    if SIDECAR_ARGUMENT in sys.argv[1:]:
        from .core.media.sidecar.__main__ import main as run_sidecar

        return run_sidecar()

    configure_graphics()
    app = QGuiApplication(sys.argv)
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--native-frame", action="store_true", help="Use the system title bar and a separate Back button"
    )
    parser.add_argument(
        "--import-profiles",
        action="store_true",
        help="Check the previous profile registry again for profiles not yet imported",
    )
    parser.add_argument("files", nargs="*", help="Review profile imports or open files in the active profile")
    options = parser.parse_intermixed_args(app.arguments()[1:])
    paths = arguments(options.files)
    directory = _storage(app)
    name = endpoint(directory)
    router = FileOpen(app)
    instance = Instance(router.enqueue, name, directory)
    try:
        if not instance.start():
            if forward(name, paths):
                return 0
            getLogger(__name__).error("The running instance did not acknowledge the file-open request")
            return 1
        if paths and not router.enqueue(paths):
            return 2
        with desktop_log(directory) as diagnostics:
            engine = create_engine(
                app,
                native_frame=options.native_frame,
                legacy=LegacySource.installed(storage_namespace(), force=options.import_profiles),
                file_open=router,
                diagnostics=diagnostics,
            )
            if not engine.rootObjects():
                return 1
            _window(engine).show()
            return app.exec()
    finally:
        router.close()
        instance.close()
