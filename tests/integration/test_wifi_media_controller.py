import sys
from pathlib import Path
from threading import Event, Thread, get_ident
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QCoreApplication, QElapsedTimer, QEvent, QObject, Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QWidget

from solin.controllers import wifi_receive_session
from solin.controllers.playlist_import_controller import (
    PlaylistImportContext,
    PlaylistImportController,
    PlaylistImportHandlers,
)
from solin.controllers.wifi_media_controller import (
    WifiMediaContext,
    WifiMediaController,
    WifiMediaHandlers,
)
from solin.controllers.wifi_receive_session import WifiReceiveSession
from solin.core.media import temporary_sources
from solin.core.media.destination_flow import DestinationOperations, MediaDestinationFlow
from solin.core.media.destinations import (
    MediaDestinationOutcome,
    MediaDestinationSelection,
    MediaRouteAction,
    PlaylistDestinationTarget,
    PlaylistInsertResult,
)
from solin.core.media.profile_store import ProfileMediaStore
from solin.core.playlists.jwl_files import JwlPlaylistDocument, write_jwlplaylist_document
from solin.ui.qml.wifi_receive import WifiReceiveBridge
from tests._qt import wait_until


class _MediaProjectionStub:
    def __init__(self):
        self.cache_calls = []
        self.video_calls = []

    def on_cache_play(self, path, media_type, original_url="", display_title=""):
        self.cache_calls.append((path, media_type, original_url, display_title))

    def project_video(
        self,
        path,
        title,
        playlist,
        playback_order,
        from_saved_playlist=False,
        *,
        announce_song=False,
        source_lease=None,
    ):
        self.video_calls.append(
            (path, title, playlist, playback_order, from_saved_playlist, announce_song)
        )


class _DestinationStub:
    def __init__(self):
        self.routes = []

    def route(self, request, **callbacks):
        self.routes.append((request, callbacks))


class _WifiReceiveSessionStub:
    def __init__(self):
        self._wifi_tmp_files = set()
        self.removed = []

    def remove_received_entry(self, media_id):
        self.removed.append(media_id)

    def hold_temp_files(self, paths):
        held = self._wifi_tmp_files.intersection(paths)
        return lambda retained: self._wifi_tmp_files.difference_update(held.intersection(retained))


class _WindowStub:
    def __init__(self):
        self._media_projection = _MediaProjectionStub()
        self.destination_controller = _DestinationStub()
        self.wifi_receive_session = _WifiReceiveSessionStub()


def _controller(window):
    return WifiMediaController(
        WifiMediaContext(
            route_destination=window.destination_controller.route,
            receive_session=lambda: window.wifi_receive_session,
        ),
        WifiMediaHandlers(
            play_cached_media=window._media_projection.on_cache_play,
            project_video=window._media_projection.project_video,
        ),
    )


def test_on_wifi_request_play_routes_images_audio_and_video():
    window = _WindowStub()
    controller = _controller(window)

    controller.on_wifi_request_play({"path": "slide.png", "title": "Slide", "type": "image"})
    controller.on_wifi_request_play({"path": "song.mp3", "title": "Song", "type": "audio"})
    controller.on_wifi_request_play({"path": "clip.mp4", "title": "Clip", "type": "video"})

    assert window._media_projection.cache_calls == [("slide.png", "image", "", "Slide")]
    calls = window._media_projection.video_calls
    assert [
        (path, title, playlist[0]["type"], order, saved, announce)
        for path, title, playlist, order, saved, announce in calls
    ] == [
        ("song.mp3", "Song", "audio", None, False, False),
        ("clip.mp4", "Clip", "video", None, False, False),
    ]


def test_item_from_wifi_entry_preserves_jw_metadata_and_original_filename():
    controller = _controller(_WindowStub())

    item = controller.item_from_wifi_entry(
        {
            "path": "song.mp3",
            "title": "Song",
            "type": "audio",
            "key_symbol": "sjjm",
            "track": 12,
            "issue_tag": None,
            "doc_id": "abc",
            "meps_language": 3,
            "orig_name": "original.mp3",
        }
    )

    assert item["title"] == "Song"
    assert item["url"] == "song.mp3"
    assert item["type"] == "audio"
    assert item["key_symbol"] == "sjjm"
    assert item["track"] == 12
    assert item["doc_id"] == "abc"
    assert item["meps_language"] == 3
    assert item["original_filename"] == "original.mp3"
    assert "issue_tag" not in item or item["issue_tag"] is None


