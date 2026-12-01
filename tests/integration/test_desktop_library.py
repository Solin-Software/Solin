from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler

from scripts.package_qml_runtime import build_qml_archive
from tests._http import ThreadingLoopbackHTTPServer
from tests._paths import REPO_ROOT


_PAYLOAD = b"fixture media bytes" * 256


class _Downloads(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path not in ("/dawn.mp4", "/echo.mp3"):
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(_PAYLOAD)))
        self.end_headers()
        self.wfile.write(_PAYLOAD)

    def log_message(self, *_args) -> None:
        pass


def test_desktop_library_with_persistent_downloads_and_no_widgets(
    tmp_path, compiled_translation_catalogs
):
    build_qml_archive(REPO_ROOT / "src/solin/qml", tmp_path / "library.rcc")
    with ThreadingLoopbackHTTPServer(_Downloads) as server:
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        try:
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "tests.integration.test_desktop_library",
                    str(tmp_path),
                    f"http://127.0.0.1:{server.server_port}",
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
                timeout=35,
            )
        finally:
            server.shutdown()
            worker.join()
    assert result.returncode == 0, result.stdout + result.stderr
    assert "library smoke passed" in result.stdout


def _exercise(root, base_url, translations):
    # A subprocess gives this smoke its own QGuiApplication and native teardown.
    sys.modules["PySide6.QtWidgets"] = None
    sys.modules["PySide6.QtQuickWidgets"] = None
    from pathlib import Path
    from unittest.mock import patch

    from PySide6.QtCore import (
        QCoreApplication,
        QEvent,
        QEventLoop,
        QMetaObject,
        QObject,
        QResource,
        Qt,
        QUrl,
        Signal,
        QTimer,
        QTranslator,
        qInstallMessageHandler,
    )
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtTest import QSignalSpy, QTest
    from shiboken6 import delete

    from solin.bootstrap.media import MediaComposition
    from solin.core.foundation.runtime_paths import RuntimePaths
    from solin.core.jw.song_media import JWSongsFetchResult
    from solin.core.jw.songs import JWSongsStore
    from solin.core.media.cache_delete import CacheDeletionSessionFactory
    from solin.core.media.cache_listing import scan_cached_media_items
    from solin.desktop.library import create_library_page_model

    class MediaLanguage(QObject):
        media_language_changed = Signal(str)

    class Language(QObject):
        language_changed = Signal(str)
        jw_lang_service = MediaLanguage()
        api_code = "E"
        media_api_code = "E"
        is_media_sign_language = False

    release_songs = threading.Event()

    def fetch_songs(request, *, force, **_kwargs):
        if force:
            release_songs.wait(3)
        if request.audio_mode:
            items = [{"number": 10, "title": "Echo", "url": base_url + "/echo.mp3"}]
        else:
            items = [
                {"number": 1, "title": "Dawn", "url": base_url + "/dawn.mp4"},
                {"number": 2, "title": "Unavailable", "url": base_url + "/missing.mp4"},
                {"number": 10, "title": "Twilight", "url": base_url + "/unused.mp4"},
            ]
        return JWSongsFetchResult(items, "Songs", 12, False)

    clip_started, release_clip = threading.Event(), threading.Event()

    def fetch_clips(code, _force, **_kwargs):
        if code == "SLOW":
            clip_started.set()
            release_clip.wait(3)
        if code == "ERR":
            raise OSError("catalog unavailable")
        return [{"title": "Original", "url": base_url + "/dawn.mp4"}], 12, False

    def wait_until(predicate, label):
        loop = QEventLoop()
        deadline = time.monotonic() + 7
        while time.monotonic() < deadline:
            if predicate():
                return
            QTimer.singleShot(25, loop.quit)
            loop.exec()
        raise AssertionError(label)

    def visual_item(item, name, *, visible=True, row=None):
        def belongs_to_row(child):
            if row is None:
                return True
            role, key = row
            ancestor = child.parentItem()
            while ancestor is not None:
                if ancestor.property(role) == key:
                    return True
                ancestor = ancestor.parentItem()
            return False

        for child in item.childItems():
            if (
                child.objectName() == name
                and (not visible or child.isVisible())
                and belongs_to_row(child)
            ):
                return child
            match = visual_item(child, name, visible=visible, row=row)
            if match is not None:
                return match
        return None

    def get(name, *, row=None):
        child = visual_item(window.contentItem(), name, row=row)
        assert child is not None, name
        return child

    def click(name, *, row=None):
        def enabled():
            item = visual_item(window.contentItem(), name, row=row)
            return item is not None and item.isEnabled()

        wait_until(enabled, f"{name} did not become enabled")
        item = get(name, row=row)
        clicked = QSignalSpy(item.clicked)
        assert QMetaObject.invokeMethod(item, "click"), name
        assert clicked.count() == 1, name

    def search(text):
        get("desktopLibrarySearch").forceActiveFocus(Qt.FocusReason.TabFocusReason)
        QTest.keyClick(window, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        QTest.keyClick(window, Qt.Key.Key_Backspace)
        for key in text:
            QTest.keyClick(window, ord(key.upper()))
        assert model.query.casefold() == text, (model.query, text)

    def rows(count):
        view = visual_item(window.contentItem(), "desktopLibraryRows", visible=False)
        assert view is not None
        wait_until(lambda: view.property("count") == count, f"expected {count} rows")

    def mount(*, packaged=False, **services):
        nonlocal model, engine, window, owner, media, songs
        owner = QObject(app)
        media = MediaComposition(owner, paths.media_cache_dir, paths.thumb_cache_dir)
        songs = JWSongsStore(paths.cache_dir, owner)
        model = create_library_page_model(
            language,
            paths,
            parent=owner,
            cache_manager=media.cache_manager,
            songs_store=songs,
            **services,
        )
        engine = QQmlApplicationEngine()
        if not packaged:
            engine.addImportPath(str(REPO_ROOT / "src/solin/qml"))
        engine.setInitialProperties({"library": model})
        engine.loadData(
            b"""
            import QtQuick
            import QtQuick.Layouts
            import Solin.Desktop.Library
            Window {
                id: host
                required property QtObject library
                readonly property var tokens: ({
                    bg: "#15171a", surfaceChrome: "#27292c", borderChrome: "#55585e",
                    textPrimary: "#f0f0f2", textSecondary: "#c8c8ca",
                    hover: "#33353a", hoverStrong: "#44454a",
                    accent: "#86b4ff", accentMuted: "#456699", accentTint: "#29364a"
                })
                width: 320
                height: 430
                visible: true
                color: tokens.bg
                ColumnLayout {
                    anchors.fill: parent
                    LibraryHeader {
                        Layout.fillWidth: true
                        library: host.library
                        theme: host.tokens
                    }
                    LibraryPage {
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        library: host.library
                        theme: host.tokens
                    }
                }
            }
        """,
            QUrl("qrc:/LibrarySmoke.qml"),
        )
        assert engine.rootObjects(), qml_messages
        (window,) = engine.rootObjects()
        wait_until(lambda: window.isExposed(), "window did not render")

    def unmount():
        nonlocal model, engine, window, owner, media, songs
        model.close()
        model.close()
        window.close()
        delete(engine)
        engine = window = None
        media.cache_manager.cancel_all()
        media.shutdown()
        songs.shutdown()
        delete(owner)
        owner = media = songs = None
        model = None
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        QCoreApplication.processEvents()

    app = QGuiApplication([])
    language = Language(app)
    paths = RuntimePaths.from_roots(data_dir=Path(root) / "data", cache_dir=Path(root) / "cache")
    paths.ensure_dirs()
    qml_messages: list[str] = []
    old_handler = qInstallMessageHandler(lambda _kind, _context, msg: qml_messages.append(msg))
    archive = str(Path(root) / "library.rcc")
    translator = QTranslator(app)
    assert translator.load(str(Path(translations) / "solin_pt_BR.qm"))
    model = engine = window = owner = media = songs = None
    catalog_calls, cached_calls = [], []
    try:
        with (
            patch("solin.core.jw.songs.fetch_song_media", fetch_songs),
            patch("solin.core.jw.clip_fetch.fetch_clips", fetch_clips),
        ):
            mount(
                play_catalog=lambda *args: catalog_calls.append(args),
                play_cached=lambda *args: cached_calls.append(args),
            )
            rows(3)
            request = songs.request_for(api_code="E", fallback_code="E")
            queued_cache_result = QSignalSpy(songs.songs_ready)
            songs.ensure_loaded(request)
            songs.ensure_loaded(request, force=True)
            model.refresh()
            try:
                wait_until(
                    lambda: queued_cache_result.count() > 0, "queued cache result did not arrive"
                )
                assert model.status == "loading"
            finally:
                release_songs.set()
            rows(3)

            tab = get("desktopLibrarySection_downloads")
            before = tab.property("text")
            assert app.installTranslator(translator)
            engine.retranslate()
            wait_until(
                lambda: get("desktopLibrarySection_downloads").property("text") != before,
                "library labels did not update after installing Solin's catalog",
            )
            search("1")
            rows(1)
            dawn = ("sourceUrl", base_url + "/dawn.mp4")
            click("desktopLibraryPlayCatalogItem", row=dawn)
            assert catalog_calls[-1][:2] == ("songs", base_url + "/dawn.mp4")
            click("desktopLibraryDownloadItem", row=dawn)
            wait_until(
                lambda: len(scan_cached_media_items(paths.media_cache_dir)) == 1, "file not saved"
            )

            search("unavailable")
            rows(1)
            missing = ("sourceUrl", base_url + "/missing.mp4")
            click("desktopLibraryDownloadItem", row=missing)
            wait_until(lambda: model.feedback == "downloadError", "download failure not shown")
            wait_until(
                get("desktopLibraryDownloadItem", row=missing).isEnabled,
                "failed download cannot be retried",
            )

            search("")
            model.setAudioMode(True)
            rows(1)
            click("desktopLibraryDownloadItem", row=("sourceUrl", base_url + "/echo.mp3"))
            wait_until(
                lambda: len(scan_cached_media_items(paths.media_cache_dir)) == 2, "audio not saved"
            )
            click("desktopLibrarySection_clips")
            rows(1)
            language.media_api_code = "ERR"
            language.is_media_sign_language = True
            language.jw_lang_service.media_language_changed.emit("ERR")
            wait_until(lambda: model.status == "error", "catalog failure not shown")
            assert not model.audioAvailable
            language.media_api_code = "E"
            language.jw_lang_service.media_language_changed.emit("E")
            rows(1)

            click("desktopLibrarySection_downloads")
            rows(2)
            wait_until(
                get("desktopLibrarySelectVisible").isEnabled, "downloads didn't become selectable"
            )
            click("desktopLibrarySelectVisible")
            click("desktopLibraryDelete")
            assert model.confirmationCount == 2
            unmount()
            assert QResource.registerResource(archive)

            denied = True

            def fail_once(_path):
                if denied:
                    raise PermissionError("test cache permission failure")
                return None  # allow the usual cache remover to handle this path

            mount(
                packaged=True,
                play_cached=lambda *args: cached_calls.append(args),
                deletion_factory=CacheDeletionSessionFactory(additional_remover=fail_once),
            )
            click("desktopLibrarySection_downloads")
            rows(2)
            wait_until(get("desktopLibrarySelectVisible").isEnabled, "reopened cache not ready")
            assert not model.catalogPlaybackAvailable
            alpha = next(
                item
                for item in scan_cached_media_items(paths.media_cache_dir)
                if item.media_type == "video"
            )
            assert Path(alpha.path).read_bytes() == _PAYLOAD
            click("desktopLibraryFilter_video")
            rows(1)
            video = ("sourcePath", alpha.path)
            click("desktopLibraryPlayDownloadedItem", row=video)
            assert cached_calls[-1][:3] == (alpha.path, "video", base_url + "/dawn.mp4")
            click("desktopLibrarySelectItem", row=video)
            assert model.selectedCount == 1
            search("echo")
            rows(0)
            assert model.selectedCount == 0
            model.toggleDownloadedSelection(alpha.path)
            model.confirmDeletion()
            assert model.selectedCount == 0 and Path(alpha.path).exists()

            click("desktopLibraryFilter_all")
            rows(1)
            click("desktopLibrarySelectVisible")
            click("desktopLibraryDelete")
            assert model.confirmationCount == 1
            QTest.keyClick(window, Qt.Key.Key_Escape)
            wait_until(lambda: model.confirmationCount == 0, "cancel did not clear confirmation")
            assert len(scan_cached_media_items(paths.media_cache_dir)) == 2
            click("desktopLibraryDelete")
            wait_until(
                lambda: (
                    visual_item(window.contentItem(), "desktopLibraryAcceptDeletion") is not None
                ),
                "confirmation dialog did not open",
            )
            click("desktopLibraryAcceptDeletion")
            wait_until(lambda: model.feedback == "deleteError", "deletion failure not shown")
            wait_until(get("desktopLibraryDelete").isEnabled, "failed selection was not retained")
            assert len(scan_cached_media_items(paths.media_cache_dir)) == 2
            denied = False
            click("desktopLibraryDelete")
            click("desktopLibraryAcceptDeletion")
            rows(0)
            (remaining,) = scan_cached_media_items(paths.media_cache_dir)
            assert remaining == alpha
            assert sorted(path.name for path in paths.media_cache_dir.iterdir()) == sorted(
                [Path(alpha.path).name, Path(alpha.path).name + ".done"]
            )
            language.media_api_code = "SLOW"
            language.jw_lang_service.media_language_changed.emit("SLOW")
            click("desktopLibrarySection_clips")
            wait_until(clip_started.is_set, "teardown fixture did not start")
            resume = threading.Timer(0.05, release_clip.set)
            resume.start()
            try:
                unmount()
            finally:
                resume.join()
    finally:
        if window is not None:
            unmount()
        app.removeTranslator(translator)
        QResource.unregisterResource(archive)
        qInstallMessageHandler(old_handler)
        for message in qml_messages:
            if ".qml:" in message:
                print(message, file=sys.stderr)
    unexpected = [message for message in qml_messages if ".qml:" in message]
    assert not unexpected, unexpected
    print("library smoke passed")


if __name__ == "__main__":
    _exercise(*sys.argv[1:])
