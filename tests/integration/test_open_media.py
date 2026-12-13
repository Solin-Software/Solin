from __future__ import annotations

import tempfile
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest
from PySide6.QtCore import QByteArray, QCoreApplication, QEvent, QThread, QTimer, Signal
from PySide6.QtGui import QFileOpenEvent, QPainter, QPdfWriter
from PySide6.QtNetwork import QLocalSocket
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox, QWidget
from shiboken6 import isValid

from solin.bootstrap.application_window import ApplicationWindow
from solin.bootstrap.file_open import ApplicationFileOpenRouter
from solin.bootstrap.runtime_args import parse_runtime_args
from solin.bootstrap.single_instance import SingleInstanceServer
from solin.controllers.ipc_controller import encode_open_request
from solin.controllers.media_operation_coordinator import MediaOperationCoordinator
from solin.core.foundation.qt_threads import OwnedQThreadRegistry
from solin.core.i18n.strings import tr_document_page_title
from solin.core.jw.language_context import JWMediaLanguageContext
from solin.core.media.open_files import OpenMediaWorkflow
from solin.core.projection.result import ProjectionResult, ProjectionResultStatus
from solin.core.rendering.document_conversion import DocumentConversionService
from solin.main_window import MainWindow
from solin.ui.open_media import OpenDocumentConversions, OpenMediaPresenter
from solin.ui.qml.jwpub_selection import JwpubSelectionFactory
from tests._jwpub_catalog_fixture import build_catalog_jwpub
from tests._qt import dispose_widget, wait_until


class _ConversionWorker(QThread):
    pages_ready = Signal(list, str)
    conversion_failed = Signal(str)

    def __init__(self, path, parent):
        super().__init__(parent)
        self.path = path
        self.release = Event()
        self.result: list[str] | str | None = None

    def respond(self, result):
        self.result = result
        self.release.set()

    def run(self):
        if self.release.wait(5):
            if isinstance(self.result, str):
                self.conversion_failed.emit(self.result)
            elif self.result is not None:
                self.pages_ready.emit(self.result, Path(self.path).stem)


class _DocumentService:
    def __init__(self, events):
        self.events = events
        self.available = True
        self.workers = []

    def office_conversion_available(self):
        return self.available

    def cached_pdf_pages(self, _path):
        return None

    def cached_office_pages(self, _path):
        return None

    def create_pdf_thread(self, path, *, parent):
        return self._create_worker("pdf", path, parent)

    def create_office_thread(self, path, *, parent):
        return self._create_worker("office", path, parent)

    def _create_worker(self, kind, path, parent):
        self.events.append((kind, path))
        worker = _ConversionWorker(path, parent)
        self.workers.append(worker)
        return worker


class _Runtime(QWidget):
    first_frame_presented = Signal()
    switch_profile_requested = Signal()
    open_media_files = MainWindow.open_media_files

    def __init__(self, parent, tmp_path, *, service, selector_factory):
        super().__init__(parent)
        self.events = []
        self.projected = []
        self.playlists = []
        self.pending_deletions = []
        self._closing = False
        self.documents = service if service is not None else _DocumentService(self.events)
        self.operations = MediaOperationCoordinator(parent=self)
        self.threads = OwnedQThreadRegistry()
        self.settings = SimpleNamespace(source_path=lambda: str(tmp_path / "existing.jwpub"))
        self.language = JWMediaLanguageContext("T", "E", False)
        self.images_dir = tmp_path / "images"
        self._open_media = OpenMediaWorkflow(
            OpenDocumentConversions(self.documents, self.threads, self),
            OpenMediaPresenter(
                self,
                selector=selector_factory(self)
                if selector_factory
                else JwpubSelectionFactory(self.settings),
                operations=self.operations,
                dest_images_dir=str(self.images_dir),
                switch_to_playlist=lambda: self.events.append(("navigate",)),
                project=self._project,
                expand_projection_overlay=lambda: self.events.append(("expand",)),
                open_temp_playlist=self._open_playlist,
                import_native_playlists=lambda paths: self.events.append(("native", paths)),
            ),
            language=lambda: self.language,
            page_title=tr_document_page_title,
            is_current=self.is_current,
            queue_pending_deletion=self.pending_deletions.append,
        )

    def is_current(self):
        return not self._closing

    def _project(self, item):
        self.projected.append([item])
        return ProjectionResult(ProjectionResultStatus.ACCEPTED)

    def _open_playlist(self, items, name):
        self.events.append(("playlist", name))
        self.playlists.append(items)
        return "temporary"

    def commit_construction(self):
        pass

    def complete_startup_handoff(self):
        pass

    def shutdown(self):
        if self._closing:
            return
        self._closing = True
        for worker in getattr(self.documents, "workers", ()):
            worker.release.set()
        try:
            self.threads.stop_all()
        finally:
            try:
                self.operations.shutdown()
            finally:
                self._open_media.close()