@pytest.mark.parametrize("stop_before_completion", [False, True])
def test_wifi_jwpub_import_preserves_current_session_metadata(stop_before_completion):
    class Worker(QObject):
        items_ready = Signal(list, str)
        failed = Signal(str)
        finished = Signal()

        def start(self):
            self.items_ready.emit(raw, "Publication")

        def isRunning(self):
            return False

    raw = [
        {"url": "https://example.invalid/resource", "title": "Audio", "type": "audio",
         "key_symbol": "sound", "track": 2, "meps_language": 5},
        {"url": "slide.png", "title": "Slide", "type": "image"},
    ]
    worker = Worker()
    server = Mock()
    session = WifiReceiveSession(
        Mock(),
        notifications=Mock(),
        document_conversion_service=Mock(),
        profile_media_store=Mock(),
        jwpub_import_thread_factory=Mock(create=Mock(return_value=worker)),
        wifi_receive_server_factory=lambda _parent: server,
    )
    try:
        session._on_server_started("127.0.0.1", 8000, "http://127.0.0.1:8000/example")
        session._on_file_received("publication.jwpub", "publication.jwpub")
        if stop_before_completion:
            session._on_server_stopped()
            session._on_server_started("127.0.0.1", 8000, "http://127.0.0.1:8000/new")
        QCoreApplication.processEvents()
        if stop_before_completion:
            assert session.received_entries() == []
            return
        assert len(session.received_entries()) == len(raw)

        window = _WindowStub()
        controller = _controller(window)
        controller.on_wifi_add_all(session.received_entries())
    finally:
        session.cleanup()
    request, _callbacks = window.destination_controller.routes[0]
    audio = request.assets[0].item
    assert audio["type"] == "audio"
    assert audio["key_symbol"] == "sound" and audio["track"] == 2
    assert audio["meps_language"] == 5


def test_single_destination_completion_transfers_only_referenced_file():
    window = _WindowStub()
    entry = {"path": "clip.mp4", "title": "Clip", "type": "video", "media_id": "1",
             "orig_name": "original.mp4"}
    window.wifi_receive_session._wifi_tmp_files = {"clip.mp4"}
    controller = _controller(window)

    controller.on_wifi_request_add_single(entry)

    request, callbacks = window.destination_controller.routes[0]
    assert request.assets[0].item["original_filename"] == "original.mp4"
    release = callbacks["hold_playlist_sources"]()
    release(("clip.mp4",))
    callbacks["completed"](MediaDestinationOutcome(1, ("clip.mp4",), ("1",)))
    assert window.wifi_receive_session._wifi_tmp_files == set()
    assert window.wifi_receive_session.removed == ["1"]


def test_partial_batch_result_preserves_only_completed_items():
    window = _WindowStub()
    entries = [
        {"path": "a.mp4", "title": "A", "type": "video", "media_id": "1"},
        {"path": "b.mp4", "title": "B", "type": "video", "media_id": "2"},
    ]
    window.wifi_receive_session._wifi_tmp_files = {"a.mp4", "b.mp4"}
    controller = _controller(window)

    controller.on_wifi_add_all(entries)

    assert window.wifi_receive_session.removed == []
    _request, callbacks = window.destination_controller.routes[0]
    release = callbacks["hold_playlist_sources"]()
    release(("a.mp4",))
    callbacks["completed"](MediaDestinationOutcome(1, ("a.mp4",), ("1",)))
    assert window.wifi_receive_session._wifi_tmp_files == {"b.mp4"}
    assert window.wifi_receive_session.removed == ["1"]


