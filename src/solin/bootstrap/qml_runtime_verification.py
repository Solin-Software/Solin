"""Qualify packaged QML modules through the application's shared host."""

from __future__ import annotations

import json
import sys
from collections.abc import Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, QSettings, QTimer, QUrl
from PySide6.QtQml import QQmlComponent
from PySide6.QtQuickWidgets import QQuickWidget
from PySide6.QtWidgets import QApplication, QWidget

from solin.core.foundation.settings_store import SettingsNamespace, SettingsStore
from solin.ui.qml.loader import QML_MODULE_URI, QML_SHELL_MODULE_URI, QmlLoadHandle, QmlLoadState


@dataclass(frozen=True, slots=True)
class _VerificationSettings(SettingsStore):
    path: Path

    def _settings(self) -> QSettings:
        return QSettings(str(self.path), QSettings.Format.IniFormat)


def _qualify_load(handle: QmlLoadHandle, module: str, name: str) -> QQuickWidget:
    if not handle.is_terminal:
        loop = QEventLoop()
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        handle.completed.connect(loop.quit)
        handle.failed.connect(loop.quit)
        handle.start()
        if not handle.is_terminal:
            timer.start(10_000)
            loop.exec()
        timer.stop()
        if not handle.is_terminal:
            handle.cancel()
            raise RuntimeError(f"{module}.{name} did not load within 10 seconds")

    widget = handle.parent()
    if (
        handle.state is not QmlLoadState.READY
        or not isinstance(widget, QQuickWidget)
        or widget.rootObject() is None
    ):
        detail = handle.failure_message or "no root object"
        raise RuntimeError(f"{module}.{name} failed to load (state: {handle.state}): {detail}")
    source = widget.source().toString()
    expected = f"qrc:/qt/qml/{module.replace('.', '/')}/{name}.qml"
    if source != expected:
        raise RuntimeError(f"{module}.{name} loaded from {source!r}, expected {expected!r}")
    return widget


def _mount_timer(
    owner: QWidget, work_dir: Path, settings: SettingsStore, stack: ExitStack
) -> QmlLoadHandle:
    from solin.controllers.media_countdown_automation_controller import (
        MediaCountdownAutomationController,
    )
    from solin.controllers.timer_engine import TimerEngine
    from solin.controllers.timer_hand_alert_controller import TimerHandAlertController
    from solin.controllers.timer_monitor_controller import TimerMonitorController
    from solin.controllers.timer_operations import TimerOperations
    from solin.controllers.timer_output_controller import TimerOutputController
    from solin.controllers.timer_pdf_export_controller import TimerPdfExportController
    from solin.core.integrations.automation.settings import ZoomSettingsStore
    from solin.core.meetings.meeting_weeks import current_monday
    from solin.core.meetings.schedule_settings import MeetingScheduleSettingsStore
    from solin.core.projection.application import ProjectionSession
    from solin.core.projection.monitor_allocation import MonitorAllocationStore
    from solin.core.timer.application import AssignmentAutofillScope, TimerSession
    from solin.core.timer.infrastructure import JsonCustomTimerRepository, QSettingsTimerRepository
    from solin.core.timer.media_countdown_settings import MediaCountdownSettingsStore
    from solin.ui.notifications import NotificationCenter
    from solin.ui.qml.timer_bridge import TimerBridge
    from solin.ui.screens import ScreenManager
    from solin.widgets.timer_widget import TimerWidget

    schedule = MeetingScheduleSettingsStore(settings)
    session = TimerSession(
        QSettingsTimerRepository(settings),
        current_monday(),
        JsonCustomTimerRepository(work_dir / "schedules"),
        meeting_schedule=schedule.load,
        current_week=current_monday,
    )
    engine = TimerEngine(owner)
    allocation = MonitorAllocationStore(settings)
    projection = ProjectionSession(allocation=allocation)
    output = TimerOutputController(engine, session, allocation)
    stack.callback(output.close_all)
    # The controller supplies its default snapshot. Automatic projection is never started.
    automation = MediaCountdownAutomationController(
        settings=MediaCountdownSettingsStore(settings),
        schedule_source=schedule,
        projection_session=projection,
        playback_protection=None,
        parent=owner,
    )
    stack.callback(automation.shutdown)
    bridge = TimerBridge(
        operations=TimerOperations(engine, session, parent=owner),
        output=output,
        monitors=TimerMonitorController(
            screen_manager=ScreenManager(owner),
            allocation=allocation,
            timer_output=output,
            projection_windows=projection.all_windows,
            reconcile_media=lambda: None,
            deactivate_media_screen=projection.hide_media_on_screen_name,
        ),
        hand_alert=TimerHandAlertController(ZoomSettingsStore(settings), owner),
        pdf_export=TimerPdfExportController(owner, NotificationCenter(owner)),
        media_countdown_automation=automation,
        assignment_scope=AssignmentAutofillScope.OFF,
    )
    widget = TimerWidget(bridge=bridge, defer_qml=True, parent=owner)
    stack.callback(widget.cleanup)
    return widget.qml_load_handle


