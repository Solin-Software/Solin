from __future__ import annotations

from collections.abc import Callable
from functools import partial
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from solin.controllers.snapshot_write_coordinator import SnapshotWriteCoordinator
from solin.core.foundation.resource_lanes import ResourceLaneRegistry
from solin.core.i18n.strings import tr_item_count
from solin.core.media.destination_flow import DestinationFeedback, DestinationOperations, MediaDestinationFlow
from solin.core.media.destinations import (
    MediaDestinationOutcome,
    MediaDestinationSelection,
    MediaRouteAction,
    PlaylistDestinationTarget,
    PlaylistWriteProblem,
    PreparedMediaBatch,
    PreparedMediaSource,
    create_media_destination_request,
)
from solin.core.playlists.destinations import SavedPlaylistDestinations
from solin.core.playlists.saved import SavedPlaylists
from solin.core.playlists.storage import PlaylistRepository
from solin.core.storage.json_files import JsonDirectorySyncError
from solin.ui.qml.playlist.catalog import CatalogRole
from solin.widgets.playlist.list_view import PlaylistListView
from solin.widgets.playlist.widget import PlaylistEditView, PlaylistWidget
from tests._qt import dispose_widget, wait_until


def _item(item_id, url=None, **metadata):
    return {"id": item_id, "url": url or f"{item_id}.mp4", "type": "video", **metadata}


def _playlist(*items):
    return {
        "id": "saved",
        "name": "Saved",
        "sections": [{"id": "talk", "name": "Talk", "position": 0, "color_hue": 215}],
        "items": list(items) or [_item("existing", section_id="talk")],
        "markers": [],
    }


class _Snapshots:
    def __init__(self):
        self.requests: list[tuple[str, int, Callable[[], None]]] = []
        self.accepting = True
        self.discard_failed = Mock()

    def request(self, key, writer, *, conflict_key):
        if not self.accepting:
            return 0
        generation = len(self.requests) + 1
        self.requests.append((key, generation, writer))
        return generation

    def complete_latest(self):
        key, generation, writer = self.requests[-1]
        try:
            writer()
        except OSError as error:
            self.saved.snapshot_failed(key, generation, str(error))
        else:
            self.saved.snapshot_written(key, generation)


@pytest.fixture
def saved_destinations(tmp_path):
    def build(*, playlist=None, select=None, language=None, cancel=None):
        lanes = ResourceLaneRegistry()
        repository = PlaylistRepository(tmp_path / "playlists.json", resource_lanes=lanes)
        repository.save_strict([playlist] if playlist is not None else [])
        snapshots = _Snapshots()
        saved = SavedPlaylists(repository, lanes, snapshots.request, snapshots.discard_failed)
        destinations = SavedPlaylistDestinations(
            saved,
            select_publications=select or Mock(),
            media_language=language or (lambda: "T"),
            cancel_publications=cancel or Mock(),
        )
        snapshots.saved = saved
        changed = []
        destinations.subscribe(changed.append)
        return SimpleNamespace(
            destinations=destinations, snapshots=snapshots, saved=saved,
            repository=repository, changed=changed,
        )

    return build


def _open(env, target=None):
    session = env.destinations.open_playlist_destination(
        target or PlaylistDestinationTarget("saved", "Saved")
    )
    assert session is not None
    return session


def _import(env, *, target=None, errors=None, paths=None):
    return _open(env, target).import_publications(
        paths or ["source.jwpub"], errors.append if errors is not None else Mock(),
    )


def _add(env, items, *, target=None):
    results = []
    _open(env, target).add_items(items, results.append)
    if env.snapshots.requests and not results:
        env.snapshots.complete_latest()
    return results[0]


def _persisted_items(env):
    return env.repository.load_strict()[0]["items"]