def test_failed_destination_keeps_wifi_card_and_temporary_file():
    window = _WindowStub()
    entry = {"path": "document.pdf", "title": "Document", "type": "document",
             "media_id": "1", "orig_name": "document.pdf"}
    window.wifi_receive_session._wifi_tmp_files = {"document.pdf"}
    controller = _controller(window)

    controller.on_wifi_request_add_single(entry)
    request, callbacks = window.destination_controller.routes[0]
    assert request.assets[0].import_kind == "pdf"
    assert request.assets[0].import_path == "document.pdf"

    callbacks["completed"](MediaDestinationOutcome(0))

    assert window.wifi_receive_session._wifi_tmp_files == {"document.pdf"}
    assert window.wifi_receive_session.removed == []


def test_wifi_media_controller_uses_explicit_dependencies():
    controller = _controller(_WindowStub())

    assert not hasattr(controller, "_window")


def test_wifi_receive_session_snapshots_metadata_without_consuming_sources(wifi_playlist_route):
    _controller, session, clip, _conversion, _destination, _feedback = wifi_playlist_route
    entries = session.received_entries()
    media_id = entries[0]["media_id"]
    entry = session.received_entry(media_id)

    assert entries == [entry]
    entries[0]["title"] = "Changed"
    entry["title"] = "Also changed"
    assert session.received_entry(media_id)["title"] == "Clip"
    assert clip.is_file()


@pytest.fixture
def wifi_playlist_route(tmp_path):
    store = ProfileMediaStore(tmp_path / "media", tmp_path / "images")
    conversion = Mock()
    conversion.cached_pdf_pages.return_value = []
    notifications = Mock()
    widget = WifiReceiveSession(
        Mock(),
        notifications=notifications,
        document_conversion_service=conversion,
        profile_media_store=store,
        jwpub_import_thread_factory=Mock(),
        wifi_receive_server_factory=Mock(),
    )
    clip = store.save_embedded(b"media", "clip.mp4")
    widget._temporary_sources.track((clip,))  # An embedded file produced by Wi-Fi JWL expansion.
    widget._append_received({"path": clip, "title": "Clip", "type": "video", "orig_name": "clip.mp4"})
    window = _WindowStub()
    window.wifi_receive_session = widget
    dialog_parent = QWidget()
    assets = PlaylistImportController(
        PlaylistImportContext(
            dialog_parent=dialog_parent,
            document_conversion_service=conversion,
            profile_media_store=store,
            jwpub_import_thread_factory=Mock(),
            language_manager=Mock(),
            notifications=notifications,
            thread_registry=Mock(),
        ),
        PlaylistImportHandlers(switch_to_playlist=Mock(), open_temp_playlist=Mock()),
    )
    operations = DestinationOperations(playlists=Mock(), meetings=Mock(), assets=assets)
    feedback = Mock()
    target = PlaylistDestinationTarget("saved", "Saved")
    selection = MediaDestinationSelection(MediaRouteAction.ADD, target)

    def route(request, **callbacks):
        flow = MediaDestinationFlow(
            request,
            operations,
            publish=Mock(),
            dispatch=lambda callback: callback(),
            feedback=feedback,
            translate_placement=str,
            play=None,
            prepare=None,
            **callbacks,
        )
        flow.start(lambda callback: callback())
        flow.finish(selection)

    window.destination_controller.route = route
    controller = _controller(window)
    session = operations.playlists.open_playlist_destination.return_value
    try:
        yield controller, widget, Path(clip), conversion, session, feedback
    finally:
        widget.cleanup()
        dialog_parent.deleteLater()


def test_wifi_stop_during_mixed_batch_preparation_keeps_sources_until_write(
    wifi_playlist_route, tmp_path,
):
    controller, widget, clip, conversion, session, _feedback = wifi_playlist_route
    pdf = tmp_path / "document.pdf"
    pdf.write_bytes(b"PDF")
    widget._append_received({"path": str(pdf), "title": "Document", "type": "document"})
    controller.on_wifi_add_all(widget.received_entries())
    thread = conversion.create_pdf_thread.return_value
    thread.start.assert_called_once()
    session.add_items.assert_not_called()

    widget._on_server_stopped()
    assert clip.is_file()
    page = tmp_path / "page.png"
    page.write_bytes(b"page")
    pages_ready, = thread.pages_ready.connect.call_args.args
    pages_ready([str(page)], "Document")

    items, commit = session.add_items.call_args.args
    assert [item["url"] for item in items] == [str(clip), str(page)]
    assert clip.is_file()
    commit(PlaylistInsertResult(added_items=tuple(items), confirmed_item_indices=(0, 1)))
    assert clip.is_file()