def _mount_wifi(
    owner: QWidget, work_dir: Path, settings: SettingsStore, stack: ExitStack
) -> QmlLoadHandle:
    from solin.bootstrap.media import MediaComposition
    from solin.controllers.wifi_receive_session import WifiReceiveSession
    from solin.core.foundation.resources import application_translation_root
    from solin.core.foundation.settings_store import GlobalSettingsStore
    from solin.core.i18n.manager import LanguageManager
    from solin.core.ingest.wifi_server import WifiReceiveServer
    from solin.core.jw.jwpub_import_thread import JwpubImportThreadFactory
    from solin.core.jw.language_settings import JWLanguageSettingsStore
    from solin.core.media.profile_store import ProfileMediaStore
    from solin.core.rendering.document_conversion import DocumentConversionService
    from solin.ui.notifications import NotificationCenter
    from solin.ui.qml.wifi_receive import WifiReceivePage
    from solin.ui.qr_generation import QrGenerationSessionFactory

    language = LanguageManager(
        catalog_directory=application_translation_root(),
        global_settings=GlobalSettingsStore(settings),
        jw_languages_cache_file=work_dir / "jw_languages.json",
        jw_language_settings_store_factory=JWLanguageSettingsStore.for_profile_settings,
        parent=owner,
    )
    stack.callback(language.shutdown)
    media = MediaComposition(owner, work_dir / "media", work_dir / "thumbnails")
    stack.callback(media.shutdown)

    embedded = work_dir / "embedded"
    images = work_dir / "images"
    session = WifiReceiveSession(
        language,
        notifications=NotificationCenter(owner),
        document_conversion_service=DocumentConversionService(
            work_dir / "pdf",
            work_dir / "pptx",
            work_dir / "docx",
        ),
        profile_media_store=ProfileMediaStore(embedded, images),
        jwpub_import_thread_factory=JwpubImportThreadFactory(images),
        wifi_receive_server_factory=lambda parent: WifiReceiveServer(
            embedded_dir=embedded,
            parent=parent,
        ),
        parent=owner,
    )
    stack.callback(session.cleanup)
    page = WifiReceivePage(
        session,
        locale=lambda: language.current_code,
        qr_generation_session_factory=QrGenerationSessionFactory(),
        media_info_service_factory=media.create_info_service,
        parent=owner,
    )
    stack.callback(page.cleanup)
    stack.callback(page.setSource, QUrl())
    return page.qml_load_handle


def _verify() -> dict[str, str]:
    from solin.ui.qml.host import configure_qml_host
    from solin.ui.qml.quick_toolbar import QUICK_TOOLBAR_ICON_SVGS, QuickToolbarBridge
    from solin.ui.qml.svg_icons import SvgIconProvider

    app = QApplication.instance() or QApplication(["solin-qml-verification"])
    sources: dict[str, str] = {}
    with TemporaryDirectory(prefix="solin-qml-runtime-") as directory, ExitStack() as stack:
        work_dir = Path(directory)
        settings = _VerificationSettings(
            SettingsNamespace("Solin", "QML runtime"), work_dir / "settings.ini"
        )
        owner = QWidget()
        stack.callback(QCoreApplication.sendPostedEvents, owner, QEvent.Type.DeferredDelete)
        stack.callback(owner.deleteLater)

        toolbar = QQuickWidget(owner)
        bridge = QuickToolbarBridge(parent=owner)
        stack.callback(toolbar.setSource, QUrl())
        toolbar_load = configure_qml_host(
            toolbar,
            type_name="QuickAccessToolbar",
            module_uri=QML_SHELL_MODULE_URI,
            clear_color="transparent",
            context_properties={"bridge": bridge},
            image_providers={
                "icons": SvgIconProvider(QUICK_TOOLBAR_ICON_SVGS, default_icon="monitor")
            },
            mouse_tracking=True,
        )
        _qualify_load(toolbar_load, QML_SHELL_MODULE_URI, "QuickAccessToolbar")
        sources["QuickAccessToolbar"] = toolbar.source().toString()

        toggle = QQuickWidget(owner)
        toggle_load = configure_qml_host(
            toggle,
            type_name="TimerToggle",
            clear_color="transparent",
            defer_load=True,
        )
        stack.callback(toggle_load.cancel)
        root = _qualify_load(toggle_load, QML_MODULE_URI, "TimerToggle").rootObject()
        if not root.setProperty("checked", True) or root.property("checked") is not True:
            raise RuntimeError("TimerToggle did not expose its checked property")
        sources["TimerToggle"] = toggle.source().toString()

        timer_load = _mount_timer(owner, work_dir, settings, stack)
        timer = _qualify_load(timer_load, QML_MODULE_URI, "TimerView")
        sources["TimerView"] = timer.source().toString()

        # Qt's synchronous widget loader can stall on missing imports on Windows.
        wifi_component = QQmlComponent(
            toggle.engine(),
            QML_MODULE_URI,
            "WifiReceiveView",
            QQmlComponent.CompilationMode.PreferSynchronous,
            toggle,
        )
        if not wifi_component.isReady():
            detail = wifi_component.errorString() or f"component state: {wifi_component.status()}"
            raise RuntimeError(f"{QML_MODULE_URI}.WifiReceiveView failed to compile: {detail}")
        wifi_load = _mount_wifi(owner, work_dir, settings, stack)
        wifi = _qualify_load(wifi_load, QML_MODULE_URI, "WifiReceiveView")
        sources["WifiReceiveView"] = wifi.source().toString()
        app.processEvents()
    return sources


def main(arguments: Sequence[str]) -> int:
    result: dict[str, object] = {"schema": "solin.qml-runtime.v1", "ok": False}
    exit_code = 1
    try:
        if list(arguments) != ["--verify-qml-runtime"]:
            raise ValueError("Usage: --verify-qml-runtime")
        result.update(ok=True, sources=_verify())
        exit_code = 0
    except Exception as error:  # noqa: BLE001 - qualification process boundary
        result["error"] = type(error).__name__
        print(f"QML runtime qualification failed: {error}", file=sys.stderr, flush=True)
        if isinstance(error, ValueError):
            exit_code = 2
    print(json.dumps(result, separators=(",", ":")), flush=True)
    return exit_code