def test_publication_selector_uses_shared_placement_and_waits_for_persist_ack(saved_destinations):
    results = []

    def select(paths, **options):
        assert paths == ["source.jwpub"]
        placement = options["placement_ref"]()
        assert placement["id"] == "saved"
        placement["name"] = "Mutated copy"
        options["insert"]([_item("new")], "section:talk", 0, results.append)
        assert results == []
        assert env.changed == []
        env.snapshots.complete_latest()

    env = saved_destinations(playlist=_playlist(), select=select)
    assert _import(env) == MediaDestinationOutcome(1, ("new.mp4",))
    assert results[0].target_valid
    assert results[0].added_items[0]["section_id"] == "talk"
    assert [item["id"] for item in _persisted_items(env)] == ["new", "existing"]
    assert env.saved.find("saved")["name"] == "Saved"
    assert env.changed == ["saved"]


@pytest.mark.parametrize("includes_batch", [True, False])
def test_publication_selector_checks_contents_of_newer_snapshot(saved_destinations, includes_batch):
    def select(_paths, **options):
        results = []
        options["insert"]([_item("new")], "root", 0, results.append)
        if not includes_batch:
            env.saved.find("saved")["items"].pop(0)
        env.saved.persist()
        assert results == []
        env.snapshots.complete_latest()
        assert results[0].target_valid is includes_batch

    env = saved_destinations(playlist=_playlist(), select=select)
    outcome = _import(env)
    if includes_batch:
        assert outcome == MediaDestinationOutcome(1, ("new.mp4",))
    else:
        assert outcome is None
        assert [item["id"] for item in _persisted_items(env)] == ["existing"]
        assert env.changed == []


@pytest.mark.parametrize("can_queue_rollback", [True, False])
def test_retired_publication_context_settles_only_after_durable_rollback(
    saved_destinations, can_queue_rollback,
):
    language = ["T"]
    results = []

    def select(_paths, **options):
        options["insert"]([_item("new")], "root", 0, results.append)
        language[0] = "E"
        env.snapshots.accepting = can_queue_rollback
        env.snapshots.complete_latest()
        assert [item["id"] for item in env.saved.find("saved")["items"]] == ["existing"]
        assert [item["id"] for item in _persisted_items(env)] == ["new", "existing"]
        if can_queue_rollback:
            assert results == []
            env.snapshots.complete_latest()

    env = saved_destinations(playlist=_playlist(), select=select, language=lambda: language[0])
    outcome = _import(env)
    if can_queue_rollback:
        assert outcome is None
        assert not results[0].target_valid
        assert [item["id"] for item in _persisted_items(env)] == ["existing"]
    else:
        assert outcome is None
        assert not results[0].target_valid and results[0].added_items == ()
        assert [item["url"] for item in results[0].retained_items] == ["new.mp4"]


def test_publication_selector_creates_once_and_keeps_only_selected_batches(saved_destinations):
    def select(paths, **options):
        assert len(paths) == 3
        assert env.saved.playlists == []
        assert options["placement_ref"]()["items"] == []
        for item in (_item("selected-image", "one.png", type="image"), _item("selected-video")):
            result = []
            options["insert"]([item], "root", 0, result.append)
            assert not result
            env.snapshots.complete_latest()
            assert result[0].added_count == 1
        assert len(env.saved.playlists) == 1
        assert options["placement_ref"]()["id"] == env.saved.playlists[0]["id"]

    env = saved_destinations(select=select)
    outcome = _import(
        env, target=PlaylistDestinationTarget("", "Imported", create_new=True),
        paths=["first.jwpub", "second.jwpub", "cancelled.jwpub"],
    )
    assert outcome == MediaDestinationOutcome(2, ("one.png", "selected-video.mp4"))
    assert [item["id"] for item in _persisted_items(env)] == ["selected-video", "selected-image"]


def test_publication_selector_cancel_does_not_create_new_playlist(saved_destinations):
    selector = Mock()
    env = saved_destinations(select=selector)
    assert _import(env, target=PlaylistDestinationTarget("", "Imported", create_new=True)) is None
    selector.assert_called_once()
    assert env.snapshots.requests == []
    assert env.saved.playlists == env.repository.load_strict() == []