@pytest.fixture
def make_runtime(tmp_path, request, monkeypatch):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))

    def make(parent=None, *, service=None, selector_factory=None):
        runtime = _Runtime(parent, tmp_path, service=service, selector_factory=selector_factory)
        request.addfinalizer(lambda: dispose_widget(runtime))
        request.addfinalizer(runtime.shutdown)
        return runtime

    return make


@pytest.fixture
def warnings(monkeypatch):
    recorded = []
    monkeypatch.setattr(
        QMessageBox, "warning", lambda parent, title, text: recorded.append((title, text))
    )
    return recorded


@pytest.mark.parametrize(
    ("path", "title", "media_type"),
    [
        ("talk.mp3", "talk.mp3", "audio"),
        ("clip.mp4", "clip.mp4", "video"),
        ("slide.webp", "slide.webp", "image"),
        ("https://example.test/media/song.mp3?download=1", "song.mp3", "audio"),
    ],
)
def test_open_media_projects_one_item_and_expands(make_runtime, path, title, media_type):
    runtime = make_runtime()
    runtime.open_media_files([path])

    assert runtime.projected == [[{"url": path, "title": title, "type": media_type}]]
    assert runtime.playlists == []
    wait_until(lambda: ("expand",) in runtime.events, description="projection bar expansion")


@pytest.mark.parametrize("close_workflow_directly", [False, True])
def test_pending_projection_expansion_is_discarded_when_origin_closes(
    make_runtime, monkeypatch, close_workflow_directly
):
    runtime = make_runtime()
    scheduled = []
    monkeypatch.setattr(
        "solin.ui.open_media.QTimer",
        SimpleNamespace(singleShot=lambda _ms, _owner, callback: scheduled.append(callback)),
    )

    runtime.open_media_files(["clip.mp4"])
    assert runtime.projected
    assert len(scheduled) == 1
    if close_workflow_directly:
        runtime._open_media.close()
    else:
        runtime.shutdown()
    scheduled[0]()

    assert ("expand",) not in runtime.events


def test_mixed_batch_preserves_group_order_and_reports_failures(make_runtime, tmp_path, warnings):
    class Selector:
        def select(self, paths, **_options):
            runtime.events.append(("select", paths))

    runtime = make_runtime(selector_factory=lambda _runtime: Selector())
    bad_playlist = tmp_path / "corrupt.jwlplaylist"
    bad_playlist.write_bytes(b"not an archive")
    runtime.open_media_files(
        [
            "clip.mp4",
            "slides.pptx",
            "first.jwpub",
            str(bad_playlist),
            "bad.txt",
            "complete.solinplaylist",
            "document.pdf",
            "second.jwpub",
            "https://example.test/media/song.m4a?token=abc",
        ]
    )

    assert runtime.events == [
        ("select", ["first.jwpub", "second.jwpub"]),
        ("navigate",),
        ("pdf", "document.pdf"),
        ("navigate",),
        ("office", "slides.pptx"),
        ("navigate",),
        ("native", ["complete.solinplaylist"]),
        ("navigate",),
        ("playlist", None),
    ]
    assert runtime.projected == []
    assert runtime.playlists == [
        [
            {"url": "clip.mp4", "title": "clip.mp4", "type": "video"},
            {
                "url": "https://example.test/media/song.m4a?token=abc",
                "title": "song.m4a",
                "type": "audio",
            },
        ]
    ]
    assert len(warnings) == 2
    assert bad_playlist.name in warnings[0][1]
    assert "bad.txt" in warnings[1][1]

    pdf, office = runtime.documents.workers
    pdf.respond("synthetic conversion failure")
    office.respond(["slide-1.png", "slide-2.png"])
    wait_until(
        lambda: len(warnings) == 3 and len(runtime.playlists) == 2,
        description="both document outcomes",
    )
    assert warnings[-1][0] == QCoreApplication.translate(
        "OpenMediaNotifications", "Error opening PDF"
    )
    assert "synthetic conversion failure" in warnings[-1][1]
    assert runtime.events[-1] == ("playlist", "📄  slides")
    assert [(item["url"], item["type"]) for item in runtime.playlists[1]] == [
        ("slide-1.png", "image"),
        ("slide-2.png", "image"),
    ]


