from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QObject, Qt, Signal
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QMessageBox, QWidget
from shiboken6 import isValid

from solin.controllers.media_tree_runtime import MediaTreeRuntime
from solin.core.foundation.runtime_paths import ProfilePaths, RuntimePaths
from solin.core.ingest.watched_folder_files import WatchedFolderFileStore
from solin.core.jw.language_context import JWMediaLanguageContext
from solin.core.jw.songs import JWSongsStore
from solin.core.media.cache import MediaCacheManager
from solin.core.media.destinations import (
    MediaDestinationOutcome,
    MediaDestinationRequest,
    PreparedMediaBatch,
    PreparedMediaSource,
    create_media_destination_request,
)
from solin.core.media.profile_store import ProfileMediaStore
from solin.core.media.thumbnail_store import ThumbnailStore
from solin.core.meetings.destinations import MeetingDestinationService
from solin.core.meetings.linked_folder_sync import (
    MeetingLinkedFolderSync,
    MeetingSyncIdentity,
    MeetingSyncPending,
)
from solin.core.meetings.meeting_weeks import current_monday, selectable_meeting_weeks
from solin.core.meetings.tree_store import (
    MeetingTreeOverview,
    MeetingTreeStore,
    make_meeting_tree_key,
    meeting_snapshot_write_key,
)
from solin.ui.media_insertion_feedback import notify_meeting_tree_save_failed
from solin.ui.qml.media_destination_presenter import MediaDestinationPresenter
from solin.widgets.meetings.controller_factory import (
    MeetingTreeControllerDependencies,
    MeetingTreeControllerFactory,
)
from solin.widgets.meetings.widget import MeetingsWidget
from tests.integration.test_media_destination_presenter import (
    _DialogStub,
    _NotificationsStub,
    _PlaylistImportsStub,
    _publication_request,
)
from tests.unit.test_meeting_preparation import _service, _spin_until, _week_data


class _MediaInfo(QObject):
    info_ready = Signal(int, object, str)
    duration_ready = Signal(int, int)
    request_failed = Signal(int)

    def request(self, *_args, **_kwargs):
        pass

    def invalidate(self, _token):
        pass