def test_new_destination_stays_hidden_when_another_edit_saves_and_the_write_fails(
    saved_destinations, monkeypatch,
):
    env = saved_destinations(playlist=_playlist())
    target = PlaylistDestinationTarget("", "New playlist", create_new=True)
    results = []
    _open(env, target).add_items([_item("new")], results.append)

    assert env.destinations.get_playlist_names() == [("saved", "Saved")]
    assert len(env.saved.playlists) == 1
    env.saved.find("saved")["name"] = "Renamed"
    env.saved.persist()
    with monkeypatch.context() as patch:
        patch.setattr(env.repository, "save_strict", Mock(side_effect=OSError("disk full")))
        env.snapshots.complete_latest()

    assert results[0].problem is PlaylistWriteProblem.SAVE_FAILED
    env.snapshots.complete_latest()
    assert env.repository.load_strict() == env.saved.playlists
    assert env.destinations.get_playlist_names() == [("saved", "Renamed")]
    assert not env.changed


def test_new_destination_rejects_a_name_claimed_by_another_save(saved_destinations):
    env = saved_destinations(playlist=_playlist())
    results = []
    target = PlaylistDestinationTarget("", "New playlist", create_new=True)
    _open(env, target).add_items([_item("new")], results.append)

    env.saved.find("saved")["name"] = "NEW PLAYLIST"
    env.saved.persist()
    env.snapshots.complete_latest()

    assert results[0].problem is PlaylistWriteProblem.NAME_CONFLICT
    assert results[0].added_items == ()
    assert env.destinations.get_playlist_names() == [("saved", "NEW PLAYLIST")]
    assert env.repository.load_strict() == env.saved.playlists
    assert len(env.snapshots.requests) == 2


def test_publication_selector_rolls_back_when_snapshot_save_fails(
    saved_destinations, monkeypatch,
):
    results = []

    def select(_paths, **options):
        options["insert"]([_item("new")], "root", 0, results.append)

        with monkeypatch.context() as patch:
            patch.setattr(env.repository, "save_strict", Mock(side_effect=OSError("disk full")))
            env.snapshots.complete_latest()
        assert not results[0].target_valid
        assert len(env.snapshots.requests) == 1

    env = saved_destinations(playlist=_playlist(), select=select)
    errors = []
    assert _import(env, errors=errors) is None
    assert len(errors) == 1 and errors[0].problem is PlaylistWriteProblem.SAVE_FAILED
    assert [item["id"] for item in _persisted_items(env)] == ["existing"]
    assert env.saved.playlists == env.repository.load_strict()
    assert env.changed == ["saved"]


def _direct_flow(env, *, target=None, started=None, outcomes=None, feedback=None):
    started = [] if started is None else started
    outcomes = [] if outcomes is None else outcomes
    asset = _item("new")
    request = create_media_destination_request(asset)
    assert request is not None
    feedback = feedback or Mock(spec=DestinationFeedback)
    flow = MediaDestinationFlow(
        request,
        DestinationOperations(
            playlists=env.destinations,
            assets=SimpleNamespace(
                prepare_destination_assets=lambda _assets, callback: started.append(callback)
            ),
            meetings=Mock(),
        ),
        publish=lambda _update: None, dispatch=lambda callback: callback(),
        feedback=feedback, translate_placement=str, prepare=None, play=None,
        completed=outcomes.append,
    )
    flow.finish(MediaDestinationSelection(
        MediaRouteAction.ADD, target or PlaylistDestinationTarget("saved", "Saved"),
    ))
    return started, outcomes


@pytest.mark.parametrize("write_fails", [False, True])
def test_direct_insertion_does_not_report_references_before_persistence(
    saved_destinations, monkeypatch, write_fails,
):
    env = saved_destinations(playlist=_playlist())
    started, outcomes = _direct_flow(env)
    started[0](PreparedMediaBatch((PreparedMediaSource("incoming.mp4", (_item("new"),)),)))

    assert outcomes == []
    assert env.changed == []
    assert [item["id"] for item in _persisted_items(env)] == ["existing"]
    if write_fails:
        with monkeypatch.context() as patch:
            patch.setattr(env.repository, "save_strict", Mock(side_effect=OSError("disk full")))
            env.snapshots.complete_latest()
        assert len(env.snapshots.requests) == 1
        env.snapshots.discard_failed.assert_called_once_with(env.saved.snapshot_key, 1)
        assert outcomes == [MediaDestinationOutcome(0, destination_accepted=False)]
        assert env.changed == ["saved"]
        assert [item["id"] for item in _persisted_items(env)] == ["existing"]
    else:
        env.snapshots.complete_latest()
        assert outcomes == [MediaDestinationOutcome(1, ("new.mp4",), ("incoming.mp4",))]
        assert env.changed == ["saved"]
        assert [item["id"] for item in _persisted_items(env)] == ["existing", "new"]


