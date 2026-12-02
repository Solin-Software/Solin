from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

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
from solin.core.media.destination_flow import DestinationOperations, MediaDestinationFlow
from solin.core.media.destinations import (
    MediaDestinationOutcome,
    MediaDestinationSelection,
    MediaRouteAction,
    PlaylistDestinationTarget,
    PlaylistInsertResult,
)
from solin.core.media.profile_store import ProfileMediaStore
from solin.widgets.wifi_receive_widget import WifiReceiveWidget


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
    ):
        self.video_calls.append((path, title, playlist, playback_order, from_saved_playlist))


class _DestinationStub:
    def __init__(self):
        self.routes = []

    def route(self, request, **callbacks):
        self.routes.append((request, callbacks))


class _WifiReceiveWidgetStub:
    def __init__(self):
        self._received_files = []
        self._wifi_tmp_files = set()
        self.removed = []
        self.clear_all_count = 0

    def remove_received_file(self, path):
        self.removed.append(path)

    def clear_all_received(self):
        self.clear_all_count += 1

    def received_entry(self, path):
        return next(
            (dict(entry) for entry in self._received_files if entry.get("path") == path),
            {},
        )

    def preserve_temp_file(self, path):
        self._wifi_tmp_files.discard(path)


class _WindowStub:
    def __init__(self):
        self._media_projection = _MediaProjectionStub()
        self.destination_controller = _DestinationStub()
        self.wifi_receive_widget = _WifiReceiveWidgetStub()


def _controller(window):
    return WifiMediaController(
        WifiMediaContext(
            route_destination=window.destination_controller.route,
            wifi_receive_widget=lambda: window.wifi_receive_widget,
        ),
        WifiMediaHandlers(
            play_cached_media=window._media_projection.on_cache_play,
            project_video=window._media_projection.project_video,
        ),
    )