def test_wifi_confirmed_write_keeps_file_when_feedback_interrupts_completion(wifi_playlist_route):
    controller, widget, clip, _conversion, session, feedback = wifi_playlist_route
    controller.on_wifi_request_add_single(widget.received_entries()[0])
    items, commit = session.add_items.call_args.args
    widget._on_server_stopped()
    assert clip.is_file()

    feedback.playlist_insertion.side_effect = RuntimeError("feedback unavailable")
    with pytest.raises(RuntimeError, match="feedback unavailable"):
        commit(PlaylistInsertResult(added_items=tuple(items), confirmed_item_indices=(0,)))
    assert clip.is_file()


@pytest.mark.parametrize("retained", [False, True])
def test_wifi_rejected_write_protects_only_uncertain_references(wifi_playlist_route, retained):
    controller, widget, clip, _conversion, session, _feedback = wifi_playlist_route
    controller.on_wifi_request_add_single(widget.received_entries()[0])
    items, commit = session.add_items.call_args.args
    widget._on_server_stopped()
    assert clip.is_file()

    commit(PlaylistInsertResult(target_valid=False, retained_items=tuple(items) if retained else ()))

    assert clip.is_file() is retained


def test_wifi_session_stop_waits_for_overlapping_holds(wifi_playlist_route):
    _controller, widget, clip, _conversion, _session, _feedback = wifi_playlist_route
    release_first = widget.hold_temp_files((str(clip),))
    release_last = widget.hold_temp_files((str(clip),))
    widget._on_server_stopped()

    release_first(())
    release_first(())
    assert clip.is_file()

    release_last(())
    assert not clip.exists()


def test_adding_one_of_two_entries_for_the_same_file_uses_its_latest_title(wifi_playlist_route, wifi_gallery):
    controller, _session, clip, _conversion, destination, _feedback = wifi_playlist_route
    receive, path, bridge, metadata = wifi_gallery
    bridge.add_requested.connect(controller.on_wifi_request_add_single)
    receive._on_server_started("127.0.0.1", 8000, "http://127.0.0.1:8000/clips")
    receive._append_received(
        {"path": path, "title": "Second title", "type": "video"},
        resolve_title=True,
    )
    first, second = receive.received_entries()

    metadata.info_ready.emit(path, QPixmap(), "Metadata title")
    assert receive.received_entry(second["media_id"])["title"] == "Metadata title"
    bridge.addMedia(second["media_id"])
    items, commit = destination.add_items.call_args.args
    assert [item["title"] for item in items] == ["Metadata title"]

    commit(PlaylistInsertResult(added_items=tuple(items), confirmed_item_indices=(0,)))
    assert receive.received_entries() == [first]
    assert clip.is_file()


def test_wifi_jwl_import_runs_off_qt_thread_and_preserves_trims(
    wifi_playlist_route,
    tmp_path,
    monkeypatch,
):
    controller, session, _clip, _conversion, destination, _feedback = wifi_playlist_route
    original = tmp_path / "original.mp4"
    original.write_bytes(b"video")
    archive = tmp_path / "clips.jwlplaylist"
    trims = [
        {"start_trim_ticks": 10_000_000, "end_trim_ticks": 20_000_000,
         "base_duration_ticks": 90_000_000},
        {"start_trim_ticks": 30_000_000, "end_trim_ticks": 5_000_000,
         "base_duration_ticks": 90_000_000},
    ]
    write_jwlplaylist_document(
        "Clips",
        [{"url": str(original), "title": f"Clip {i}", "type": "video", **trim}
         for i, trim in enumerate(trims)],
        archive,
        tmp_path / "cache",
    )
    reads = []
    read = wifi_receive_session.read_jwlplaylist_document

    def record_archive_reader(*args, **kwargs):
        reads.append(get_ident())
        return read(*args, **kwargs)

    monkeypatch.setattr(wifi_receive_session, "read_jwlplaylist_document", record_archive_reader)
    session._on_server_started("127.0.0.1", 8000, "http://127.0.0.1:8000/clips")
    session._on_file_received(str(archive), archive.name)
    wait_until(lambda: len(session.received_entries()) == 3, description="JWL cards added")
    [reader_thread] = reads
    assert reader_thread != get_ident()
    first, second = session.received_entries()[-2:]
    assert first["path"] == second["path"]
    assert first["path"] != str(original)

    for entry, trim in zip((first, second), trims, strict=True):
        controller.on_wifi_request_play(entry)
        projected, = controller._handlers.project_video.__self__.video_calls[-1][2]
        assert {key: projected.get(key) for key in trim} == trim

    controller.on_wifi_add_all([first, second])
    items, _commit = destination.add_items.call_args.args
    assert [
        {key: item.get(key) for key in trim}
        for item, trim in zip(items, trims, strict=True)
    ] == trims
    assert original.read_bytes() == b"video"