def test_direct_destination_rejects_a_list_replaced_during_preparation(saved_destinations):
    env = saved_destinations(playlist=_playlist())
    started, outcomes = _direct_flow(env)
    env.saved.playlists[:] = [_playlist(_item("replacement"))]
    started[0](PreparedMediaBatch((PreparedMediaSource("incoming.mp4", (_item("new"),)),)))

    assert outcomes == [MediaDestinationOutcome(0, destination_accepted=False)]
    assert env.snapshots.requests == []
    assert env.changed == []


def test_direct_destination_only_acknowledges_sources_kept_in_a_newer_snapshot(saved_destinations):
    env = saved_destinations(playlist=_playlist(_item("existing", "stored.mp3", type="audio")))
    started, outcomes = _direct_flow(env)
    started[0](PreparedMediaBatch((
        PreparedMediaSource("kept.mp4", (_item("existing", "kept.mp4"),)),
        PreparedMediaSource("removed.mp4", (_item("removed"),)),
        PreparedMediaSource("document.pdf", (
            _item("page-1", "page-1.png", type="image"),
            _item("page-2", "page-2.png", type="image"),
        )),
        PreparedMediaSource("stored.mp3", (_item("stored-copy", "stored.mp3", type="audio"),)),
        PreparedMediaSource("new-audio", (_item("audio", "new.mp3", type="audio"),)),
        PreparedMediaSource("duplicate-audio", (_item("audio-copy", "new.mp3", type="audio"),)),
    )))
    playlist = env.saved.find("saved")
    removed_ids = {"removed", "page-2", "audio"}
    playlist["items"] = [item for item in playlist["items"] if item["id"] not in removed_ids]
    env.saved.persist()
    env.snapshots.complete_latest()

    assert outcomes == [MediaDestinationOutcome(
        2, ("kept.mp4", "page-1.png", "stored.mp3"), ("kept.mp4", "stored.mp3"),
    )]
    assert env.changed == ["saved"]
    stored = _persisted_items(env)
    assert [item["url"] for item in stored] == ["stored.mp3", "kept.mp4", "page-1.png"]
    assert stored[0]["id"] != stored[1]["id"]


@pytest.fixture
def build_playlist_widget(request, tmp_path):
    def build(saved, notifications):
        widget = PlaylistWidget(
            None,
            notifications=notifications,
            playback_protection=Mock(),
            profile_paths=SimpleNamespace(
                embedded_dir=tmp_path / "embedded", thumb_cache_dir=tmp_path / "thumbnails",
            ),
            document_conversion_service=Mock(),
            storage_paths=Mock(),
            saved_playlists=saved,
            profile_media_store=Mock(),
            jwpub_selection_factory=Mock(),
            playlist_thumbnail_store=Mock(),
            watched_folder_file_store=Mock(),
            watched_folder_playlist_store=Mock(),
            watched_folder_watcher_factory=Mock(),
            playlist_cleanup_queue_factory=Mock(),
            media_cache_manager=Mock(media_cache_dir=tmp_path / 'media'),
            media_tree_runtime=Mock(),
            jw_catalog_service_factory=Mock(),
            jw_catalog_thumbnail_session_factory=Mock(),
            jw_songs_store=Mock(),
            media_info_queue_factory=Mock(),
            defer_editor_qml=True,
            defer_build=True,
        )
        request.addfinalizer(lambda: dispose_widget(widget))
        request.addfinalizer(widget.cleanup)
        return widget

    return build