def test_office_without_converter_warns_and_opens_remaining_media(make_runtime, warnings):
    runtime = make_runtime()
    runtime.documents.available = False
    runtime.open_media_files(["slides.pptx", "clip.mp4"])

    assert len(warnings) == 1
    assert "slides.pptx" in warnings[0][1]
    assert runtime.documents.workers == []
    assert runtime.projected[0][0]["url"] == "clip.mp4"


def test_pdf_is_converted_and_reopened_from_profile_cache(make_runtime, tmp_path):
    pdf = tmp_path / "document.pdf"
    writer = QPdfWriter(str(pdf))
    painter = QPainter(writer)
    try:
        painter.drawText(300, 300, "Solin PDF fixture")
        assert writer.newPage()
        painter.drawText(300, 300, "Second page")
    finally:
        painter.end()
    del painter, writer
    cache = tmp_path / "pdf-pages"
    runtime = make_runtime(
        service=DocumentConversionService(cache, tmp_path / "pptx", tmp_path / "docx")
    )

    runtime.open_media_files([str(pdf)])
    wait_until(lambda: bool(runtime.playlists), description="rendered PDF playlist")
    assert runtime.events[-1] == ("playlist", "📄  document")
    items = runtime.playlists[0]
    assert [(item["type"], item["title"]) for item in items] == [
        ("image", tr_document_page_title("document", 1)),
        ("image", tr_document_page_title("document", 2)),
    ]
    assert all(
        Path(item["url"]).is_relative_to(cache) and Path(item["url"]).is_file() for item in items
    )

    runtime.open_media_files([str(pdf)])
    assert [item["url"] for item in runtime.playlists[1]] == [item["url"] for item in items]


@pytest.mark.parametrize("filename", ["document.pdf", "slides.pptx"])
@pytest.mark.parametrize("result", [["page.png"], "conversion failed"])
def test_late_conversion_does_not_touch_closed_origin(make_runtime, warnings, filename, result):
    origin = make_runtime()
    origin.open_media_files([filename])
    worker = origin.documents.workers[0]
    worker.respond(result)
    assert worker.wait(3000)
    # Delivery is queued to the Qt thread. Retire the origin before dispatching it.
    origin.shutdown()
    successor = make_runtime()
    successor.open_media_files(["successor.mp4"])
    QCoreApplication.sendPostedEvents(None, QEvent.Type.MetaCall)

    assert origin.events == [
        ("navigate",),
        ("pdf" if filename.endswith(".pdf") else "office", filename),
    ]
    assert origin.playlists == origin.projected == successor.playlists == []
    assert successor.projected[0][0]["url"] == "successor.mp4"
    assert warnings == []


