from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.package_qml_runtime import build_qml_archive
from tests._paths import REPO_ROOT


@pytest.mark.parametrize("packaged", [False, True], ids=["source", "rcc"])
def test_meetings_use_persisted_trees_and_prepare_from_quick(
    tmp_path, compiled_translation_catalogs, packaged
):
    qml = REPO_ROOT / "src/solin/qml"
    if packaged:
        archive = tmp_path / "meetings.rcc"
        build_qml_archive(qml, archive)
        qml = archive
    platform = os.environ.get("QT_QPA_PLATFORM", "offscreen")
    environment = {
        **os.environ,
        "QT_QPA_PLATFORM": platform,
        "QT_QUICK_BACKEND": os.environ.get("QT_QUICK_BACKEND", "software"),
        "PYTHONPATH": os.pathsep.join(
            filter(None, (str(REPO_ROOT / "src"), os.environ.get("PYTHONPATH")))
        ),
    }
    if sys.platform == "win32" and platform == "offscreen" and "WINDIR" in os.environ:
        environment.setdefault("QT_QPA_FONTDIR", str(Path(os.environ["WINDIR"]) / "Fonts"))
    try:
        result = subprocess.run(
            [
                sys.executable,
                "-u",
                "-m",
                "tests.integration.test_desktop_meetings",
                str(tmp_path),
                str(compiled_translation_catalogs),
                str(qml),
            ],
            cwd=REPO_ROOT,
            env=environment,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except subprocess.TimeoutExpired as exc:
        output = b"\n".join(stream for stream in (exc.stdout, exc.stderr) if stream)
        pytest.fail(f"{exc}\n{output.decode(errors='replace')}", pytrace=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "meetings smoke passed" in result.stdout


def _exercise(root: Path, catalogs: Path, qml: Path) -> None:
    import threading
    from datetime import timedelta
    from time import monotonic
    from unittest.mock import patch

    sys.modules["PySide6.QtWidgets"] = None
    sys.modules["PySide6.QtQuickWidgets"] = None

    from PySide6.QtCore import (
        QObject,
        QPointF,
        QResource,
        QSettings,
        Qt,
        QUrl,
        qInstallMessageHandler,
    )
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtQuick import QQuickWindow
    from PySide6.QtTest import QTest
    from shiboken6 import delete
    from solin.core.foundation.settings_store import GlobalSettingsStore, SettingsStore
    from solin.core.i18n.manager import LanguageManager
    from solin.core.jw.language_settings import JWLanguageSettingsStore
    from solin.core.media.cache import MediaCacheManager
    from solin.core.media.publication_assets import PublicationAssetStore
    from solin.core.media.settings import MediaSettingsStore
    from solin.core.meetings.content_policy import MeetingContentOperation
    from solin.core.meetings.jwpub_cache import JwpubChecksumStore
    from solin.core.meetings.meeting_weeks import current_monday, selectable_meeting_weeks
    from solin.core.meetings.models import MeetingMedia
    from solin.core.meetings.publication_worker import JwpubWorker
    from solin.core.meetings.publications import JwpubService
    from solin.core.meetings.tree_store import (
        MeetingTreeOverview,
        MeetingTreeStore,
        make_meeting_tree_key,
    )
    from solin.core.profiles.settings import ProfileSettings
    from solin.desktop.meetings import create_meetings_page_model
    from solin.styles.themes.registry import get_theme

    app = QGuiApplication([])
    qt_warnings = []

    def on_qt_message(_kind, _context, message):
        print(message, file=sys.stderr, flush=True)
        # The shared shell still encodes sidebar icons with Qt.btoa(string).
        if not message.startswith("Qt.btoa(string): This method is deprecated."):
            qt_warnings.append(message)

    previous_handler = qInstallMessageHandler(on_qt_message)
    first_request = threading.Event()
    release_first = threading.Event()
    requests = []
    today = current_monday()
    next_week = today + timedelta(weeks=1)

    def synthetic_content(worker, monday, _issue, request):
        requests.append((monday, request.operation, request.publications))
        if request.operation == MeetingContentOperation.CHECK:
            return
        if monday == next_week:
            for publication in request.publications:
                worker._emit_error(monday.isoformat(), publication, "NOT_FOUND")
            return
        if not first_request.is_set():
            first_request.set()
            worker._emit_progress(monday.isoformat(), "wt", 40)
            if release_first.wait(8):
                worker._emit_error(monday.isoformat(), "wt", "fixture offline")
            return
        media = MeetingMedia(multimedia_id=1, mime_type="audio/mpeg", label="Study recording")
        data = worker._new_week_data(
            monday,
            wt_status="ready",
            wt_issue="20260100",
            wt_study_title="Prepared study",
            wt_all_media=[media],
        )
        worker._emit_if_active(worker.wt_done, monday.isoformat(), data)

    def isolated_settings(store):
        file = root / "ini" / store.namespace.organization / (store.namespace.application + ".ini")
        return QSettings(str(file), QSettings.Format.IniFormat)

    def await_condition(predicate):
        deadline = monotonic() + 6
        while not predicate() and monotonic() < deadline:
            QTest.qWait(20)
        assert predicate(), qt_warnings

    with (
        patch.object(SettingsStore, "_settings", isolated_settings),
        patch.object(JwpubWorker, "_execute_content_request", synthetic_content),
    ):
        owner = QObject(app)
        global_settings = GlobalSettingsStore(
            SettingsStore.for_namespace("QuickMeetings", "Global")
        )
        global_settings.set_bootstrap_language("en")
        language = LanguageManager(
            catalog_directory=catalogs,
            global_settings=global_settings,
            jw_languages_cache_file=root / "languages.json",
            jw_language_settings_store_factory=JWLanguageSettingsStore.for_profile_settings,
            parent=owner,
        )
        settings = ProfileSettings("one", "QuickMeetings_one")
        language.activate_profile(settings)
        language.jw_lang_service.set_media_api_code("E")
        path = root / "profile-one" / "meeting_trees.json"
        store = MeetingTreeStore(path)
        sibling = MeetingTreeStore(root / "profile-two" / "meeting_trees.json")
        canonical = [
            {
                "id": "section",
                "type": "section",
                "title": "LIVING AS CHRISTIANS",
                "section_code": "lc",
                "meeting_generated": True,
                "children": [
                    {"id": "marker", "type": "marker", "text": "Operator cue"},
                    {"id": "media", "type": "media", "title": "Saved image", "media_type": "image"},
                ],
            }
        ]
        key = make_meeting_tree_key("mwb", today, "E", "20260100")
        store.save(key, canonical, "saved", overview=MeetingTreeOverview("Saved midweek", 1))
        previous_key = make_meeting_tree_key("mwb", today - timedelta(weeks=1), "E", "20260100")
        store.save(previous_key, [], "saved", overview=MeetingTreeOverview("Previous midweek", 0))
        other_key = make_meeting_tree_key("mwb", today, "T", "20260100")
        store.save(other_key, [], "saved", overview=MeetingTreeOverview("Another language", 0))

        def unexpected_download(_parent):
            raise AssertionError("preparing structure must not prefetch audio/video")

        cache = MediaCacheManager(
            root / "media", downloader_factory=unexpected_download, parent=owner
        )
        prefetch_batches = []
        cache.prefetch_batch_changed.connect(lambda *batch: prefetch_batches.append(batch))
        publication_service = JwpubService(
            root / "jwpub",
            JwpubChecksumStore(root / "jwpub" / "checksums.json"),
            owner,
            asset_store=PublicationAssetStore(root / "assets"),
        )
        model = create_meetings_page_model(
            settings,
            language,
            store=store,
            publication_service=publication_service,
            cache_manager=cache,
            parent=owner,
        )
        engine = QQmlApplicationEngine()
        language.language_changed.connect(engine.retranslate)
        if qml.is_dir():
            engine.addImportPath(str(qml))
        else:
            assert QResource.registerResource(str(qml))
        engine.setInitialProperties({"bridge": model, "theme": get_theme("dark").qml_palette()})
        try:
            engine.loadData(
                b"""
                import QtQuick
                import Solin.Desktop
                import Solin.Desktop.Meetings
                Main {
                    id: shell
                    required property QtObject bridge
                    width: 740
                    height: 540
                    reduceMotion: true
                    selectedDestination: "meetings"
                    enabledDestinations: ["meetings"]
                    pageCanGoBack: bridge.canGoBack
                    onBackRequested: bridge.goBack()
                    pageComponent: MeetingsPage { meetingsModel: shell.bridge; theme: shell.theme }
                    headerComponent: MeetingsHeader { meetingsModel: shell.bridge; theme: shell.theme }
                }
                """,
                QUrl("qrc:/MeetingsHarness.qml"),
            )
            assert engine.rootObjects(), qt_warnings
            window = engine.rootObjects()[0]
            assert isinstance(window, QQuickWindow)
            await_condition(window.isExposed)

            def find_item(name):
                items = [window.contentItem()]
                while items:
                    item = items.pop()
                    if item.objectName() == name:
                        return item
                    items.extend(item.childItems())
                raise AssertionError(f"{name}: {qt_warnings}")

            def click(name):
                item = find_item(name)
                assert item.isVisible() and item.isEnabled(), name
                point = item.mapToScene(QPointF(item.width() / 2, item.height() / 2))
                QTest.mouseClick(
                    window,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                    point.toPoint(),
                )

            def card(publication):
                return next(row for row in model.cards if row["publication"] == publication)

            assert len(model.weeks) == len(selectable_meeting_weeks())
            assert model.weeks[0]["key"] == selectable_meeting_weeks()[0].isoformat()
            assert model.selectedWeek == today.isoformat()
            assert card("mwb")["title"] == "Saved midweek"
            assert card("wt")["action"] == "download"
            click("desktopMeetingsOpen_mwb")
            await_condition(lambda: window.property("canGoBack"))
            assert model.detailTitle == "Saved midweek"
            assert [(row["kind"], row["depth"]) for row in model.detailRows] == [
                ("section", 0),
                ("marker", 1),
                ("media", 1),
            ]
            assert model.detailRows[1]["title"] == "Operator cue"
            badge = model.detailRows[2]["badge"]
            original_week_label = model.weekLabel
            language.preview_language("pt_BR")
            await_condition(lambda: model.weekLabel != original_week_label)
            assert model.detailRows[2]["badge"] != badge
            canonical[0]["children"][1]["title"] = "Updated local image"
            store.save(key, canonical, "saved", overview=MeetingTreeOverview("Saved midweek", 1))
            await_condition(lambda: model.detailRows[2]["title"] == "Updated local image")
            click("desktopBack")
            assert not model.canGoBack
            assert model.selectedWeek == today.isoformat()

            click("desktopMeetingsPreviousWeek")
            assert card("mwb")["title"] == "Previous midweek"
            click("desktopMeetingsCurrentWeek")
            assert card("wt")["action"] == "download"
            click("desktopMeetingsPrepare_wt")
            await_condition(first_request.is_set)
            await_condition(lambda: card("wt")["progress"] == 40)
            click("desktopMeetingsPreviousWeek")
            release_first.set()
            await_condition(lambda: card("mwb")["title"] == "Previous midweek")
            assert card("wt")["action"] == "download"
            click("desktopMeetingsCurrentWeek")
            await_condition(lambda: card("wt")["action"] == "retry")
            click("desktopMeetingsPrepare_wt")
            await_condition(lambda: card("wt")["status"] == "ready")
            click("desktopMeetingsOpen_wt")
            assert model.detailTitle == "Prepared study"
            assert any(row["title"] == "Study recording" for row in model.detailRows)
            assert MeetingTreeStore(path).snapshots_for_week(today, "E")["wt"].overview.title
            assert not sibling.snapshots_for_week(today, "E")
            assert any(
                operation == MeetingContentOperation.UPDATE and pubs == {"wt"}
                for _week, operation, pubs in requests
            )
            assert not prefetch_batches

            language.jw_lang_service.set_media_api_code("T")
            assert not model.canGoBack
            assert card("mwb")["title"] == "Another language"
            assert card("wt")["action"] == "download"
            model.selectWeek("invalid")
            assert model.selectedWeek == today.isoformat()
            MediaSettingsStore.for_profile_settings(settings).set_meetings_auto_download(True)
            click("desktopMeetingsNextWeek")
            await_condition(
                lambda: all(card(pub)["status"] == "unavailable" for pub in ("mwb", "wt"))
            )
            assert requests[-1] == (next_week, MeetingContentOperation.PREPARE, {"mwb", "wt"})
            if app.platformName() == "windows":
                assert not window.grabWindow().isNull()
        finally:
            release_first.set()
            delete(engine)
            model.close()
            model.close()
            language.shutdown()
            delete(owner)
            qInstallMessageHandler(previous_handler)

    assert not qt_warnings, qt_warnings
    print("meetings smoke passed")


if __name__ == "__main__":
    import faulthandler

    faulthandler.dump_traceback_later(15)
    try:
        _exercise(*(Path(value) for value in sys.argv[1:]))
    finally:
        faulthandler.cancel_dump_traceback_later()