@pytest.fixture
def profile(tmp_path, monkeypatch, request):
    paths = RuntimePaths.from_roots(data_dir=tmp_path / "data", cache_dir=tmp_path / "cache")
    profile_paths = ProfilePaths.from_roots(
        data_dir=paths.data_dir, cache_dir=paths.cache_dir, profile_id="destinations",
    )
    profile_paths.ensure_dirs()
    runtime = MediaTreeRuntime(paths.media_cache_dir)
    request.addfinalizer(runtime.shutdown)
    cache = MediaCacheManager(
        paths.media_cache_dir, downloader_factory=lambda *_args: pytest.fail("Unexpected download"),
    )
    snapshot_writes = runtime.snapshots
    tree_store_path = tmp_path / "meeting_trees.json"
    prep, publications, store, _ = _service(
        monkeypatch, tmp_path, cache_factory=lambda _store: cache,
        tree_edits_pending=lambda: snapshot_writes.has_active_writes(
            meeting_snapshot_write_key(tree_store_path, ""),
        ),
        settle_tree_edit=lambda key, retry: snapshot_writes.settle_failed_write(
            meeting_snapshot_write_key(tree_store_path, key), retry=retry,
        ),
    )
    snapshot_writes.writeAttemptFinished.connect(
        prep.resume_reconciliations, Qt.ConnectionType.QueuedConnection,
    )
    request.addfinalizer(prep.shutdown)
    monday = current_monday()
    clock = SimpleNamespace(today=monday, context=JWMediaLanguageContext("T", "T", False))
    prep._today = lambda: clock.today
    selector = Mock()
    conversion = Mock()
    sync = MeetingLinkedFolderSync(lambda _: 0)
    factory = MeetingTreeControllerFactory(MeetingTreeControllerDependencies(
        service=publications,
        store=store,
        profile_media_store=ProfileMediaStore(profile_paths.embedded_dir, profile_paths.images_dir),
        meeting_thumbnail_store=ThumbnailStore(profile_paths.meeting_thumb_cache_dir),
        watched_folder_file_store=WatchedFolderFileStore(),
        jwpub_import_thread_factory=Mock(),
        jwpub_selection_factory=selector,
        document_conversion_service=conversion,
        profile_paths=profile_paths,
        runtime_paths=paths,
        cache_manager=cache,
        media_tree_runtime=runtime,
        linked_folder_sync=sync,
        media_info_queue_factory=_MediaInfo,
    ))
    controllers = []

    def create_controller(pub_type, language, owner):
        controller = factory.create(pub_type, language, parent=owner)
        controllers.append(controller)
        return controller

    owner = QWidget()
    destinations = MeetingDestinationService(
        prep,
        publications,
        create_controller=create_controller,
        language_context=lambda: clock.context,
        auto_download=lambda: False,
        watched_folder="",
        today=lambda: clock.today,
        parent=owner,
    )

    def cleanup():
        destinations.shutdown()
        owner.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    request.addfinalizer(cleanup)

    def mount_page(*, await_snapshots=True):
        memorial = Mock()
        memorial.is_memorial_week.return_value = False
        memorial.has_prepared_content.return_value = False
        thumbnail_factory = Mock()
        page = MeetingsWidget(
            ui_locale=lambda: "en",
            destinations=destinations,
            controller_factory=factory,
            playback_protection=None,
            document_conversion_service=conversion,
            cache_manager=cache,
            jw_catalog_service_factory=lambda _parent: Mock(),
            jw_catalog_thumbnail_session_factory=thumbnail_factory,
            jw_songs_store=JWSongsStore(tmp_path, owner),
            media_settings=SimpleNamespace(meetings_auto_download=lambda: False),
            memorial_service_factory=lambda _parent: memorial,
            parent=owner,
        )
        request.addfinalizer(page.cleanup)
        page.preparation_handle.start()
        _spin_until(lambda: page.preparation_handle.is_terminal)
        if await_snapshots:
            assert page._overview.rootObject() is not None, page.preparation_handle.failure_message
            _spin_until(lambda: page._snapshot_preparation.is_terminal)
        return page

    image = QImage(4, 4, QImage.Format.Format_RGB32)
    image.fill(QColor("blue"))
    media = tmp_path / "clip.png"
    assert image.save(str(media))
    return SimpleNamespace(
        destinations=destinations, controllers=controllers, monday=monday, mount_page=mount_page,
        store=store, owner=owner, clock=clock, selector=selector, publications=publications,
        media=media, sync=sync, runtime=runtime,
    )


def _seed(profile, monday, pub_type="mwb", *, sign=False, **kwargs):
    key = make_meeting_tree_key(pub_type, monday, "T", "20260500", is_sign_language=sign)
    return profile.store.save(key, [], "baseline", overview=MeetingTreeOverview(title=pub_type), **kwargs)


def _open_midweek(bridge):
    bridge.showMeetings()
    bridge.chooseMeeting("mwb")


def _route(profile, drive, *, assets=None, media: MediaDestinationRequest | None = None, hold_sources=None):
    notifications = _NotificationsStub()
    outcomes = []
    presenter = MediaDestinationPresenter(
        playlists=SimpleNamespace(get_playlist_names=lambda: []),
        meetings=profile.destinations,
        assets=assets or _PlaylistImportsStub(),
        notifications=notifications,
        parent=profile.owner,
        dialog_factory=lambda bridge, parent: _DialogStub(bridge, parent, drive),
    )
    presenter.route(
        media or create_media_destination_request({"url": str(profile.media), "title": "Clip"}),
        completed=outcomes.append,
        hold_playlist_sources=hold_sources,
    )
    return outcomes, notifications.events


