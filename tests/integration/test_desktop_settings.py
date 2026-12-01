from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from scripts.package_qml_runtime import build_qml_archive
from tests._paths import REPO_ROOT


def test_settings_apply_to_quick_and_persist_across_processes(
    tmp_path, compiled_translation_catalogs
):
    archive = tmp_path / "settings.rcc"
    build_qml_archive(REPO_ROOT / "src/solin/qml", archive)
    for phase in ("write", "restore"):
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "tests.integration.test_desktop_settings",
                phase,
                str(tmp_path),
                str(compiled_translation_catalogs),
            ],
            cwd=REPO_ROOT,
            env={
                **os.environ,
                "QT_QPA_PLATFORM": os.environ.get("QT_QPA_PLATFORM", "offscreen"),
                "QT_QUICK_BACKEND": os.environ.get("QT_QUICK_BACKEND", "software"),
                "PYTHONPATH": os.pathsep.join(
                    filter(
                        None,
                        (
                            str(REPO_ROOT / "src"),
                            os.environ.get("PYTHONPATH"),
                        ),
                    )
                ),
            },
            capture_output=True,
            text=True,
            timeout=40,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert f"settings smoke passed: {phase}" in result.stdout


def _exercise(phase: str, root: Path, catalogs: Path) -> None:
    sys.modules["PySide6.QtWidgets"] = None
    sys.modules["PySide6.QtQuickWidgets"] = None

    from unittest.mock import patch

    from PySide6.QtCore import QSettings
    from PySide6.QtGui import QGuiApplication
    from solin.core.foundation.settings_store import SettingsStore

    app = QGuiApplication([])

    def isolated_settings(store):
        file = root / "ini" / store.namespace.organization / (store.namespace.application + ".ini")
        return QSettings(str(file), QSettings.Format.IniFormat)

    with patch.object(SettingsStore, "_settings", isolated_settings):
        _exercise_with_storage(phase, root, catalogs, app)