def test_on_wifi_request_play_routes_images_audio_and_video():
    window = _WindowStub()
    controller = _controller(window)

    controller.on_wifi_request_play("slide.png", "Slide")
    controller.on_wifi_request_play("song.mp3", "Song")
    controller.on_wifi_request_play("clip.mp4", "Clip")

    assert window._media_projection.cache_calls == [("slide.png", "image", "", "Slide")]
    assert window._media_projection.video_calls == [
        (
            "song.mp3",
            "Song",
            [{"url": "song.mp3", "title": "Song", "type": "audio"}],
            None,
            False,
        ),
        (
            "clip.mp4",
            "Clip",
            [{"url": "clip.mp4", "title": "Clip", "type": "video"}],
            None,
            False,
        ),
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


def test_wifi_jwpub_expands_all_media_without_selector_and_preserves_metadata():
    class Event:
        def __init__(self):
            self.handlers = []

        def connect(self, handler):
            self.handlers.append(handler)
            return handler

        def emit(self, *args):
            for handler in self.handlers:
                handler(*args)

    raw = [
        {"url": "https://example.invalid/resource", "title": "Audio", "type": "audio",
         "key_symbol": "sound", "track": 2, "meps_language": 5},
        {"url": "slide.png", "title": "Slide", "type": "image"},
    ]
    worker = SimpleNamespace(items_ready=Event(), failed=Event(), finished=Event())
    worker.start = lambda: worker.items_ready.emit(raw, "Publication")
    cards = []
    widget = SimpleNamespace(
        _lang=SimpleNamespace(media_api_code="T", jw_language="T"),
        _jwpub_import_thread_factory=SimpleNamespace(create=lambda *args, **kwargs: worker),
        _received_files=[], _jwpub_threads=[],
        _notifications=SimpleNamespace(information=lambda *args: None,
                                       success=lambda *args: None, warning=lambda *args: None),
        _add_card=lambda *args, **kwargs: cards.append(args),
        tr=lambda text, *args: text,
    )
    WifiReceiveWidget._expand_jwpub(widget, "publication.jwpub", "publication.jwpub")
    assert len(cards) == len(raw)
    window = _WindowStub()
    controller = _controller(window)
    controller.on_wifi_add_all(widget._received_files)
    request, _callbacks = window.destination_controller.routes[0]
    audio = request.assets[0].item
    assert audio["type"] == "audio"
    assert audio["key_symbol"] == "sound" and audio["track"] == 2
    assert audio["meps_language"] == 5


def test_single_destination_completion_transfers_only_referenced_file():
    window = _WindowStub()
    window.wifi_receive_widget._received_files = [
        {
            "path": "clip.mp4",
            "title": "Clip",
            "type": "video",
        }
    ]
    window.wifi_receive_widget._wifi_tmp_files = {"clip.mp4"}
    controller = _controller(window)

    controller.on_wifi_request_add_single("clip.mp4", "Clip", "original.mp4")

    request, callbacks = window.destination_controller.routes[0]
    assert request.assets[0].item["original_filename"] == "original.mp4"
    callbacks["completed"](MediaDestinationOutcome(1, ("clip.mp4",), ("clip.mp4",)))
    assert window.wifi_receive_widget._wifi_tmp_files == set()
    assert window.wifi_receive_widget.removed == ["clip.mp4"]


def test_batch_destination_preserves_added_files_and_clears_only_after_success():
    window = _WindowStub()
    entries = [
        {"path": "a.mp4", "title": "A", "type": "video"},
        {"path": "b.mp4", "title": "B", "type": "video"},
    ]
    window.wifi_receive_widget._wifi_tmp_files = {"a.mp4", "b.mp4"}
    controller = _controller(window)

    controller.on_wifi_add_all(entries)

    assert window.wifi_receive_widget.clear_all_count == 0
    _request, callbacks = window.destination_controller.routes[0]
    callbacks["completed"](MediaDestinationOutcome(1, ("a.mp4",), ("a.mp4",)))
    assert window.wifi_receive_widget._wifi_tmp_files == {"b.mp4"}
    assert window.wifi_receive_widget.removed == ["a.mp4"]
    assert window.wifi_receive_widget.clear_all_count == 0


def test_failed_destination_keeps_wifi_card_and_temporary_file():
    window = _WindowStub()
    window.wifi_receive_widget._received_files = [
        {"path": "document.pdf", "title": "Document", "type": "document"}
    ]
    window.wifi_receive_widget._wifi_tmp_files = {"document.pdf"}
    controller = _controller(window)

    controller.on_wifi_request_add_single("document.pdf", "Document", "document.pdf")
    request, callbacks = window.destination_controller.routes[0]
    assert request.assets[0].import_kind == "pdf"
    assert request.assets[0].import_path == "document.pdf"

    callbacks["completed"](MediaDestinationOutcome(0))

    assert window.wifi_receive_widget._wifi_tmp_files == {"document.pdf"}
    assert window.wifi_receive_widget.removed == []


def test_wifi_media_controller_uses_explicit_dependencies():
    controller = _controller(_WindowStub())

    assert not hasattr(controller, "_window")


def test_wifi_receive_widget_sends_metadata_copies_without_eager_cleanup():
    emitted = []
    entry = {
        "path": "song.mp3",
        "title": "Song",
        "type": "audio",
        "key_symbol": "sjjm",
        "track": 12,
    }
    widget = SimpleNamespace(
        _received_files=[entry],
        request_add_all_to_destination=SimpleNamespace(emit=emitted.append),
    )

    WifiReceiveWidget._on_send_all(widget)

    assert emitted == [[entry]]
    assert emitted[0][0] is not entry


def test_wifi_receive_widget_exposes_copies_and_transfers_temp_ownership():
    entry = {"path": "clip.mp4", "title": "Clip"}
    widget = SimpleNamespace(
        _received_files=[entry],
        _wifi_tmp_files={"clip.mp4", "other.mp4"},
    )

    received = WifiReceiveWidget.received_entry(widget, "clip.mp4")
    WifiReceiveWidget.preserve_temp_file(widget, "clip.mp4")

    assert received == entry
    assert received is not entry
    assert widget._wifi_tmp_files == {"other.mp4"}


@pytest.fixture
def wifi_playlist_route(tmp_path):
    store = ProfileMediaStore(tmp_path / "media", tmp_path / "images")
    conversion = Mock()
    conversion.cached_pdf_pages.return_value = []
    notifications = Mock()
    widget = WifiReceiveWidget(
        Mock(),
        notifications=notifications,
        document_conversion_service=conversion,
        profile_media_store=store,
        jwpub_import_thread_factory=Mock(),
        qr_generation_session_factory=Mock(),
        wifi_receive_server_factory=Mock(),
        media_info_service_factory=Mock(),
    )
    clip = store.save_embedded(b"media", "clip.mp4")
    widget._wifi_tmp_files.add(clip)  # An embedded file produced by Wi-Fi JWL expansion.
    widget._received_files.append({"path": clip, "title": "Clip", "type": "video"})
    window = _WindowStub()
    window.wifi_receive_widget = widget
    assets = PlaylistImportController(
        PlaylistImportContext(
            dialog_parent=widget,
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
    yield controller, widget, Path(clip), conversion, session, feedback
    widget.close()


def test_wifi_stop_during_mixed_batch_preparation_keeps_sources_until_write(
    wifi_playlist_route, tmp_path,
):
    controller, widget, clip, conversion, session, _feedback = wifi_playlist_route
    pdf = tmp_path / "document.pdf"
    pdf.write_bytes(b"PDF")
    widget._received_files.append({"path": str(pdf), "title": "Document", "type": "document"})
    controller.on_wifi_add_all(widget._received_files.copy())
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
    controller.on_wifi_request_add_single(str(clip), "Clip", "clip.mp4")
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
    controller.on_wifi_request_add_single(str(clip), "Clip", "clip.mp4")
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