def test_destination_week_preparation_does_not_navigate_the_page(profile):
    _seed(profile, profile.monday)
    page = profile.mount_page()
    profile.publications.loads.clear()
    next_monday = profile.monday + timedelta(weeks=1)

    def drive(bridge):
        bridge.showMeetings()
        bridge.nextWeek()
        assert bridge.weekMonday == next_monday.isoformat()
        bridge.downloadMeeting("wt")
        bridge.cancel()

    _route(profile, drive)

    assert page._overview.bridge.selectedWeek == profile.monday.isoformat()
    assert page._stack.currentWidget() is page._overview
    assert not profile.controllers
    assert [load["monday"] for load in profile.publications.loads] == [next_monday]
    assert profile.destinations.destination_targets(next_monday)[0].status == "download"


@pytest.mark.parametrize("detail_open", [False, True])
def test_route_and_detail_share_the_persisted_meeting(profile, detail_open):
    snapshot = _seed(profile, profile.monday)
    page = profile.mount_page() if detail_open else None
    if page is not None:
        page._overview.bridge.activate("mwb")

    outcomes, events = _route(profile, _open_midweek)

    # Mounting while a local write is still pending uses the edited controller.
    if page is None:
        page = profile.mount_page()
        page._overview.bridge.activate("mwb")
    detail = page._stack.currentWidget()
    assert detail.controller.placement_playlist_ref()["items"][0]["url"] == str(profile.media)
    _spin_until(lambda: bool(outcomes))
    assert [result.added_count for result in outcomes] == [1]
    assert [event[0] for event in events] == ["success"]
    _spin_until(lambda: profile.destinations.saved_snapshots(profile.monday)["mwb"].media_count == 1)
    persisted = MeetingTreeStore(profile.store.path).snapshot(snapshot.tree_key)
    assert persisted.media_count == 1

    duplicate, notifications = _route(profile, _open_midweek)
    assert [result.added_count for result in duplicate] == [0]
    assert [event[0] for event in notifications] == ["warning"]


def test_weekly_detail_subscribes_to_pointer_events_until_it_is_detached(profile, monkeypatch):
    _seed(profile, profile.monday)
    page = profile.mount_page()
    page._overview.bridge.activate("mwb")
    detail = page._stack.currentWidget()
    controller = detail.controller
    cursor = Mock()
    monkeypatch.setattr(detail, "_qml_pointer_cursor", cursor)
    shape = Qt.CursorShape.PointingHandCursor.value

    controller.pointerEnter()
    controller.pointerCursorEnter("thumbnail", shape)
    controller.pointerCursorExit("thumbnail")
    controller.pointerExit()

    cursor.enter.assert_called_once_with()
    cursor.enter_shaped.assert_called_once_with("thumbnail", shape)
    cursor.exit_shaped.assert_called_once_with("thumbnail")
    cursor.exit.assert_called_once_with()

    page._discard_detail(f"mwb:{profile.monday.isoformat()}")
    cursor.reset_mock()
    controller.pointerEnter()
    cursor.enter.assert_not_called()


def test_prepared_snapshot_waiting_on_a_local_write_keeps_the_committed_edit(profile):
    baseline = _seed(profile, profile.monday)
    page = profile.mount_page()
    page._overview.bridge.activate("mwb")
    detail = page._stack.currentWidget()

    outcomes, _events = _route(profile, _open_midweek)
    assert not outcomes
    # A preparation update already on its way can reach the Qt thread while
    # the editor's newer local write is still pending.
    prepared = _seed(profile, profile.monday)
    assert prepared.revision > baseline.revision
    applied = []
    profile.destinations.snapshot_applied.connect(applied.append)
    profile.destinations.preparation.tree_changed.emit(
        profile.destinations.week_key(profile.monday), "mwb", prepared,
    )
    assert not applied

    _spin_until(lambda: bool(applied))

    assert [result.added_count for result in outcomes] == [1]
    assert detail.controller.placement_playlist_ref()["items"][0]["url"] == str(profile.media)
    assert applied[-1].media_count == 1