def test_conversion_worker_lives_until_modal_failure_returns(make_runtime, monkeypatch):
    runtime = make_runtime()
    runtime.open_media_files(["broken.pdf"])
    worker = runtime.documents.workers[0]
    worker.respond("conversion failed")
    assert worker.wait(3000)
    alive_in_dialog = []

    def warn(parent, _title, _message):
        dialog = QDialog(parent)

        def inspect_during_warning():
            QCoreApplication.sendPostedEvents(None, QEvent.Type.MetaCall)
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            alive_in_dialog.append(isValid(worker))
            dialog.accept()

        QTimer.singleShot(0, dialog, inspect_during_warning)
        try:
            dialog.exec()
        finally:
            dispose_widget(dialog)

    monkeypatch.setattr(QMessageBox, "warning", warn)
    wait_until(lambda: bool(alive_in_dialog), description="modal conversion failure delivery")

    assert alive_in_dialog == [True]
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert not isValid(worker)


@pytest.mark.parametrize("confirm", [True, False])
def test_publication_selection_commits_or_cancels_and_releases_scratch(
    make_runtime, tmp_path, confirm
):
    paths = [str(build_catalog_jwpub(tmp_path / f"{name}.jwpub")) for name in ("first", "second")]
    opened = []

    class SelectionDialog(QDialog):
        def __init__(self, bridge, parent):
            super().__init__(parent)
            self.bridge = bridge
            self.setWindowTitle("Import publication media")
            bridge.finished.connect(
                lambda success: self.done(
                    QDialog.DialogCode.Accepted if success else QDialog.DialogCode.Rejected
                )
            )

        def exec(self):
            wait_until(lambda: self.bridge.hasPublication, description="publication catalog")
            opened.append(self.bridge.sourcePath)
            assert list((tmp_path / "scratch").glob("solin_jwpub_*"))
            if not confirm:
                self.reject()
                return self.result()
            self.bridge.toggleMedia("10", "1")
            self.bridge.importSelected()
            wait_until(
                lambda: self.result() == QDialog.DialogCode.Accepted,
                description="publication insertion",
            )
            return self.result()

        def dispose(self):
            self.bridge.dispose()
            self.deleteLater()

    runtime = make_runtime(
        selector_factory=lambda owner: JwpubSelectionFactory(
            owner.settings, dialog_factory=SelectionDialog
        )
    )
    runtime.images_dir.mkdir()
    existing = runtime.images_dir / "existing.png"
    existing.write_bytes(b"existing profile asset")
    archives = [Path(path).read_bytes() for path in paths]

    runtime.open_media_files([*paths, "clip.mp4"])

    assert opened == (paths if confirm else paths[:1])
    assert [Path(path).read_bytes() for path in paths] == archives
    assert existing.read_bytes() == b"existing profile asset"
    assert not list((tmp_path / "scratch").glob("solin_jwpub_*"))
    assert runtime.projected[0][0]["url"] == "clip.mp4"
    if confirm:
        assert [event for event in runtime.events if event[0] == "playlist"] == [
            ("playlist", "📖  first"),
            ("playlist", "📖  second"),
        ]
        assert all(Path(items[0]["url"]).is_file() for items in runtime.playlists)
    else:
        assert runtime.playlists == []
        assert list(runtime.images_dir.iterdir()) == [existing]


def _jwl_items(monkeypatch, items):
    def read(_path, fallback_lang_code):
        assert fallback_lang_code == "E"
        return {"items": items}

    monkeypatch.setattr("solin.core.playlists.jwl_files.read_jwlplaylist", read)


def test_jwl_playlist_preserves_order_and_owns_embedded_files(make_runtime, monkeypatch):
    runtime = make_runtime()
    _jwl_items(
        monkeypatch,
        [
            {
                "source": "jworg",
                "type": "video",
                "title": "JW Video",
                "jworg_url": "https://cdn.example/video.mp4",
            },
            {"source": "local", "type": "audio", "title": "Local Audio", "url": "song.mp3"},
            {
                "source": "embedded",
                "type": "image",
                "title": "Cover",
                "filename": "cover.webp",
                "data": b"image",
            },
            {
                "source": "embedded",
                "type": "audio",
                "title": "Audio",
                "mime_type": "audio/ogg",
                "data": b"audio",
            },
        ],
    )

    runtime.open_media_files(["playlist.jwlplaylist", "slide.png"])

    items = runtime.playlists[0]
    assert [(item["title"], item["url"]) for item in items[:2]] == [
        ("JW Video", "https://cdn.example/video.mp4"),
        ("Local Audio", "song.mp3"),
    ]
    assert items[-1]["url"] == "slide.png"
    paths = [Path(item["url"]) for item in items if item.get("_tmp")]
    assert [path.suffix for path in paths] == [".webp", ".ogg"]
    assert [path.read_bytes() for path in paths] == [b"image", b"audio"]

    runtime.shutdown()
    assert all(not path.exists() for path in paths)