def test_open_temp_playlist_on_first_navigation(saved_destinations, build_playlist_widget):
    env = saved_destinations()
    widget = build_playlist_widget(env.saved, Mock())
    items = [_item("video"), _item("image", "image.jpg", type="image")]

    widget.show()
    playlist_id = widget.open_temp_playlist(items)

    assert widget.is_temporary_edit
    editor = widget.findChild(PlaylistEditView)
    assert editor is not None
    playlist = editor.playlist_export_snapshot("solin")
    assert playlist is not None
    assert playlist["id"] == playlist_id
    assert [item["url"] for item in playlist["items"]] == ["video.mp4", "image.jpg"]
    wait_until(editor.isVisible, description="temporary playlist editor to become visible")


def test_playlist_widget_reports_ordinary_save_failure_without_opening_editor(
    saved_destinations, build_playlist_widget, monkeypatch,
):
    env = saved_destinations(playlist=_playlist())
    notifications = Mock()
    build_playlist_widget(env.saved, notifications)
    env.saved.find("saved")["name"] = "Renamed"
    env.saved.persist()

    with monkeypatch.context() as patch:
        patch.setattr(env.repository, "save_strict", Mock(side_effect=OSError("disk full")))
        env.snapshots.complete_latest()
        env.snapshots.complete_latest()
    notifications.error.assert_called_once()

    env.snapshots.complete_latest()
    assert env.repository.load_strict() == env.saved.playlists
    env.saved.find("saved")["name"] = "Renamed again"
    env.saved.persist()
    with monkeypatch.context() as patch:
        patch.setattr(env.repository, "save_strict", Mock(side_effect=OSError("disk full again")))
        env.snapshots.complete_latest()
    assert notifications.error.call_count == 2


def test_after_replace_failure_waits_for_compensation_and_preserves_other_edits(
    saved_destinations, monkeypatch,
):
    env = saved_destinations(playlist=_playlist())
    started, outcomes = _direct_flow(env)
    started[0](PreparedMediaBatch((PreparedMediaSource("incoming.mp4", (_item("new"),)),)))
    playlist = env.saved.find("saved")
    assert playlist is not None
    playlist["name"] = "Renamed"
    env.saved.persist()

    save = env.repository.save_strict

    def write_then_fail(playlists):
        save(playlists)
        raise JsonDirectorySyncError("could not confirm directory sync")

    with monkeypatch.context() as patch:
        patch.setattr(env.repository, "save_strict", write_then_fail)
        env.snapshots.complete_latest()
    assert outcomes == []
    assert "new" in {item["id"] for item in _persisted_items(env)}
    assert [item["id"] for item in playlist["items"]] == ["existing"]
    assert playlist["name"] == "Renamed"
    env.snapshots.complete_latest()
    assert outcomes == [MediaDestinationOutcome(0, destination_accepted=False)]
    assert env.saved.playlists == env.repository.load_strict()


@pytest.mark.parametrize("rollback_replaces_file", [False, True])
def test_failed_compensation_does_not_report_success_or_release_referenced_files(
    saved_destinations, monkeypatch, rollback_replaces_file,
):
    results = []
    language = ["T"]

    def select(_paths, **options):
        options["insert"]([_item("new")], "root", 0, results.append)
        language[0] = "E"
        env.snapshots.complete_latest()
        assert not results
        env.snapshots.complete_latest()

    env = saved_destinations(playlist=_playlist(), select=select, language=lambda: language[0])
    save = env.repository.save_strict

    def fail_after_first_replace(playlists):
        if any(item["id"] == "new" for item in playlists[0]["items"]):
            save(playlists)
            if rollback_replaces_file:
                return
            raise JsonDirectorySyncError("could not confirm directory sync")
        if rollback_replaces_file:
            save(playlists)
            raise JsonDirectorySyncError("could not confirm directory sync")
        raise OSError("disk full")

    errors = []
    monkeypatch.setattr(env.repository, "save_strict", fail_after_first_replace)
    assert _import(env, errors=errors) is None
    result = results[0]
    assert not result.target_valid and result.added_items == ()
    assert [item["url"] for item in result.retained_items] == ["new.mp4"]
    assert errors == [result]
    assert env.changed == ["saved"]