def test_prepared_snapshot_keeps_an_image_framing_edit_before_the_debounce(profile):
    baseline = _seed(profile, profile.monday)
    page = profile.mount_page()
    page._overview.bridge.activate("mwb")
    controller = page._stack.currentWidget().controller
    outcomes, _events = _route(profile, _open_midweek)
    _spin_until(lambda: bool(outcomes))
    [item] = controller.placement_playlist_ref()["items"]

    saved = profile.store.snapshot(baseline.tree_key)
    controller.setImageFraming(item["id"], 2.0, 0.5, 0.5, 4, 4, False)
    expected = controller._find_node(item["id"])["image_framing"].copy()
    prepared = profile.store.save(saved.tree_key, saved.nodes, saved.canonical_hash, overview=saved.overview)
    applied = []
    profile.destinations.snapshot_applied.connect(applied.append)
    profile.destinations.preparation.tree_changed.emit(
        profile.destinations.week_key(profile.monday), "mwb", prepared,
    )

    assert controller._find_node(item["id"]).get("image_framing") == expected
    _spin_until(lambda: bool(applied))
    assert controller._find_node(item["id"])["image_framing"] == expected
    assert MeetingTreeStore(profile.store.path).snapshot(saved.tree_key).nodes[0]["image_framing"] == expected


def test_preparation_carries_debounced_image_framing_to_a_new_issue(profile):
    initial = _seed(profile, profile.monday)
    page = profile.mount_page()
    page._overview.bridge.activate("mwb")
    controller = page._stack.currentWidget().controller
    outcomes, _events = _route(profile, _open_midweek)
    _spin_until(lambda: bool(outcomes))
    [item] = controller.placement_playlist_ref()["items"]

    prep = profile.destinations.preparation
    key = profile.destinations.week_key(profile.monday)
    if prep.state(key, "mwb").refreshing:
        check_generation = int(profile.publications.loads[-1]["generation"])
        profile.publications.context_load_finished.emit(profile.monday.isoformat(), "T", False, check_generation)
    prep.prepare_meeting(key, "mwb", force=True)
    _spin_until(lambda: key not in prep._source_maintenance.pending)
    generation = int(profile.publications.loads[-1]["generation"])
    week = _week_data(generation, with_media=False, source_checksum="new-issue")
    week.monday = profile.monday
    week.mwb_issue = "20260600"
    controller.setImageFraming(item["id"], 2.0, 0.5, 0.5, 4, 4, False)
    expected = controller._find_node(item["id"])["image_framing"].copy()
    applied = []
    profile.destinations.snapshot_applied.connect(applied.append)
    profile.publications.mwb_ready.emit(profile.monday.isoformat(), week)
    profile.publications.context_load_finished.emit(profile.monday.isoformat(), "T", False, generation)

    _spin_until(lambda: bool(applied))
    assert applied[-1].tree_key != initial.tree_key
    assert controller._find_node(item["id"]).get("image_framing") == expected
    persisted = MeetingTreeStore(profile.store.path).snapshot(applied[-1].tree_key)
    assert persisted.nodes[0]["image_framing"] == expected


@pytest.mark.parametrize("retire", ["expire", "language", "profile"])
def test_delayed_preparation_cannot_reopen_a_retired_session(profile, retire):
    monday = selectable_meeting_weeks(profile.clock.today)[0]
    snapshot = _seed(profile, monday)
    _seed(profile, monday, sign=True)
    callbacks = []
    assets = SimpleNamespace(prepare_destination_assets=lambda _assets, done: callbacks.append(done))

    def drive(bridge):
        bridge.showMeetings()
        for _ in selectable_meeting_weeks(profile.clock.today):
            if bridge.weekMonday == monday.isoformat():
                break
            bridge.previousWeek()
        assert bridge.weekMonday == monday.isoformat()
        bridge.chooseMeeting("mwb")

    outcomes, events = _route(profile, drive, assets=assets)
    [controller] = profile.controllers
    assert not outcomes
    if retire == "expire":
        profile.clock.today += timedelta(weeks=1)
    elif retire == "language":
        profile.clock.context = JWMediaLanguageContext("T", "T", True)
        profile.destinations.update_language("T")
    else:
        profile.destinations.shutdown()
    [complete] = callbacks
    complete(PreparedMediaBatch((
        PreparedMediaSource("clip", ({"url": str(profile.media), "title": "Clip"},)),
    )))

    assert outcomes == [MediaDestinationOutcome(0, destination_accepted=False)]
    assert [event[0] for event in events] == ["error"]
    assert profile.controllers == [controller]
    assert profile.store.snapshot(snapshot.tree_key).media_count == 0