def _exercise_with_storage(phase, root, catalogs, app):
    import json
    import time
    from unittest.mock import patch

    from PySide6.QtCore import (
        Q_ARG,
        QCoreApplication,
        QEvent,
        QEventLoop,
        QMetaObject,
        QObject,
        QResource,
        QTimer,
        QUrl,
        qInstallMessageHandler,
    )
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtTest import QSignalSpy
    from shiboken6 import delete

    from solin.core.foundation.constants import QSETTINGS_GLOBAL_APP
    from solin.core.foundation.settings_keys import SettingsKey
    from solin.core.foundation.settings_store import GlobalSettingsStore, SettingsStore
    from solin.core.i18n.manager import LanguageManager
    from solin.core.jw.language_settings import JWLanguageSettingsStore
    from solin.core.meetings.schedule_settings import MeetingScheduleSettingsStore
    from solin.core.profiles.settings import ProfileSettings
    from solin.desktop.settings import create_settings_page_model

    global_settings = GlobalSettingsStore(
        SettingsStore.for_namespace("SolinQmlTest", QSETTINGS_GLOBAL_APP)
    )
    original_global = GlobalSettingsStore.create()
    profile_a = ProfileSettings("one", "SolinQmlTest_one")
    profile_b = ProfileSettings("two", "SolinQmlTest_two")
    original_profile = ProfileSettings.for_profile_id("one")
    media_settings = JWLanguageSettingsStore.for_profile_settings(profile_a)
    cache = root / "jw_languages.json"
    german = {"code": "X", "vernacular": "Deutsch", "name": "German"}
    sign = {"code": "ASE", "vernacular": "American Sign Language", "isSignLanguage": True}
    if phase == "write":
        original_global.set_bootstrap_language("fr_FR")
        original_profile.app_settings().set_app_language("fr_FR")
        original_profile.app_settings().set_app_theme_id("dark")
        global_settings.set_bootstrap_language("en")
        media_settings.legacy_settings.set_value(SettingsKey.LEGACY_JW_LANGUAGE, "X")
        assert media_settings.media_language_code() == "X"
        cache.write_text(
            json.dumps({"_fetched_at": time.time() - 40 * 86400, "languages": [german]}),
            encoding="utf-8",
        )

    warnings = []
    previous_message_handler = qInstallMessageHandler(
        lambda _kind, _context, text: warnings.append(text)
    )
    owner = QObject(app)
    language = LanguageManager(
        catalog_directory=catalogs,
        global_settings=global_settings,
        jw_languages_cache_file=cache,
        jw_language_settings_store_factory=JWLanguageSettingsStore.for_profile_settings,
        parent=owner,
    )
    expected_bootstrap = "en" if phase == "write" else "es"
    assert language.current_code == expected_bootstrap
    language.activate_profile(profile_a)
    model = create_settings_page_model(profile_a, language, parent=owner)
    engine = QQmlApplicationEngine()
    language.language_changed.connect(engine.retranslate)
    if phase == "write":
        engine.addImportPath(str(REPO_ROOT / "src/solin/qml"))
    else:
        assert QResource.registerResource(str(root / "settings.rcc"))
    engine.setInitialProperties({"settings": model})

    def wait_until(predicate, message):
        loop = QEventLoop()
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            if predicate():
                return
            QTimer.singleShot(20, loop.quit)
            loop.exec()
        raise AssertionError(message)

    outcome = OSError("fixture unavailable") if phase == "write" else None

    def fetch_languages(*_args, **_kwargs):
        if outcome is not None:
            raise outcome
        return {"languages": [german, sign]}

    def control(name):
        item = window.findChild(QObject, "desktopSettings" + name)
        assert item is not None, name
        return item

    def choose(name, value):
        choice = control(name)
        index = choice.indexOfValue(value)
        assert index >= 0, (name, value)
        choice.setProperty("currentIndex", index)
        assert QMetaObject.invokeMethod(choice, "activated", Q_ARG(int, index))
        assert choice.property("currentValue") == value

    def toggle_motion():
        checkbox = control("ReduceMotion")
        assert QMetaObject.invokeMethod(checkbox, "click")

    def choose_media(code):
        option = next(option for option in model.mediaLanguageOptions if option["value"] == code)
        assert QMetaObject.invokeMethod(control("MediaLanguage"), "click")
        assert control("MediaPicker").property("visible")
        search = control("MediaSearch")
        search.setProperty("text", option["label"])
        wait_until(
            lambda: control("MediaOptions").property("count") == 1,
            "language filter did not narrow results",
        )
        assert QMetaObject.invokeMethod(search, "accepted")
        assert model.mediaLanguage == code
        assert control("MediaLanguage").property("text") == option["label"]

    window = None
    try:
        with patch("solin.core.jw.languages.get_json", side_effect=fetch_languages):
            engine.loadData(
                b"""
                import QtQuick
                import Solin.Desktop
                import Solin.Desktop.Settings
                Main {
                    id: host
                    required property QtObject settings
                    width: 360
                    height: 410
                    theme: settings.palette
                    reduceMotion: settings.reduceMotion
                    enabledDestinations: ["settings"]
                    selectedDestination: "settings"
                    pageComponent: SettingsPage { settingsModel: host.settings; theme: host.theme }
                    headerComponent: SettingsHeader { theme: host.theme }
                }
                """,
                QUrl("qrc:/SettingsSmoke.qml"),
            )
            assert engine.rootObjects(), warnings
            (window,) = engine.rootObjects()
            wait_until(window.isExposed, "settings window was not exposed")
            assert control("Page").property("width") >= 300
            assert control("Scroll").property("contentHeight") > control("Scroll").property(
                "height"
            )
            assert control("Theme").property("width") < control("Page").property("width")

            if phase == "write":
                assert model.themeId == "dark"
                assert not window.property("reduceMotion")
                assert not control("Time_midweek").property("enabled")
                assert model.mediaLanguage == "X"
                wait_until(lambda: model.mediaLanguagesFailed, "failed refresh did not surface")
                assert control("MediaRetry").property("visible")
                assert control("MediaLanguage").property("text") == german["vernacular"]
                choose_media("")
                assert model.mediaLanguage == ""
                assert language.media_api_code == language.api_code

                outcome = None
                assert QMetaObject.invokeMethod(control("MediaRetry"), "click")
                wait_until(
                    lambda: any(option["value"] == "ASE" for option in model.mediaLanguageOptions),
                    "real language worker did not publish the refreshed list",
                )
                assert not model.mediaLanguagesFailed
                choose_media("ASE")
                assert language.is_media_sign_language
                choose_media("")
                assert not language.is_media_sign_language
                header = control("Header")
                header_label = next(item for item in header.children() if item.property("text"))
                original_label = header_label.property("text")
                original_palette = window.property("color")
                choose("InterfaceLanguage", "pt_BR")
                wait_until(
                    lambda: header_label.property("text") != original_label,
                    "header did not retranslate",
                )
                assert profile_a.app_settings().app_language() == "pt_BR"
                assert global_settings.bootstrap_language() == "pt_BR"

                choose("Theme", "light")
                assert window.property("color") != original_palette
                assert not model.palette["isDark"]
                toggle_motion()
                assert window.property("reduceMotion")
                assert QMetaObject.invokeMethod(window, "openSidebar")
                assert window.property("sidebarActive")
                assert QMetaObject.invokeMethod(window, "closeSidebar")
                assert not window.property("sidebarActive")

                schedule_events = QSignalSpy(model.meetingScheduleChanged)
                choose("Day_midweek", 2)
                time_input = control("Time_midweek")
                assert time_input.property("enabled")
                assert schedule_events.count() == 1
                time_input.setProperty("text", "29:12")
                assert QMetaObject.invokeMethod(time_input, "editingFinished")
                assert model.error == "invalidTime" and schedule_events.count() == 1
                assert control("Error").property("visible")
                time_input.setProperty("text", "8:05")
                assert QMetaObject.invokeMethod(time_input, "editingFinished")
                assert time_input.property("text") == "08:05"
                assert not model.error and schedule_events.count() == 2
                assert (
                    MeetingScheduleSettingsStore.for_profile_settings(profile_a)
                    .load()
                    .midweek.time_text
                    == "08:05"
                )

                with patch.object(SettingsStore, "set_value", side_effect=OSError("read-only")):
                    model.setTheme("dark")
                    assert model.error == "writeFailed" and model.themeId == "light"
                    assert control("Theme").property("currentValue") == "light"
                model.setTheme("invalid")
                assert model.themeId == "light"
            else:
                assert language.current_code == "pt_BR"
                assert global_settings.bootstrap_language() == "pt_BR"
                assert model.themeId == "light" and window.property("reduceMotion")
                assert model.meetings["midweek"] == {"day": 2, "time": "08:05"}
                assert model.mediaLanguage == ""
                assert control("Time_midweek").property("text") == "08:05"

            model.close()
            model.close()
            model.setReduceMotion(False)
            assert model.reduceMotion
            window.close()
            engine.deleteLater()
            QCoreApplication.sendPostedEvents(engine, QEvent.Type.DeferredDelete)
            window = engine = None

        language.activate_profile(profile_b)
        other_model = create_settings_page_model(profile_b, language, parent=owner)
        if phase == "write":
            assert other_model.interfaceLanguage == "pt_BR"
            other_model.setInterfaceLanguage("es")
            other_model.setMediaLanguage("X")
            assert global_settings.bootstrap_language() == "es"
        assert other_model.interfaceLanguage == "es"
        assert other_model.themeId == "dark" and not other_model.reduceMotion
        assert other_model.meetings["midweek"]["day"] == -1
        assert other_model.mediaLanguage == "X"
        other_model.close()
        assert original_global.bootstrap_language() == "fr_FR"
        assert original_profile.app_settings().app_language() == "fr_FR"
        assert original_profile.app_settings().app_theme_id() == "dark"
    finally:
        model.close()
        if engine is not None:
            if window is not None:
                window.close()
            engine.deleteLater()
            QCoreApplication.sendPostedEvents(engine, QEvent.Type.DeferredDelete)
        language.shutdown()
        delete(owner)
        if phase == "restore":
            QResource.unregisterResource(str(root / "settings.rcc"))
        qInstallMessageHandler(previous_message_handler)

    assert not [message for message in warnings if ".qml:" in message], warnings
    print(f"settings smoke passed: {phase}")


if __name__ == "__main__":
    _exercise(sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3]))