@pytest.mark.parametrize("closing", [False, True])
def test_destination_receives_confirmation_from_the_real_background_writer(
    tmp_path, qt_object_owner, request, closing,
):
    lanes = ResourceLaneRegistry()
    snapshots = SnapshotWriteCoordinator(
        debounce_ms=60_000 if closing else 0, resource_lanes=lanes, parent=qt_object_owner,
    )
    request.addfinalizer(snapshots.shutdown)
    repository = PlaylistRepository(tmp_path / "playlists.json", resource_lanes=lanes)
    saved = SavedPlaylists(repository, lanes, snapshots.request, snapshots.discard_failed)
    destinations = SavedPlaylistDestinations(
        saved, select_publications=Mock(), media_language=lambda: "T", cancel_publications=Mock(),
    )
    snapshots.writeCompleted.connect(saved.snapshot_written)
    snapshots.writeFailed.connect(saved.snapshot_failed)
    session = destinations.open_playlist_destination(
        PlaylistDestinationTarget("", "New playlist", create_new=True)
    )
    assert session is not None
    persisted = []
    session.add_items([_item("new")], lambda result: persisted.append(
        (result, repository.load_strict())
    ))
    assert persisted == []
    if closing:
        destinations.close(partial(snapshots.flush_pending, wait_ms=3_000))
        assert len(persisted) == 1
    wait_until(lambda: bool(persisted), description="durable playlist result")
    assert len(persisted) == 1
    result, stored = persisted[0]
    assert [item["url"] for item in result.added_items] == ["new.mp4"]
    assert [item["url"] for item in stored[0]["items"]] == ["new.mp4"]


def test_reentrant_destination_insertion_cannot_overtake_a_queued_insertion(saved_destinations):
    env = saved_destinations(playlist=_playlist())
    session = _open(env)
    received = []

    def first_completed(result):
        received.append(result.added_items[0]["url"])
        session.add_items([_item("reentrant")], lambda outcome: received.append(
            outcome.added_items[0]["url"]
        ))

    session.add_items([_item("first")], first_completed)
    session.add_items([_item("second")], lambda result: received.append(
        result.added_items[0]["url"]
    ))

    assert received == []
    for _ in range(3):
        env.snapshots.complete_latest()

    assert received == ["first.mp4", "second.mp4", "reentrant.mp4"]
    assert [row["url"] for row in _persisted_items(env)][1:] == received


def test_destination_ignores_a_queued_completion_error_and_continues_saving(saved_destinations):
    env = saved_destinations(playlist=_playlist())
    other = {**_playlist(), "id": "other", "name": "Other"}
    env.saved.playlists.append(other)
    first = Mock()
    rejected = Mock(side_effect=RuntimeError("consumer failed"))
    last = Mock()
    session = _open(env)
    session.add_items([_item("first")], first)
    _open(env, PlaylistDestinationTarget("other", "Other")).add_items([_item("rejected")], rejected)
    session.add_items([_item("last")], last)
    env.saved.playlists.remove(other)

    env.snapshots.complete_latest()
    first.assert_called_once()
    rejected.assert_called_once()
    assert not rejected.call_args.args[0].target_valid
    assert len(env.snapshots.requests) == 2
    env.snapshots.complete_latest()

    last.assert_called_once()
    assert last.call_args.args[0].added_count == 1
    assert [item["id"] for item in _persisted_items(env)] == ["existing", "first", "last"]


def test_close_with_unsettled_write_rejects_the_queue_and_keeps_inflight_files(saved_destinations):
    received = []
    queued = []
    cancel = Mock()
    flush = Mock()

    def select(_paths, **options):
        options["insert"]([_item("inflight")], "root", 0, received.append)
        _open(env).add_items([_item("queued")], queued.append)
        env.destinations.close(flush)
        cancel.assert_called_once_with(options["scope_id"])
        assert not options["is_current"]()
        env.snapshots.complete_latest()

    env = saved_destinations(playlist=_playlist(), select=select, cancel=cancel)

    assert _import(env) is None
    flush.assert_called_once_with(env.saved.snapshot_key)
    assert len(received) == 1 and received[0].added_items == ()
    assert [item["url"] for item in received[0].retained_items] == ["inflight.mp4"]
    assert len(queued) == 1 and not queued[0].target_valid
    assert not queued[0].retained_items
    assert [item["url"] for item in _persisted_items(env)] == ["inflight.mp4", "existing.mp4"]