def test_cancelled_publication_selector_releases_the_headless_tree(profile):
    _seed(profile, profile.monday)
    outcomes, events = _route(profile, _open_midweek, media=_publication_request())
    profile.selector.select.assert_called_once()
    assert not outcomes and not events
    [controller] = profile.controllers

    def released():
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        return not isValid(controller)

    _spin_until(released)


def test_returning_from_detail_keeps_an_active_destination_session(profile):
    _seed(profile, profile.monday)
    page = profile.mount_page()
    page._overview.bridge.activate("mwb")
    callbacks = []
    assets = SimpleNamespace(prepare_destination_assets=lambda _assets, done: callbacks.append(done))
    outcomes, _events = _route(profile, _open_midweek, assets=assets)

    page._stack.currentWidget().back_requested.emit()
    _spin_until(lambda: not page._details)
    [complete] = callbacks
    complete(PreparedMediaBatch((
        PreparedMediaSource("clip", ({"url": str(profile.media), "title": "Clip"},)),
    )))

    _spin_until(lambda: bool(outcomes))
    assert outcomes[0].added_count == 1
    assert page._stack.currentWidget() is page._overview


def test_switching_language_back_allows_a_new_session_immediately(profile):
    _seed(profile, profile.monday)
    first = profile.destinations.open_destination_session(profile.monday, "mwb")
    assert first is not None
    original = profile.clock.context
    profile.clock.context = JWMediaLanguageContext("T", "T", True)
    profile.destinations.update_language("T")
    profile.clock.context = original
    profile.destinations.update_language("T")

    assert first.is_closed
    second = profile.destinations.open_destination_session(profile.monday, "mwb")
    assert second is not None and not second.is_closed
    second.close()


def test_profile_shutdown_persists_a_debounced_detail_edit(profile):
    snapshot = _seed(profile, profile.monday)
    page = profile.mount_page()
    page._overview.bridge.activate("mwb")
    controller = page._stack.currentWidget().controller
    outcomes, _events = _route(profile, _open_midweek)
    _spin_until(lambda: bool(outcomes))
    [item] = controller.placement_playlist_ref()["items"]

    controller.setImageFraming(item["id"], 2.0, 0.5, 0.5, 4, 4, False)
    profile.destinations.close()
    page.cleanup()
    profile.destinations.shutdown()

    assert profile.runtime.shutdown() == ()
    persisted = MeetingTreeStore(profile.store.path).snapshot(snapshot.tree_key)
    assert persisted.nodes[0]["image_framing"]


def test_selected_publication_is_acknowledged_only_when_its_items_are_durable(profile):
    _seed(profile, profile.monday)

    def select(_paths, **selector):
        results = []
        selector["insert"]([{"url": str(profile.media), "title": "Clip"}], "root", 0, results.append)
        assert not results
        _spin_until(lambda: bool(results))
        assert results[0].added_count == 1

    profile.selector.select.side_effect = select
    outcomes, _events = _route(profile, _open_midweek, media=_publication_request())
    assert [outcome.added_count for outcome in outcomes] == [1]

    def select_current_media_again(_paths, **selector):
        results = []
        selector["insert"]([{"url": str(profile.media), "title": "Clip"}], "root", 0, results.append)
        assert results[0].target_valid and results[0].added_count == 0

    profile.selector.select.side_effect = select_current_media_again
    outcomes, _events = _route(profile, _open_midweek, media=_publication_request())
    assert not outcomes