@pytest.mark.parametrize("shutdown", [False, True])
def test_wifi_jwl_discards_a_late_write_and_cancels_queued_archives(
    wifi_playlist_route,
    monkeypatch,
    shutdown,
):
    _controller, session, _clip, _conversion, _destination, _feedback = wifi_playlist_route
    store = session._profile_media_store
    saved_first = Event()
    release_write = Event()
    old_path: list[Path] = []
    reads = []
    save = store.save_embedded

    def read(path, *, should_cancel, **_kwargs):
        name = Path(path).stem
        reads.append((name, should_cancel))
        return JwlPlaylistDocument(
            name,
            [{"title": name, "type": "video", "filename": "clip.mp4", "data": b"video"}],
        )

    def save_with_delayed_return(*args, **kwargs):
        path = save(*args, **kwargs)
        if not saved_first.is_set():
            old_path.append(Path(path))
            saved_first.set()
            assert release_write.wait(5)
        return path

    monkeypatch.setattr(wifi_receive_session, "read_jwlplaylist_document", read)
    monkeypatch.setattr(store, "save_embedded", save_with_delayed_return)
    session._on_server_started("127.0.0.1", 8000, "http://127.0.0.1:8000/old")
    try:
        session._on_file_received("old.jwlplaylist", "old.jwlplaylist")
        assert saved_first.wait(3)
        assert old_path[0].is_file()
        session._on_file_received("queued.jwlplaylist", "queued.jwlplaylist")
        assert len(reads) == 1
        if shutdown:
            workers = session._jwl_workers
            drain = workers.shutdown
            monkeypatch.setattr(workers, "shutdown", lambda **_kw: drain(timeout=0))
            session.cleanup()
            session.deleteLater()
            QCoreApplication.sendPostedEvents(session, QEvent.Type.DeferredDelete)
        else:
            session.stop()
            session._on_server_stopped()
            session._on_server_started("127.0.0.1", 8000, "http://127.0.0.1:8000/new")
            session._on_file_received("new.jwlplaylist", "new.jwlplaylist")
        assert reads[0][1]()
    finally:
        release_write.set()

    wait_until(lambda: not old_path[0].exists(), description="stale JWL media removed")
    if shutdown:
        assert [name for name, _probe in reads] == ["old"]
        return
    wait_until(lambda: bool(session.received_entries()), description="new Wi-Fi import applied")
    [entry] = session.received_entries()
    assert entry["title"] == "new"
    assert Path(entry["path"]).is_file()
    assert [name for name, _probe in reads] == ["old", "new"]


def test_wifi_stop_cleans_prepared_jwl_media_before_queued_delivery(wifi_playlist_route, monkeypatch):
    _controller, session, clip, _conversion, _destination, _feedback = wifi_playlist_route
    prepared = Event()
    monkeypatch.setattr(
        wifi_receive_session,
        "read_jwlplaylist_document",
        lambda *_args, **_kwargs: JwlPlaylistDocument(
            "Old",
            [{"title": "Old", "type": "video", "filename": "clip.mp4", "data": b"video"}],
        ),
    )
    session._jwl_import_finished.connect(lambda *_: prepared.set(), Qt.ConnectionType.DirectConnection)
    session._on_server_started("127.0.0.1", 8000, "http://127.0.0.1:8000/old")
    session._on_file_received("old.jwlplaylist", "old.jwlplaylist")
    # A threading event leaves the already prepared result pending in the Qt queue.
    assert prepared.wait(3)
    [embedded] = set(clip.parent.iterdir()) - {clip}
    session._on_server_stopped()
    assert not embedded.exists()
    session._on_server_started("127.0.0.1", 8000, "http://127.0.0.1:8000/new")
    QCoreApplication.processEvents()
    assert not session.received_entries()


