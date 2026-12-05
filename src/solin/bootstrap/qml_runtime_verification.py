"""Qualify packaged QML modules through the application's shared host."""

from __future__ import annotations

import json
import sys
from collections.abc import Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from math import ceil
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from typing import TYPE_CHECKING

from PySide6.QtCore import (
    QCoreApplication,
    QEvent,
    QEventLoop,
    QMetaObject,
    QObject,
    QSettings,
    Qt,
    QTimer,
    QUrl,
)
from PySide6.QtQml import QQmlError
from PySide6.QtQuick import QQuickItem
from PySide6.QtQuickWidgets import QQuickWidget
from PySide6.QtWidgets import QApplication, QWidget

from solin.core.foundation.settings_store import SettingsNamespace, SettingsStore
from solin.ui.qml.loader import QML_MODULE_URI, QML_SHELL_MODULE_URI, QmlLoadHandle, QmlLoadState

if TYPE_CHECKING:
    from solin.core.ingest.wifi_server import WifiReceiveServer
    from solin.ui.qml.wifi_receive import WifiReceivePage


# Packaged callers allow 30 seconds. Reserve time for process startup and cleanup.
_VERIFICATION_BUDGET_SECONDS = 20


@dataclass(frozen=True, slots=True)
class _VerificationSettings(SettingsStore):
    path: Path

    def _settings(self) -> QSettings:
        return QSettings(str(self.path), QSettings.Format.IniFormat)


def _remaining_verification_ms(deadline: float, operation: str) -> int:
    remaining_ms = ceil((deadline - monotonic()) * 1000)
    if remaining_ms <= 0:
        raise TimeoutError(f"QML runtime qualification budget exceeded while {operation}")
    return remaining_ms


def _qualify_load(handle: QmlLoadHandle, module: str, name: str, *, deadline: float) -> QQuickWidget:
    operation = f"loading {module}.{name}"
    try:
        _remaining_verification_ms(deadline, operation)
        if not handle.is_terminal:
            handle.start()
        if not handle.is_terminal:
            loop = QEventLoop()
            timer = QTimer()
            timer.setSingleShot(True)
            timer.setTimerType(Qt.TimerType.PreciseTimer)
            timer.timeout.connect(loop.quit)
            completed = handle.completed.connect(loop.quit)
            failed = handle.failed.connect(loop.quit)
            try:
                timer.start(_remaining_verification_ms(deadline, operation))
                loop.exec()
            finally:
                timer.stop()
                QObject.disconnect(completed)
                QObject.disconnect(failed)
            if not handle.is_terminal:
                raise TimeoutError(f"QML runtime qualification budget exceeded while {operation}")
        _remaining_verification_ms(deadline, operation)
    finally:
        if not handle.is_terminal:
            handle.cancel()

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


def _watch_qml_warnings(owner: QObject | None, warnings: list[str]) -> None:
    if not isinstance(owner, QQuickWidget):
        raise RuntimeError("QML warning observer requires a QQuickWidget host")

    def collect(errors: list[QQmlError]) -> None:
        for error in errors:
            url = error.url()
            if url.scheme() == "qrc" and url.path().startswith(f"/qt/qml/{QML_MODULE_URI}/"):
                warnings.append(error.toString())

    owner.engine().warnings.connect(collect)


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
) -> tuple[WifiReceivePage, WifiReceiveServer]:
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
    server = WifiReceiveServer(embedded_dir=embedded, parent=owner)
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
        wifi_receive_server_factory=lambda _parent: server,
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
    return page, server