def test_closing_during_jwl_warning_discards_uncommitted_batch(make_runtime, tmp_path, monkeypatch):
    runtime = make_runtime()
    _jwl_items(
        monkeypatch,
        [
            {"type": "image", "title": "Cover", "filename": "cover.webp", "data": b"image"},
            {"type": "video", "title": "Unresolved"},
        ],
    )
    abandoned = []

    def warn(*_args):
        abandoned.extend((tmp_path / "scratch").glob("solin_jwl_*"))
        runtime.shutdown()

    monkeypatch.setattr(QMessageBox, "warning", warn)
    runtime.open_media_files(["playlist.jwlplaylist", "document.pdf", "clip.mp4"])

    assert abandoned and all(not path.exists() for path in abandoned)
    assert runtime.events == runtime.playlists == runtime.projected == []


def test_locked_embedded_file_is_queued_for_deletion(make_runtime, monkeypatch):
    runtime = make_runtime()
    _jwl_items(monkeypatch, [{"type": "image", "title": "Cover", "data": b"image"}])
    runtime.open_media_files(["playlist.jwlplaylist"])
    embedded = Path(runtime.projected[0][0]["url"])
    unlink = Path.unlink

    def deny_removal(path, *args, **kwargs):
        if path == embedded:
            raise PermissionError("file in use")
        unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", deny_removal)
        runtime.shutdown()
    assert runtime.pending_deletions == [str(embedded)]
    embedded.unlink()


def test_cli_native_and_ipc_wait_for_selected_profile(make_runtime, tmp_path, request):
    app = QApplication.instance()
    cli_path, native_path = (tmp_path / name for name in ("from-cli.mp4", "from-os.png"))
    cli_path.touch()
    native_path.touch()
    pending = list(parse_runtime_args(["main.py", "--select-profile", str(cli_path)]).media_files)
    selector = QWidget()
    selector.accepts_external_activation = False
    request.addfinalizer(lambda: dispose_widget(selector))
    window_ref = [selector]
    router = ApplicationFileOpenRouter(app, window_ref, pending)
    request.addfinalizer(router.close)
    server_name = f"solin-test-open-{uuid4().hex}"
    ipc = SingleInstanceServer(app, window_ref, pending, server_name=server_name)
    request.addfinalizer(ipc.close)
    assert ipc.start()
    assert QCoreApplication.sendEvent(app, QFileOpenEvent(str(native_path)))

    socket = QLocalSocket()
    request.addfinalizer(socket.abort)
    socket.connectToServer(server_name)
    assert socket.waitForConnected(2000)
    url, request_id = "https://example.test/from-ipc.mp3", uuid4().hex
    socket.write(encode_open_request([url], request_id))
    socket.flush()
    wait_until(socket.canReadLine, description="file-open IPC acknowledgment")
    assert bytes(socket.readLine()) == request_id.encode("ascii") + b"\n"

    window = ApplicationWindow(
        width=900,
        height=700,
        geometry=QByteArray(),
        save_geometry=lambda _geometry: None,
        pending_files=pending,
    )
    request.addfinalizer(lambda: dispose_widget(window))
    window_ref[0] = window
    window.show()
    assert window.begin_hydration()
    runtime = make_runtime(window.content_parent())
    window.register_runtime_candidate(runtime)
    window.install_runtime(runtime)
    assert runtime.playlists == []

    runtime.first_frame_presented.emit()
    window.complete_startup_handoff()

    assert pending == []
    assert len(runtime.playlists) == 1
    assert [item["url"] for item in runtime.playlists[0]] == [str(cli_path), str(native_path), url]