def test_wifi_removal_does_not_delete_file_before_dispatched_preview_opens(wifi_playlist_route):
    _controller, session, clip, _conversion, _destination, _feedback = wifi_playlist_route
    entry, = session.received_entries()
    released = []

    def project(*args, **kwargs):
        acquire = kwargs.get("source_lease")
        if acquire is not None:
            released.append(acquire())
        return True

    controller = WifiMediaController(
        WifiMediaContext(route_destination=Mock(), receive_session=lambda: session),
        WifiMediaHandlers(play_cached_media=Mock(), project_video=project),
    )
    controller.on_wifi_request_play(entry)
    session.remove_received_entry(entry["media_id"])

    assert clip.is_file()
    assert len(released) == 1
    released[0]()
    assert not clip.exists()


def test_wifi_retries_file_removal_on_stop_after_a_reader_releases_it(
    wifi_playlist_route,
    monkeypatch,
):
    _controller, session, clip, _conversion, _destination, _feedback = wifi_playlist_route
    store = session._profile_media_store
    remove = store.remove_file
    entry, = session.received_entries()
    monkeypatch.setattr(store, "remove_file", lambda _path: False)
    session.remove_received_entry(entry["media_id"])
    assert not session.received_entries()
    assert clip.is_file()

    monkeypatch.setattr(store, "remove_file", remove)
    session._on_server_stopped()

    assert not clip.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows file sharing blocks unlink")
def test_wifi_retries_locked_file_after_preview_releases_it_while_idle(
    wifi_playlist_route, monkeypatch
):
    _controller, session, clip, _conversion, _destination, _feedback = wifi_playlist_route
    session._on_server_started("127.0.0.1", 8000, "http://127.0.0.1:8000/clips")
    release = session.acquire_preview_source(str(clip))
    assert release is not None
    session._on_server_stopped()
    store = session._profile_media_store
    remove = Mock(wraps=store.remove_file)
    monkeypatch.setattr(store, "remove_file", remove)
    with clip.open("rb"):
        lock_duration = QElapsedTimer()
        lock_duration.start()
        reader = Thread(target=release)
        reader.start()
        reader.join(timeout=2)
        assert not reader.is_alive()
        wait_until(
            lambda: remove.call_count >= 2 and lock_duration.hasExpired(550),
            description="a retry under the Windows lock held past 500 ms",
        )
        assert clip.is_file()

    wait_until(lambda: not clip.exists(), description="locked Wi-Fi file removed while idle")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows file sharing blocks unlink")
@pytest.mark.parametrize("release_after_cleanup", [False, True], ids=["pending", "late-release"])
def test_wifi_retries_locked_file_after_session_destruction(
    wifi_playlist_route, monkeypatch, release_after_cleanup,
):
    _controller, session, clip, _conversion, _destination, _feedback = wifi_playlist_route
    store = session._profile_media_store
    remove = store.remove_file
    deletion_blocked = Event()
    deleted = Event()
    destroyed = Event()
    session.destroyed.connect(lambda *_: destroyed.set())

    def observe_removal(path):
        removed = remove(path)
        (deleted if removed else deletion_blocked).set()
        return removed

    monkeypatch.setattr(store, "remove_file", observe_removal)
    release = session.acquire_preview_source(str(clip)) if release_after_cleanup else None
    assert (release is not None) == release_after_cleanup
    with clip.open("rb"):
        if release is None:
            entry, = session.received_entries()
            session.remove_received_entry(entry["media_id"])
            assert deletion_blocked.is_set()

        session.cleanup()
        session.deleteLater()
        QCoreApplication.sendPostedEvents(session, QEvent.Type.DeferredDelete)
        assert destroyed.is_set()

        if release is not None:
            assert not deletion_blocked.is_set()
            reader = Thread(target=release)
            reader.start()
            reader.join(timeout=2)
            assert not reader.is_alive()
            assert deletion_blocked.is_set()
        assert clip.is_file()

    # Native retirement and retry must work with no subsequent Qt event delivery.
    assert deleted.wait(3), "expected the orphaned file to be retried after session teardown"
    assert not clip.exists()