def test_strict_transfer_save_cannot_be_overwritten_by_an_older_queued_snapshot(saved_destinations):
    env = saved_destinations(playlist=_playlist())
    env.saved.persist()
    env.saved.playlists.append({"id": "imported", "name": "Imported", "items": []})
    env.saved.save_now(rollback=Mock())
    env.snapshots.complete_latest()
    assert env.repository.load_strict() == env.saved.playlists


def test_newer_strict_save_wins_over_a_delayed_failure_signal(saved_destinations):
    env = saved_destinations(playlist=_playlist())
    results = []
    _open(env).add_items([_item("new")], results.append)
    key, generation, _writer = env.snapshots.requests[-1]
    env.saved.playlists.append({"id": "imported", "name": "Imported", "items": []})
    env.saved.save_now(rollback=Mock())
    env.saved.snapshot_failed(key, generation, "superseded write failed")
    env.snapshots.discard_failed.assert_called_once_with(key, generation)
    assert len(results) == 1
    assert [item["url"] for item in results[0].added_items] == ["new.mp4"]
    assert env.repository.load_strict() == env.saved.playlists


@pytest.mark.parametrize(("list_id", "section_id"), [("root", None), ("section:talk", "talk")])
def test_playlist_destination_inserts_at_chosen_position_and_saves_once(
    saved_destinations, list_id, section_id,
):
    env = saved_destinations(playlist=_playlist())
    result = _add(env, [_item("new")], target=PlaylistDestinationTarget(
        "saved", "Saved", list_id=list_id, insert_index=0,
    ))
    assert result.added_count == 1
    stored = _persisted_items(env)
    assert [item["id"] for item in stored] == ["new", "existing"]
    assert stored[0]["section_id"] == section_id
    assert len(env.snapshots.requests) == 1


def test_playlist_view_refreshes_only_the_visible_saved_editor_after_confirmation(
    saved_destinations, request, monkeypatch,
):
    env = saved_destinations(playlist=_playlist())
    list_view = PlaylistListView(
        env.saved.playlists, None, persist_playlists=env.saved.persist,
        watched_folder_file_store=None, watched_folder_playlist_store=None,
        media_tree_runtime=SimpleNamespace(), schedule_cleanup=Mock(),
    )
    request.addfinalizer(lambda: dispose_widget(list_view))
    list_view.refresh()
    catalog = list_view.catalog.personal
    card = catalog.index(0)
    model_reset = Mock()
    catalog.modelReset.connect(model_reset)
    reconcile = Mock()
    edit_view = SimpleNamespace(_pl=env.saved.find("saved"), _reconcile_playlist=reconcile)
    widget = SimpleNamespace(
        _saved_playlists=env.saved, _list_view=list_view,
        _edit_view=edit_view, _stack=SimpleNamespace(currentIndex=lambda: 1),
    )
    env.destinations.subscribe(lambda playlist_id: PlaylistWidget.refresh_saved_playlist(
        widget, playlist_id,
    ))
    _open(env).add_items([_item("new")], Mock())
    assert card.data(CatalogRole.COUNT_LABEL) == tr_item_count(1)
    reconcile.assert_not_called()
    env.snapshots.complete_latest()
    model_reset.assert_not_called()
    assert card.data(CatalogRole.COUNT_LABEL) == tr_item_count(2)
    reconcile.assert_called_once()
    assert edit_view._pl is env.saved.find("saved")

    edit_view._pl = _playlist()  # Even the same ID cannot match a separate editor collection.
    _add(env, [_item("another")])
    assert card.data(CatalogRole.COUNT_LABEL) == tr_item_count(3)
    reconcile.assert_called_once()

    _open(env).add_items([_item("unsaved")], Mock())
    reconciling_playlist = env.saved.find("saved")
    list_view.refresh_playlist("saved", reconciling_playlist)
    assert card.data(CatalogRole.COUNT_LABEL) == tr_item_count(4)
    monkeypatch.setattr(env.repository, "save_strict", Mock(side_effect=OSError("disk full")))
    env.snapshots.complete_latest()
    assert card.data(CatalogRole.COUNT_LABEL) == tr_item_count(3)