def test_failed_insert_can_be_retried_without_a_phantom_duplicate(profile, monkeypatch):
    snapshot = _seed(profile, profile.monday)
    failures = []
    releases = []
    storage_notifications = _NotificationsStub()

    def report_failure(key, error):
        failures.append(key)
        notify_meeting_tree_save_failed(storage_notifications, key, error)

    profile.destinations.save_failed.connect(report_failure)

    def fail(*_args, **_kwargs):
        raise OSError("Test storage failure")

    with monkeypatch.context() as patch:
        patch.setattr(profile.store, "save", fail)
        outcomes, events = _route(profile, _open_midweek, hold_sources=lambda: releases.append)
        assert not releases
        _spin_until(lambda: bool(releases))
        assert failures == [snapshot.tree_key]
        assert outcomes == [MediaDestinationOutcome(0, destination_accepted=False)]
        assert not events
        assert [event[0] for event in storage_notifications.events] == ["error"]
        assert releases == [()]
        assert profile.media.is_file()
        assert MeetingTreeStore(profile.store.path).snapshot(snapshot.tree_key).media_count == 0

    retried, _events = _route(profile, _open_midweek)
    _spin_until(lambda: bool(retried))
    assert retried[0].added_count == 1


def test_failed_coalesced_write_rolls_back_only_the_destination_insert(profile, tmp_path, monkeypatch):
    snapshot = _seed(profile, profile.monday)
    page = profile.mount_page()
    page._overview.bridge.activate("mwb")
    controller = page._stack.currentWidget().controller
    ordinary_media = tmp_path / "other.png"
    image = QImage(4, 4, QImage.Format.Format_RGB32)
    image.fill(QColor("red"))
    assert image.save(str(ordinary_media))
    persist = profile.store.save
    attempts = []

    def fail_once(*args, **kwargs):
        attempts.append(True)
        if len(attempts) == 1:
            raise OSError("Test storage failure")
        return persist(*args, **kwargs)

    monkeypatch.setattr(profile.store, "save", fail_once)
    outcomes, _events = _route(profile, _open_midweek)
    controller.add_files([str(ordinary_media)])
    _spin_until(lambda: bool(outcomes))
    assert outcomes == [MediaDestinationOutcome(0, destination_accepted=False)]
    assert [item["url"] for item in controller.placement_playlist_ref()["items"]] == [str(ordinary_media)]
    _spin_until(lambda: profile.store.snapshot(snapshot.tree_key).media_count == 1)


def _seed_linked_meeting(profile, tmp_path):
    linked_root = tmp_path / "linked"
    folder = linked_root / f"{profile.monday} MW"
    folder.mkdir(parents=True)
    key = make_meeting_tree_key("mwb", profile.monday, "T", "20260500")
    record = profile.sync.save_tree(
        folder, MeetingSyncIdentity(key, "mwb", profile.monday, "baseline"),
        nodes=[], deleted_source_keys=set(), linked_folder_files={}, meeting_folder_imports={},
        enable=True,
    )
    _seed(profile, profile.monday, linked_sync={
        "enabled": True, "folder": str(folder), "snapshot": record.snapshot.to_dict(),
    })
    profile.destinations.set_watched_folder(str(linked_root))
    return folder