def test_wifi_failed_deletion_exhausts_its_retry_budget(wifi_playlist_route, monkeypatch, caplog):
    _controller, session, clip, _conversion, _destination, _feedback = wifi_playlist_route
    store = session._profile_media_store
    release = session.acquire_preview_source(str(clip))
    assert release is not None
    session.cleanup()
    with monkeypatch.context() as patch:
        remove = Mock(return_value=False)
        retry_delays = (0.01, 0.02)
        patch.setattr(store, "remove_file", remove)
        patch.setattr(temporary_sources, "_RETRY_DELAYS_SECONDS", retry_delays)
        release()
        wait_until(
            lambda: any(record.name == temporary_sources.__name__ for record in caplog.records),
            description="a warning after the failed deletion has exhausted its retries",
        )
        assert remove.call_count == 1 + len(retry_delays)
        assert clip.is_file()


def test_wifi_retry_batch_keeps_sources_returned_to_the_gallery_or_transferred(
    wifi_playlist_route, monkeypatch
):
    _controller, session, returned, _conversion, _destination, _feedback = wifi_playlist_route
    store = session._profile_media_store
    transferred, discarded = (store.save_embedded(b"media", "clip.mp4") for _ in range(2))
    session._temporary_sources.track((transferred, discarded))
    for path in (transferred, discarded):
        session._append_received({"path": path, "title": "Clip"})

    remove = store.remove_file
    blocked = Mock(return_value=False)
    monkeypatch.setattr(store, "remove_file", blocked)
    for entry in session.received_entries():
        session.remove_received_entry(entry["media_id"])
    wait_until(lambda: blocked.call_count >= 6, description="one retry for each orphaned source")

    session.hold_temp_files((transferred,))((transferred,))
    session._append_received({"path": str(returned), "title": "Returned"})
    monkeypatch.setattr(store, "remove_file", remove)
    wait_until(lambda: not Path(discarded).exists(), description="unblocked orphan removed")

    assert returned.is_file()
    session.cleanup()
    assert not returned.exists()
    assert Path(transferred).is_file()


class _GalleryMediaInfo(QObject):
    info_ready = Signal(str, QPixmap, str)

    def __init__(self, parent):
        super().__init__(parent)
        self.request = Mock()
        self.clear = Mock()


@pytest.fixture
def wifi_gallery(wifi_playlist_route):
    _controller, session, clip, _conversion, _destination, _feedback = wifi_playlist_route
    owner = QObject()
    bridge = WifiReceiveBridge(
        session,
        locale=lambda: "en",
        qr_generation_session_factory=Mock(),
        media_info_service_factory=_GalleryMediaInfo,
        parent=owner,
    )
    try:
        yield session, str(clip), bridge, bridge.findChild(_GalleryMediaInfo)
    finally:
        bridge.cleanup()


def test_wifi_gallery_updates_duplicate_paths_after_row_removal(wifi_gallery):
    session, shared, bridge, metadata = wifi_gallery
    model = bridge.media
    for path in (shared, "other.mp4", shared):
        session._append_received(
            {"path": path, "title": "Original", "orig_name": "upload.mp4"}, resolve_title=True
        )
    fixed, removed, other, shifted = (entry["media_id"] for entry in session.received_entries())
    roles = {name: role for role, name in model.roleNames().items()}
    updated = []
    model.dataChanged.connect(
        lambda first, last, changed: updated.append((model.data(first, roles[b"mediaId"]), changed))
    )

    session.remove_received_entry(removed)
    pixmap = QPixmap(8, 8)
    pixmap.fill(Qt.GlobalColor.blue)
    metadata.info_ready.emit(shared, pixmap, "Resolved")

    rows = [model.index(i) for i in range(model.rowCount())]
    assert [model.data(row, roles[b"mediaId"]) for row in rows] == [fixed, other, shifted]
    assert [session.received_entry(media_id)["title"] for media_id in (fixed, other, shifted)] == [
        "Clip", "Original", "Resolved"
    ]
    assert model.data(rows[-1], roles[b"mediaTitle"]) == "Resolved"
    thumbnails = [model.data(row, roles[b"thumbnailSource"]) for row in rows]
    assert thumbnails[0] and not thumbnails[1] and thumbnails[2]
    assert thumbnails[0] != thumbnails[2]
    assert {media_id for media_id, _roles in updated} == {fixed, shifted}

    session.remove_received_entry(other)
    updated.clear()
    metadata.info_ready.emit("other.mp4", pixmap, "Late")
    assert not updated