@pytest.mark.parametrize("duplicate", [False, True])
def test_playlist_destination_rejects_stale_section_and_does_not_save(saved_destinations, duplicate):
    env = saved_destinations(playlist=_playlist(_item("existing", "song.mp3", type="audio")))
    session = _open(env, PlaylistDestinationTarget(
        "saved", "Saved", list_id="section:talk", insert_index=0,
    ))
    env.saved.find("saved")["sections"].clear()
    results = []
    url = "song.mp3" if duplicate else "new.mp3"
    session.add_items([_item("new", url, type="audio")], results.append)

    assert len(results) == 1 and not results[0].target_valid
    assert env.snapshots.requests == []
    assert [item["id"] for item in _persisted_items(env)] == ["existing"]


def test_playlist_placement_ref_is_an_isolated_snapshot(saved_destinations):
    env = saved_destinations(playlist=_playlist())
    assert env.destinations.get_playlist_names() == [("saved", "Saved")]
    snapshot = env.destinations.playlist_placement_ref("saved")
    assert snapshot is not None
    snapshot["sections"][0]["name"] = "Changed"
    assert env.saved.find("saved")["sections"][0]["name"] == "Talk"


@pytest.mark.parametrize("jw_video", [False, True])
def test_playlist_destination_adds_repeated_video_as_new_occurrence(saved_destinations, jw_video):
    if jw_video:
        metadata = dict(key_symbol="sjjm", track=2, meps_language=5)
        original = _item("existing", "https://akamd1.jw-cdn.org/x/sjjm_T_002_r480P.mp4", **metadata)
        candidate = _item("repeat", "https://akamd1.jw-cdn.org/y/sjjm_T_002_r720P.mp4", **metadata)
    else:
        original = _item("existing")
        candidate = _item("repeat", "existing.mp4")
    env = saved_destinations(playlist=_playlist(original))
    result = _add(env, [candidate])
    assert result.duplicate_count == 0
    assert [item["id"] for item in _persisted_items(env)] == ["existing", "repeat"]


@pytest.mark.parametrize("add_video", [False, True])
def test_playlist_destination_partitions_duplicates_and_preserves_item_metadata(
    saved_destinations, add_video,
):
    env = saved_destinations()
    target = PlaylistDestinationTarget("", "New", create_new=True)
    candidates = [
        _item("song", "song.mp3", type="audio", track=3),
        _item("duplicate", "song.mp3", type="audio", track=3),
    ]
    if add_video:
        candidates.append(_item("video"))
    result = _add(env, candidates, target=target)

    assert result.duplicate_count == 1
    assert [item["id"] for item in _persisted_items(env)] == (
        ["song", "video"] if add_video else ["song"]
    )
    assert _persisted_items(env)[0]["track"] == 3
    assert len(env.snapshots.requests) == 1
    assert env.destinations.get_playlist_names() == [(env.saved.playlists[0]["id"], "New")]


def test_playlist_destination_skips_duplicate_audio_without_saving(saved_destinations):
    env = saved_destinations(playlist=_playlist(_item("song", "song.mp3", type="audio")))
    result = _add(env, [_item("other", "song.mp3", type="audio")])
    assert result.target_valid
    assert result.duplicate_count == 1
    assert result.added_items == ()
    assert result.confirmed_item_indices == (0,)
    assert env.snapshots.requests == []


def test_playlist_destination_regenerates_colliding_occurrence_ids(saved_destinations):
    env = saved_destinations(playlist=_playlist())
    candidates = [
        _item("existing", start_trim_ticks=10),
        _item("existing", start_trim_ticks=20),
    ]
    result = _add(env, candidates)
    assert result.added_count == 2
    assert len({item["id"] for item in _persisted_items(env)}) == 3
    assert [item["start_trim_ticks"] for item in result.added_items] == [10, 20]
    assert candidates[0]["id"] == candidates[1]["id"] == "existing"