def _qualify_wifi_gallery(page: WifiReceivePage, server: WifiReceiveServer, work_dir: Path) -> None:
    upload = work_dir / "embedded" / "Example.txt"
    upload.parent.mkdir(exist_ok=True)
    upload.write_text("Solin QML runtime verification\n", encoding="utf-8")
    # Exercise the normal session and model path without starting a network listener.
    server.server_started.emit("", 0, "")
    server.file_received.emit(str(upload), upload.name)
    page.show()
    QCoreApplication.processEvents()
    gallery = page.rootObject().findChild(QQuickItem, "wifiGallery")
    if gallery is None or not QMetaObject.invokeMethod(gallery, "forceLayout"):
        raise RuntimeError("WifiReceiveView did not expose the received-media gallery")
    cell = gallery.property("currentItem")
    card = cell.findChild(QQuickItem, "wifiMediaCard") if isinstance(cell, QQuickItem) else None
    if card is None:
        raise RuntimeError("WifiReceiveView did not create a received-media delegate")
    bounds = card.boundingRect()
    if (
        not card.isVisible()
        or card.opacity() <= 0
        or bounds.isEmpty()
        or not card.mapRectToItem(gallery, bounds).intersects(gallery.boundingRect())
    ):
        raise RuntimeError("WifiReceiveView received-media card is not visible in the gallery viewport")


def _verify() -> dict[str, str]:
    deadline = monotonic() + _VERIFICATION_BUDGET_SECONDS
    from solin.ui.qml.host import configure_qml_host
    from solin.ui.qml.quick_toolbar import QUICK_TOOLBAR_ICON_SVGS, QuickToolbarBridge
    from solin.ui.qml.svg_icons import SvgIconProvider

    app = QApplication.instance() or QApplication(["solin-qml-verification"])
    sources: dict[str, str] = {}
    warnings: list[str] = []
    with TemporaryDirectory(prefix="solin-qml-runtime-") as directory, ExitStack() as stack:
        work_dir = Path(directory)
        settings = _VerificationSettings(
            SettingsNamespace("Solin", "QML runtime"), work_dir / "settings.ini"
        )
        owner = QWidget()
        owner.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        stack.callback(QCoreApplication.sendPostedEvents, owner, QEvent.Type.DeferredDelete)
        stack.callback(owner.deleteLater)

        toolbar = QQuickWidget(owner)
        _watch_qml_warnings(toolbar, warnings)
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
            defer_load=True,
        )
        _qualify_load(toolbar_load, QML_SHELL_MODULE_URI, "QuickAccessToolbar", deadline=deadline)
        sources["QuickAccessToolbar"] = toolbar.source().toString()

        toggle = QQuickWidget(owner)
        _watch_qml_warnings(toggle, warnings)
        toggle_load = configure_qml_host(
            toggle,
            type_name="TimerToggle",
            clear_color="transparent",
            defer_load=True,
        )
        stack.callback(toggle_load.cancel)
        root = _qualify_load(toggle_load, QML_MODULE_URI, "TimerToggle", deadline=deadline).rootObject()
        if not root.setProperty("checked", True) or root.property("checked") is not True:
            raise RuntimeError("TimerToggle did not expose its checked property")
        sources["TimerToggle"] = toggle.source().toString()

        timer_load = _mount_timer(owner, work_dir, settings, stack)
        _watch_qml_warnings(timer_load.parent(), warnings)
        timer = _qualify_load(timer_load, QML_MODULE_URI, "TimerView", deadline=deadline)
        sources["TimerView"] = timer.source().toString()

        wifi, server = _mount_wifi(owner, work_dir, settings, stack)
        wifi.resize(720, 560)
        owner.resize(wifi.size())
        _watch_qml_warnings(wifi, warnings)
        _qualify_load(wifi.qml_load_handle, QML_MODULE_URI, "WifiReceiveView", deadline=deadline)
        owner.show()
        _qualify_wifi_gallery(wifi, server, work_dir)
        sources["WifiReceiveView"] = wifi.source().toString()
        app.processEvents()
        _remaining_verification_ms(deadline, "checking the received-media gallery")
    if warnings:
        raise RuntimeError("QML runtime emitted warnings:\n" + "\n".join(dict.fromkeys(warnings)))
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
        result["message"] = str(error)
        print(f"QML runtime qualification failed: {error}", file=sys.stderr, flush=True)
        if isinstance(error, ValueError):
            exit_code = 2
    print(json.dumps(result, separators=(",", ":")), flush=True)
    return exit_code