@pytest.mark.parametrize("restart_session", [False, True])
def test_wifi_gallery_does_not_apply_a_result_to_a_row_added_during_delivery(
    wifi_gallery, restart_session
):
    session, _clip, bridge, metadata = wifi_gallery
    path = "reused.mp4"
    entry = {"path": path, "title": "Original", "orig_name": "upload.mp4"}
    session._append_received(dict(entry), resolve_title=True)
    old_id = session.received_entries()[-1]["media_id"]

    def replace_row(*_args):
        bridge.media.dataChanged.disconnect(replace_row)
        if restart_session:
            session._on_server_stopped()
            session._on_server_started("127.0.0.1", 8000, "http://127.0.0.1:8000/clips")
        else:
            session.remove_received_entry(old_id)
        session._append_received(dict(entry), resolve_title=True)

    bridge.media.dataChanged.connect(replace_row)
    pixmap = QPixmap(8, 8)
    pixmap.fill(Qt.GlobalColor.blue)
    metadata.info_ready.emit(path, pixmap, "Stale")

    new_entry, = (entry for entry in session.received_entries() if entry["path"] == path)
    assert new_entry["media_id"] != old_id
    assert new_entry["title"] == "Original"
    row = bridge.media.index(bridge.media.rowCount() - 1)
    assert bridge.media.data(row) == "Original"

    metadata.info_ready.emit(path, QPixmap(), "Fresh title only")
    assert session.received_entry(new_entry["media_id"])["title"] == "Fresh title only"
    assert bridge.media.data(row) == "Fresh title only"


def test_wifi_gallery_cached_metadata_populates_only_the_new_duplicate_row(wifi_gallery):
    session, path, bridge, metadata = wifi_gallery
    model = bridge.media
    pixmap = QPixmap(8, 8)
    pixmap.fill(Qt.GlobalColor.blue)
    metadata.info_ready.emit(path, pixmap, "Resolved")
    thumbnail_role = next(role for role, name in model.roleNames().items() if name == b"thumbnailSource")
    original_thumbnail = model.data(model.index(0), thumbnail_role)

    def replay_cached(source, _kind, **_options):
        metadata.info_ready.emit(source, pixmap, "Resolved")

    metadata.request.side_effect = replay_cached
    session._append_received(
        {"path": path, "title": "Original", "orig_name": "upload.mp4"}, resolve_title=True
    )

    assert model.data(model.index(0), thumbnail_role) == original_thumbnail
    assert model.data(model.index(1), thumbnail_role)
    assert model.data(model.index(1)) == "Resolved"


@pytest.mark.parametrize("transferred", [False, True], ids=["discarded", "transferred"])
def test_wifi_releases_only_its_owned_temporary_copy_after_session_shutdown(
    wifi_playlist_route, tmp_path, transferred,
):
    _controller, session, temporary, _conversion, _destination, _feedback = wifi_playlist_route
    original = tmp_path / "original.mp4"
    original.write_bytes(b"video")
    session._append_received({"path": str(original), "title": "Original", "type": "video"})
    assert session.acquire_preview_source(str(original)) is None
    release_destination = session.hold_temp_files((str(temporary),))
    release_playback = session.acquire_preview_source(str(temporary))
    assert release_playback is not None

    session.cleanup()
    assert temporary.is_file()
    release_destination((str(temporary),) if transferred else ())
    assert temporary.is_file()
    reader = Thread(target=release_playback)
    reader.start()
    reader.join(timeout=2)

    assert not reader.is_alive()
    assert temporary.exists() == transferred
    assert original.read_bytes() == b"video"