def test_linked_insertion_waits_for_commit_before_releasing_the_headless_tree(
    profile, tmp_path, monkeypatch, request,
):
    folder = _seed_linked_meeting(profile, tmp_path)
    release = Event()
    entered = Event()
    releases = []
    request.addfinalizer(release.set)
    materialize = profile.sync.materialize_tree_files

    def deferred_copy(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return materialize(*args, **kwargs)

    monkeypatch.setattr(profile.sync, "materialize_tree_files", deferred_copy)
    outcomes, events = _route(profile, _open_midweek, hold_sources=lambda: releases.append)
    try:
        _spin_until(entered.is_set)
        assert not outcomes and not events and not releases
    finally:
        release.set()
    _spin_until(lambda: bool(outcomes))
    assert [result.added_count for result in outcomes] == [1]
    [retained] = releases
    [path] = retained
    assert Path(path).is_relative_to(folder)
    assert Path(path).is_file()
    _spin_until(lambda: profile.destinations.saved_snapshots(profile.monday)["mwb"].media_count == 1)


def test_headless_sync_failure_can_warn_and_retry(profile, tmp_path, monkeypatch):
    _seed_linked_meeting(profile, tmp_path)
    session = profile.destinations.open_destination_session(profile.monday, "mwb")
    assert session is not None
    publish_attempts = []
    published = Event()
    warning_parents = []
    save_tree = profile.sync.save_tree

    def fail_once(*args, **kwargs):
        if kwargs.get("stage_only"):
            return save_tree(*args, **kwargs)
        publish_attempts.append(None)
        if len(publish_attempts) == 1:
            raise OSError("Test manifest failure")
        record = save_tree(*args, **kwargs)
        published.set()
        return record

    def retry_from_warning(dialog):
        warning_parents.append(dialog.parentWidget())
        return QMessageBox.StandardButton.Retry

    monkeypatch.setattr(profile.sync, "save_tree", fail_once)
    monkeypatch.setattr(QMessageBox, "exec", retry_from_warning)

    outcomes, _events = _route(profile, _open_midweek)
    _spin_until(lambda: bool(outcomes))
    assert outcomes[0].added_count == 1
    _spin_until(published.is_set)
    assert warning_parents == [profile.owner]
    session.close()


@pytest.mark.parametrize("clear_link", [False, True], ids=["linked", "unlinked-while-saving"])
def test_linked_insertion_does_not_acknowledge_an_uncertain_journal(
    profile, tmp_path, monkeypatch, clear_link,
):
    _seed_linked_meeting(profile, tmp_path)
    save_tree = profile.sync.save_tree
    attempted = Event()
    releases = []

    def stage(*args, **kwargs):
        if kwargs.get("stage_only"):
            record = save_tree(*args, **kwargs)
            return replace(record, snapshot=replace(record.snapshot, durability_pending=True))
        raise MeetingSyncPending("Test journal is still unavailable")

    def fail_snapshot(*_args, **_kwargs):
        attempted.set()
        raise OSError("Test storage failure")

    monkeypatch.setattr(profile.sync, "save_tree", stage)
    monkeypatch.setattr(profile.store, "save", fail_snapshot)

    def clear_root_after_commit(operation_id, _state):
        if clear_link and operation_id.startswith("meeting-copy:"):
            profile.destinations.set_watched_folder("")

    profile.runtime.operations.operationFinished.connect(clear_root_after_commit)
    outcomes, _events = _route(profile, _open_midweek, hold_sources=lambda: releases.append)
    _spin_until(attempted.is_set)
    _spin_until(lambda: bool(outcomes))

    assert outcomes == [MediaDestinationOutcome(0, destination_accepted=False)]
    assert releases == [(str(profile.media),)]


def test_profile_shutdown_retires_linked_files_waiting_for_a_commit(
    profile, tmp_path, monkeypatch, request,
):
    _seed_linked_meeting(profile, tmp_path)
    materialize = profile.sync.materialize_tree_files
    files = []
    entered = Event()
    release = Event()
    request.addfinalizer(release.set)

    def capture_copy(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        result = materialize(*args, **kwargs)
        files.extend(copy.destination for copy in kwargs["created_files_out"])
        return result

    monkeypatch.setattr(profile.sync, "materialize_tree_files", capture_copy)
    outcomes, _events = _route(profile, _open_midweek)
    # Join the worker without dispatching its queued commit to the Qt thread.
    _spin_until(entered.is_set)
    [worker] = [
        thread for operation_id, thread in profile.runtime.operations._threads.items()
        if operation_id.startswith("meeting-copy:")
    ]
    release.set()
    assert worker.wait(5_000)
    [copied] = files
    assert copied.is_file()

    profile.destinations.shutdown()
    assert profile.runtime.shutdown() == ()

    assert outcomes == [MediaDestinationOutcome(0, destination_accepted=False)]
    assert not copied.exists()
