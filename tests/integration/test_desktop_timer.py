"""Exercises the Timer page without the desktop composer or a Widgets application."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

from scripts.package_qml_runtime import build_qml_archive
from tests._paths import REPO_ROOT


def test_timer_qml_persists_and_restores_in_another_process(tmp_path, compiled_translation_catalogs):
    archive = tmp_path / "timer.rcc"
    build_qml_archive(REPO_ROOT / "src" / "solin" / "qml", archive)
    for phase in ("operate", "resume", "verify", "custom"):
        result = subprocess.run(
            [sys.executable, "-m", "tests.integration.test_desktop_timer", phase, str(archive),
             str(compiled_translation_catalogs)],
            cwd=REPO_ROOT,
            env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=40,
        )
        assert result.returncode == 0, f"{phase}\n{result.stdout}\n{result.stderr}"


def _run(phase: str, archive: Path, catalogs: Path) -> None:
    from unittest.mock import patch

    from PySide6.QtCore import QCoreApplication, QEvent, QObject, QPointF, QResource, QSettings, Qt, QTranslator, QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtQuick import QQuickItem, QQuickWindow
    from PySide6.QtTest import QTest
    from shiboken6 import isValid

    # QtTest itself imports the Widgets bindings. Disallow any subsequent
    # application import of either Widgets module.
    sys.modules["PySide6.QtWidgets"] = None
    sys.modules["PySide6.QtQuickWidgets"] = None

    from solin.core.foundation.runtime_paths import ProfilePaths
    from solin.core.foundation.resources import package_root
    from solin.core.foundation.settings_store import SettingsStore
    from solin.core.meetings.meeting_weeks import current_monday
    from solin.core.profiles.settings import ProfileSettings
    from solin.core.timer.infrastructure import QSettingsTimerRepository, create_profile_timer_session
    from solin.core.timer.models import MeetingType, PartState
    from solin.desktop.timer import create_timer_page_model
    from solin.styles.themes.registry import get_theme

    app = QGuiApplication([])
    root = archive.parent
    for scope in (QSettings.Scope.UserScope, QSettings.Scope.SystemScope):
        QSettings.setPath(QSettings.Format.IniFormat, scope, str(root / scope.name))

    # The organization/application overload still selects the Registry on Windows,
    # even after setDefaultFormat(IniFormat). Use an explicit INI backend here.
    def ini_settings(store: SettingsStore) -> QSettings:
        settings = QSettings(
            QSettings.Format.IniFormat, QSettings.Scope.UserScope,
            store.namespace.organization, store.namespace.application,
        )
        assert Path(settings.fileName()).is_relative_to(root)
        return settings

    SettingsStore._settings = ini_settings

    profile_id = "timer_fixture"
    paths = ProfilePaths.from_roots(data_dir=root / "quick", cache_dir=None, profile_id=profile_id)
    settings = ProfileSettings(profile_id, "SolinDevQml_timer_fixture")
    original = ProfileSettings.for_profile_id(profile_id)
    saved = QSettingsTimerRepository.for_profile_settings(settings)
    original_store = QSettingsTimerRepository.for_profile_settings(original)
    week = current_monday()
    app_owner = QObject()
    if phase == "custom":
        create_profile_timer_session(settings, paths).create_custom_schedule(
            "Fixture <agenda>", first_part_title="Fixture <part>",
            first_part_seconds=120, select=True,
        )
    model = create_timer_page_model(settings, paths, parent=app_owner, time_format=lambda: "HH:mm")
    assert original_store.load_schedule(week, MeetingType.MIDWEEK) is None

    if phase == "verify":
        # The same session factory is used by the original application. It can
        # read a Quick profile when deliberately given the same profile roots.
        restored = create_profile_timer_session(settings, paths)
        stopped = [part for part in restored.schedule.parts if part.state is PartState.STOPPED]
        assert len(stopped) == 1
        assert stopped[0].planned_seconds == 11 * 60
        assert stopped[0].accumulated_seconds >= 59
        assert model.selectedPart["id"] == stopped[0].id
        assert model.clockLabel == model.selectedPart["resultLabel"]
        app_owner.deleteLater()
        QCoreApplication.sendPostedEvents(app_owner, QEvent.Type.DeferredDelete)
        assert not isValid(model)
        return

    engine = QQmlApplicationEngine()
    warnings = []
    engine.warnings.connect(warnings.extend)
    if phase == "resume":
        assert QResource.registerResource(str(archive))
        import_root = "qrc:/qt/qml"
        fixture_url = QUrl(f"{import_root}/timer-fixture.qml")
    else:
        import_root = str(package_root() / "qml")
        fixture_url = QUrl.fromLocalFile(f"{import_root}/timer-fixture.qml")
    engine.addImportPath(import_root)
    engine.setInitialProperties({"timerModel": model, "theme": get_theme("dark").qml_palette()})
    engine.loadData(
        b"""
        import QtQuick
        import Solin.Desktop
        import Solin.Desktop.Timer
        Main {
            id: shell
            width: 920
            height: 560
            required property QtObject timerModel
            enabledDestinations: ["timer"]
            selectedDestination: "timer"
            headerComponent: TimerHeader { timerModel: shell.timerModel; theme: shell.theme }
            pageComponent: TimerPage { timerModel: shell.timerModel; theme: shell.theme }
        }
        """,
        fixture_url,
    )
    assert len(engine.rootObjects()) == 1, [warning.toString() for warning in warnings]
    window, = engine.rootObjects()
    assert isinstance(window, QQuickWindow)
    assert QTest.qWaitForWindowExposed(window, 3000)
    window.requestActivate()
    assert QTest.qWaitForWindowActive(window, 3000)

    def item(name: str) -> QQuickItem:
        pending = [window.contentItem()]
        while pending:
            current = pending.pop()
            if current.objectName() == name:
                return current
            pending.extend(current.childItems())
        raise AssertionError(f"Missing QML item {name}")

    def click(name: str) -> None:
        QCoreApplication.processEvents()
        control = item(name)
        assert control.isVisible() and control.isEnabled(), (
            name, control.isVisible(), control.isEnabled(), model.selectedPart,
        )
        point = control.mapToScene(QPointF(control.width() / 2, control.height() / 2)).toPoint()
        QTest.mouseClick(window, Qt.MouseButton.LeftButton, pos=point)

    try:
        agenda = item("desktopTimerAgenda")
        assert agenda.property("count") == len(model.parts) > 0
        assert item("desktopTimerHeader").width() > 200
        default_label = model.scheduleLabel
        if phase == "custom":
            assert model.scheduleLabel == "Fixture <agenda>"
            assert model.selectedPart["title"] == "Fixture <part>"
            assert not item("desktopTimerNextWeek").isVisible()
            click("desktopTimerToggle")
            assert model.selectedPart["state"] == "running"
            click("desktopTimerToggle")
            assert model.selectedPart["state"] == "stopped"
            restored = create_profile_timer_session(settings, paths)
            assert restored.schedule.parts[0].state is PartState.STOPPED
        elif phase == "operate":
            # Exercise the real header and the grouped agenda with native Qt input.
            click("desktopTimerPreviousWeek")
            assert model.scheduleLabel != default_label and not model.currentWeek
            click("desktopTimerCurrentWeek")
            assert model.scheduleLabel == default_label and model.currentWeek
            click("desktopTimer-weekend")
            assert model.meetingType == "weekend"
            click("desktopTimer-midweek")
            assert model.meetingType == "midweek"
            QCoreApplication.processEvents()
            agenda.forceLayout()
            agenda.forceActiveFocus(Qt.FocusReason.TabFocusReason)
            assert agenda.hasActiveFocus()
            QTest.keyClick(window, Qt.Key.Key_Home)
            assert model.selectedPart["id"] == model.parts[0]["id"]
            QTest.keyClick(window, Qt.Key.Key_Down)
            assert model.selectedPart["id"] == model.parts[1]["id"]
            part_id = model.selectedPart["id"]
            first_id = model.parts[0]["id"]
            click(f"desktopTimerPart-{first_id}")
            assert model.selectedPart["id"] == first_id
            click(f"desktopTimerPart-{part_id}")
            assert model.selectedPart["id"] == part_id

            with patch.object(QSettingsTimerRepository, "save_schedule", side_effect=OSError("disk")):
                click("desktopTimerIncrease")
                assert model.feedback and model.selectedPart["plannedSeconds"] == 600
                click("desktopTimerToggle")
                assert model.feedback and model.selectedPart["state"] == "idle"
            click("desktopTimerIncrease")
            assert not model.feedback and model.selectedPart["plannedSeconds"] == 660
            assert saved.load_schedule(week, MeetingType.MIDWEEK).part_by_id(part_id).planned_seconds == 660
            toggle = item("desktopTimerToggle")
            toggle.forceActiveFocus(Qt.FocusReason.TabFocusReason)
            QTest.keyClick(window, Qt.Key.Key_Return)
            assert model.selectedPart["state"] == "running"
            click("desktopTimerPreviousWeek")
            assert model.feedback and model.currentWeek
            click("desktopTimerIncrease")
            assert not model.feedback and model.selectedPart["plannedSeconds"] == 660
            running = saved.load_schedule(week, MeetingType.MIDWEEK).part_by_id(part_id)
            assert running.state is PartState.RUNNING and running.accumulated_seconds >= 59

            translator = QTranslator()
            assert translator.load(str(catalogs / "solin_pt_BR.qm"))
            title = model.selectedPart["title"]
            app.installTranslator(translator)
            model.retranslate()
            engine.retranslate()
            assert model.selectedPart["title"] != title
            app.removeTranslator(translator)
            window.resize(412, 500)
            QTest.qWait(100)
            assert item("desktopTimerToggle").width() > 0
            assert agenda.height() > 60
            # Leave the run intentionally active. Closing a presentation must
            # preserve the persisted anchor so the next process can resume.
        else:
            assert model.selectedPart["state"] == "running"
            assert model.selectedPart["plannedSeconds"] == 660
            assert model.clockLabel == item("desktopTimerClock").property("text")
            with patch.object(QSettingsTimerRepository, "save_schedule", side_effect=OSError("disk")):
                click("desktopTimerToggle")
                assert model.feedback and model.selectedPart["state"] == "running"
            click("desktopTimerToggle")
            assert model.selectedPart["state"] == "stopped" and not model.feedback
            assert not item("desktopTimerIncrease").isEnabled()
    finally:
        window.close()
        engine.deleteLater()
        QCoreApplication.sendPostedEvents(engine, QEvent.Type.DeferredDelete)
        app_owner.deleteLater()
        QCoreApplication.sendPostedEvents(app_owner, QEvent.Type.DeferredDelete)
    assert not isValid(model)
    assert not warnings, [warning.toString() for warning in warnings]


if __name__ == "__main__":
    _run(sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3]))
