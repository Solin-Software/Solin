from __future__ import annotations

from dataclasses import replace
from datetime import date
from pathlib import Path
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import solin.widgets.meetings.widget as meetings_widget_module
from solin.core.jw.language_context import JWMediaLanguageContext
from solin.core.meetings.destinations import MeetingDestinationService
from solin.core.meetings.meeting_weeks import current_monday
from solin.core.meetings.models import MemorialData, WeekData
from solin.core.media.cache import MediaCacheManager
from solin.core.meetings.content_policy import MeetingContentPolicy
from solin.core.meetings.preparation import (
    MeetingPreparationKey,
    MeetingPreparationPhase,
    MeetingPreparationPriority,
    MeetingPreparationState,
    MeetingPreparationService,
)
from solin.core.meetings.publications import JwpubService
from solin.core.meetings.jwpub_cache import JwpubChecksumStore
from solin.core.meetings.tree_store import (
    MeetingTreeOverview,
    MeetingTreeSnapshot,
    MeetingTreeStore,
)
from solin.core.ingest.sync.journal import ReplicaSnapshot
from solin.widgets.meetings.tree_controller import MeetingTreeController
from solin.widgets.meetings.widget import MeetingsWidget
from tests._qt import dispose_widget


class _Signal:
    def __init__(self) -> None:
        self.calls = 0

    def emit(self, *args) -> None:
        self.calls += 1


def _snapshot(
    pub_type: str = "mwb",
    *,
    title: str = "Saved meeting",
) -> MeetingTreeSnapshot:
    monday = date(2026, 5, 25)
    return MeetingTreeSnapshot(
        tree_key=f"{pub_type}:2026-05-25:T:20260500",
        pub_type=pub_type,
        monday=monday,
        language="T",
        issue="20260500",
        nodes=[{"id": "media", "type": "media", "children": []}],
        canonical_hash="hash",
        deleted_source_keys=set(),
        linked_folder_files={},
        meeting_folder_imports={},
        overview=MeetingTreeOverview(title=title, media_count=1),
    )


@pytest.fixture
def overview_widget(request):
    def create(preparation=None, *, snapshots=None, destinations=None, memorial=None):
        monday = date(2026, 5, 25)
        if destinations is None:
            destinations = Mock(
                preparation=preparation,
                media_context=JWMediaLanguageContext("T", "T", False),
            )
            destinations.saved_snapshots.return_value = snapshots or {}
            destinations.week_key.side_effect = lambda day: MeetingPreparationKey(day, "T")
        if memorial is None:
            memorial = Mock()
            memorial.is_memorial_week.return_value = False
        widget = MeetingsWidget(
            ui_locale=lambda: "en",
            playback_protection=None,
            document_conversion_service=Mock(),
            cache_manager=Mock(),
            jw_catalog_service_factory=Mock(),
            jw_catalog_thumbnail_session_factory=Mock(),
            jw_songs_store=Mock(),
            media_settings=SimpleNamespace(meetings_auto_download=lambda: False),
            destinations=destinations,
            controller_factory=Mock(),
            memorial_service_factory=lambda _parent: memorial,
        )
        request.addfinalizer(lambda: dispose_widget(widget))
        request.addfinalizer(widget.cleanup)
        widget._monday = monday
        return widget

    return create


def _cards(widget):
    model = widget._overview.bridge.cards
    roles = {bytes(name).decode(): role for role, name in model.roleNames().items()}
    rows = []
    for row in range(model.rowCount()):
        index = model.index(row, 0)
        rows.append({name: model.data(index, role) for name, role in roles.items()})
    return {row["kind"]: row for row in rows}


def _destination_service(preparation, publication, *, parent):
    return MeetingDestinationService(
        preparation,
        publication,
        create_controller=lambda *_args: pytest.fail("Unexpected controller creation"),
        language_context=lambda: JWMediaLanguageContext("T", "T", False),
        auto_download=lambda: False,
        watched_folder="",
        today=lambda: date(2026, 5, 25),
        parent=parent,
    )


def _preparation(*, week_data: WeekData | None = None) -> Mock:
    return Mock(
        policy=MeetingContentPolicy(),
        week_data=lambda _key: week_data,
        state=lambda _key, _pub_type: MeetingPreparationState(MeetingPreparationPhase.LOADING),
    )


@pytest.mark.parametrize("pub_type", ["mwb", "wt"])
@pytest.mark.parametrize(
    "phase,error,source_status,card_state",
    [
        (MeetingPreparationPhase.IDLE, "", "", "download"),
        (MeetingPreparationPhase.ERROR, "Download failed", "", "error"),
        (MeetingPreparationPhase.IDLE, "", "not_found", "unavailable"),
    ],
)
def test_absent_meeting_card_prepares_only_the_selected_publication(
    overview_widget, pub_type, phase, error, source_status, card_state,
):
    preparation = _preparation()
    preparation.state = lambda *_: MeetingPreparationState(
        phase, error=error, source_status=source_status,
    )
    preparation.prepare_meeting = Mock()
    widget = overview_widget(preparation)
    widget._refresh_overview_cards(widget._monday)

    assert _cards(widget)[pub_type]["cardState"] == card_state
    preparation.prepare_meeting.assert_not_called()
    widget._overview.bridge.activate(pub_type)

    preparation.prepare_meeting.assert_called_once_with(
        MeetingPreparationKey(widget._monday, "T"), pub_type,
        force=bool(error or source_status == "not_found"),
    )


def test_overview_uses_saved_tree_when_week_data_is_not_loaded(overview_widget) -> None:
    snapshot = _snapshot()
    widget = overview_widget(_preparation(), snapshots={"mwb": snapshot})

    widget._refresh_overview_cards(snapshot.monday)

    cards = _cards(widget)
    assert set(cards) == {"mwb", "wt"}
    assert cards["mwb"]["cardState"] == "ready"
    assert cards["mwb"]["title"] == snapshot.overview.title
    assert cards["mwb"]["actionText"]
    assert cards["wt"]["cardState"] == "loading"
    assert cards["wt"]["progress"] == -1


def test_saved_meeting_without_metadata_retains_a_title_and_an_action(overview_widget) -> None:
    snapshot = _snapshot(title="")
    widget = overview_widget(_preparation(), snapshots={"mwb": snapshot})

    widget._refresh_overview_cards(snapshot.monday)

    card = _cards(widget)["mwb"]
    assert card["cardState"] == "ready"
    assert card["title"].strip()
    assert card["actionText"]
    assert not card["coverSource"]


@pytest.mark.parametrize("auto_update", [False, True])
def test_incomplete_base_reuses_manual_update_action_without_claiming_remote_change(
    overview_widget, auto_update,
):
    snapshot = replace(_snapshot(), canonical_hash="")
    state = MeetingPreparationState(MeetingPreparationPhase.AVAILABLE, snapshot=snapshot)
    preparation = _preparation()
    preparation.policy = MeetingContentPolicy(auto_update=auto_update)
    preparation.state = lambda *_: state
    widget = overview_widget(preparation, snapshots={"mwb": snapshot})

    widget._refresh_overview_cards(snapshot.monday)

    card = _cards(widget)["mwb"]
    assert card["cardState"] == "ready"
    assert card["canUpdate"] is (not auto_update)
    assert not state.update_available


@pytest.mark.parametrize("auto_update", [False, True])
def test_unrecoverable_image_update_action_respects_policy_without_claiming_remote_change(
    overview_widget, auto_update,
):
    snapshot = _snapshot()
    state = MeetingPreparationState(
        MeetingPreparationPhase.AVAILABLE, repair_required=True, repair_requires_update=True,
    )
    preparation = _preparation()
    preparation.policy = MeetingContentPolicy(auto_update=auto_update, auto_recover_images=False)
    preparation.state = lambda *_: state
    memorial = Mock(
        content_policy=preparation.policy,
        update_available=False,
        repair_required=True,
        repair_requires_update=True,
    )
    memorial.is_memorial_week.return_value = True
    memorial.get_data.return_value = MemorialData(
        status="ready", memorial_week=snapshot.monday, memorial_date=snapshot.monday,
    )
    widget = overview_widget(preparation, snapshots={"mwb": snapshot}, memorial=memorial)

    widget._refresh_overview_cards(snapshot.monday)

    cards = _cards(widget)
    for kind in ("mwb", "memorial"):
        assert cards[kind]["cardState"] == "ready"
        assert cards[kind]["canUpdate"] is (not auto_update)
        assert cards[kind]["canRepair"]
    assert not state.update_available
    assert not memorial.update_available


def test_saved_tree_prevents_progress_and_error_from_replacing_card(overview_widget) -> None:
    snapshot = _snapshot()
    preparation = _preparation()
    preparation.state = lambda _key, pub_type: MeetingPreparationState(
        MeetingPreparationPhase.LOADING if pub_type == "wt" else MeetingPreparationPhase.ERROR,
        error="" if pub_type == "wt" else "No URL",
    )
    widget = overview_widget(preparation, snapshots={"mwb": snapshot})
    widget._shell_ready = True
    widget._refresh_overview_cards(snapshot.monday)
    key = MeetingPreparationKey(snapshot.monday, "T")

    widget._on_preparation_progress(key, "wt", 17)
    widget._on_preparation_progress(key, "mwb", 42)
    assert _cards(widget)["wt"]["progress"] == 17
    assert _cards(widget)["mwb"]["progress"] == -1
    widget._on_preparation_error(key, "mwb", "No URL")

    card = _cards(widget)["mwb"]
    assert card["cardState"] == "ready"
    assert card["progress"] == -1
    assert card["title"] == snapshot.overview.title


def test_open_detail_uses_saved_snapshot_without_week_data() -> None:
    monday = date(2026, 5, 25)
    snapshot = _snapshot("mwb")
    captured = {}

    def show_detail(pub_type, wd, saved_snapshot):
        captured["pub_type"] = pub_type
        captured["wd"] = wd
        captured["saved_snapshot"] = saved_snapshot
        widget._details[f"{pub_type}:{wd.monday.isoformat()}"] = "detail"

    widget = SimpleNamespace(
        _monday=monday,
        _cache={},
        _details={},
        _saved_snapshot_for=lambda _pub_type, _monday: snapshot,
        _preparation=_preparation(),
        _preparation_key=lambda monday_arg: MeetingPreparationKey(monday_arg, "T"),
        _show_study_detail=show_detail,
        _stack=SimpleNamespace(
            setCurrentWidget=lambda detail: captured.setdefault("current", detail)
        ),
    )

    MeetingsWidget._open_detail(widget, "mwb")

    assert captured["pub_type"] == "mwb"
    assert captured["wd"].monday == monday
    assert captured["saved_snapshot"] is snapshot
    assert captured["current"] == "detail"


def test_ready_week_data_still_opens_the_persisted_snapshot() -> None:
    monday = date(2026, 5, 25)
    snapshot = _snapshot("mwb")
    wd = WeekData(monday=monday, mwb_status="ready")
    captured = {}

    def show_detail(pub_type, detail_wd, saved_snapshot):
        captured["saved_snapshot"] = saved_snapshot
        widget._details[f"{pub_type}:{detail_wd.monday.isoformat()}"] = "detail"

    widget = SimpleNamespace(
        _monday=monday,
        _cache={monday.isoformat(): wd},
        _details={},
        _saved_snapshot_for=lambda _pub_type, _monday: snapshot,
        _preparation=_preparation(week_data=wd),
        _preparation_key=lambda monday_arg: MeetingPreparationKey(monday_arg, "T"),
        _show_study_detail=show_detail,
        _stack=SimpleNamespace(setCurrentWidget=lambda _detail: None),
    )

    MeetingsWidget._open_detail(widget, "mwb")

    assert captured["saved_snapshot"] is snapshot


def test_controller_load_saved_tree_uses_snapshot_nodes_without_saving_canonical() -> None:
    controller = SimpleNamespace(
        _refresh_sync_availability=lambda: None,
        _request_sync_refresh=lambda: None,
        _start_media_requests=lambda: None,
        _meeting_folder_pending_sources=set(),
        chromeChanged=_Signal(),
        syncStateChanged=_Signal(),
        stateChanged=_Signal(),
    )
    snapshot = _snapshot("wt")

    MeetingTreeController.load_saved_tree(controller, snapshot)

    assert controller._tree_key == snapshot.tree_key
    assert controller._nodes == snapshot.nodes
    assert controller._overview == snapshot.overview
    assert controller.chromeChanged.calls == 1
    assert controller.syncStateChanged.calls == 1
    assert controller.stateChanged.calls == 1


def test_saved_sync_binding_survives_restart_without_cloud_folder(tmp_path) -> None:
    from solin.core.ingest.sync.journal import ReplicaSnapshot

    binding = {
        "folder": str(tmp_path / "missing-cloud" / "2026-05-25 MW"),
        "enabled": True,
        "snapshot": ReplicaSnapshot().to_dict(),
    }
    store_path = tmp_path / "meetings.json"
    writer = MeetingTreeStore(store_path)
    writer.save("mwb:2026-05-25:T:20260500", _snapshot().nodes, "hash", linked_sync=binding)
    snapshot = MeetingTreeStore(store_path).snapshot("mwb:2026-05-25:T:20260500")
    controller = SimpleNamespace(
        _refresh_sync_availability=lambda: None,
        _request_sync_refresh=lambda: None,
        _start_media_requests=lambda: None,
        _meeting_folder_pending_sources=set(),
        chromeChanged=_Signal(),
        syncStateChanged=_Signal(),
        stateChanged=_Signal(),
    )
    MeetingTreeController.load_saved_tree(controller, snapshot)
    assert controller._sync_enabled
    assert controller._sync_folder == binding["folder"]
    assert controller._sync_snapshot == ReplicaSnapshot()
    # Metadata enrichment must not silently discard the linkage.
    writer.save(snapshot.tree_key, snapshot.nodes, "new hash")
    assert MeetingTreeStore(store_path).snapshot(snapshot.tree_key).linked_sync == binding


def test_restarted_meeting_accepts_offline_edit_before_cloud_returns(tmp_path) -> None:
    from solin.core.meetings.linked_folder_sync import MeetingLinkedFolderSync, MeetingSyncIdentity

    folder = tmp_path / "cloud" / "2026-05-25 MW"
    folder.mkdir(parents=True)
    identity = MeetingSyncIdentity("mwb:2026-05-25:T:20260500", "mwb", date(2026, 5, 25))
    args = dict(deleted_source_keys=set(), linked_folder_files={}, meeting_folder_imports={})
    original = MeetingLinkedFolderSync(lambda _: 0)
    initial = original.save_tree(
        folder,
        identity,
        nodes=_snapshot().nodes,
        enable=True,
        **args,
    )
    store_path = tmp_path / "meetings.json"
    MeetingTreeStore(store_path).save(
        identity.tree_key,
        initial.nodes,
        "hash",
        linked_sync={
            "folder": str(folder),
            "enabled": True,
            "snapshot": initial.snapshot.to_dict(),
        },
    )
    original.save_tree(
        folder,
        identity,
        nodes=[
            *initial.nodes,
            {"id": "queued-before-crash", "type": "media", "children": []},
        ],
        base_snapshot=initial.snapshot,
        stage_only=True,
        **args,
    )
    parked = tmp_path / "offline-folder"
    assert folder.resolve().is_relative_to(tmp_path.resolve())
    assert parked.resolve().is_relative_to(tmp_path.resolve())
    folder.rename(parked)
    controller = SimpleNamespace(
        _refresh_sync_availability=lambda: None,
        _request_sync_refresh=lambda: None,
        _start_media_requests=lambda: None,
        _meeting_folder_pending_sources=set(),
        chromeChanged=_Signal(),
        syncStateChanged=_Signal(),
        stateChanged=_Signal(),
    )
    MeetingTreeController.load_saved_tree(
        controller, MeetingTreeStore(store_path).snapshot(identity.tree_key)
    )
    assert controller._sync_enabled
    restarted = MeetingLinkedFolderSync(lambda _: 0)
    recovered = restarted.resume_local_tree(folder, identity, controller._sync_snapshot)
    assert {node["id"] for node in recovered.nodes} == {"media", "queued-before-crash"}
    controller._nodes = recovered.nodes
    controller._sync_snapshot = recovered.snapshot
    controller._nodes[0]["title"] = "Edited offline after restart"
    staged = restarted.save_tree(
        folder,
        identity,
        nodes=controller._nodes,
        base_snapshot=controller._sync_snapshot,
        stage_only=True,
        **args,
    )
    assert staged.pending_count
    parked.rename(folder)
    loaded = restarted.load_tree(str(folder.parent), identity)
    assert loaded.nodes[0]["title"] == "Edited offline after restart"
    assert not loaded.pending_count


def test_controller_can_defer_media_enrichment_until_detail_is_visible() -> None:
    enrichment_calls: list[str] = []
    controller = SimpleNamespace(
        _refresh_sync_availability=lambda: None,
        _request_sync_refresh=lambda: None,
        _start_media_requests=lambda: enrichment_calls.append("started"),
        _meeting_folder_pending_sources=set(),
        chromeChanged=_Signal(),
        syncStateChanged=_Signal(),
        stateChanged=_Signal(),
    )

    MeetingTreeController.load_saved_tree(
        controller,
        _snapshot("wt"),
        start_media_requests=False,
    )

    assert enrichment_calls == []

    MeetingTreeController.start_media_enrichment(controller)

    assert enrichment_calls == ["started"]


def test_controller_flushes_pending_framing_and_reloads_latest_revision(tmp_path) -> None:
    store = MeetingTreeStore(tmp_path / "meeting_trees.json")
    incoming = store.save(
        "mwb:2026-05-25:T:20260500",
        [
            {
                "id": "image",
                "type": "media",
                "children": [],
                "image_framing": {"scale": 1.0},
            }
        ],
        "hash",
        overview=MeetingTreeOverview(title="Meeting", media_count=1),
    )
    timer = SimpleNamespace(stopped=False)
    timer.stop = lambda: setattr(timer, "stopped", True)
    controller = SimpleNamespace(
        _store=store,
        _nodes=[
            {
                "id": "image",
                "type": "media",
                "children": [],
                "image_framing": {"scale": 1.4},
            }
        ],
        _tree_key=incoming.tree_key,
        _canonical_hash=incoming.canonical_hash,
        _deleted_source_keys=set(),
        _linked_folder_files={},
        _meeting_folder_imports={},
        _overview=incoming.overview,
        _image_framing_save_pending=True,
        _image_framing_save_timer=timer,
        _refresh_sync_availability=lambda: None,
        _request_sync_refresh=lambda: None,
        _start_media_requests=lambda: None,
        _meeting_folder_pending_sources=set(),
        chromeChanged=_Signal(),
        syncStateChanged=_Signal(),
        stateChanged=_Signal(),
    )

    def save_pending_framing() -> bool:
        controller._image_framing_save_pending = False
        store.save(
            controller._tree_key,
            controller._nodes,
            controller._canonical_hash,
            controller._deleted_source_keys,
            controller._linked_folder_files,
            controller._meeting_folder_imports,
            controller._overview,
        )
        return True

    controller._save = save_pending_framing

    loaded = MeetingTreeController.load_saved_tree(controller, incoming)

    assert loaded is not None
    assert loaded.revision == 2
    assert controller._nodes[0]["image_framing"] == {"scale": 1.4}
    assert timer.stopped is True


@pytest.mark.parametrize("pending_framing", [False, True])
def test_recovered_image_binding_survives_pending_operator_save(tmp_path, pending_framing):
    image = tmp_path / "official.jpg"
    image.write_bytes(b"official image")
    canonical = {
        "id": "image",
        "type": "media",
        "media_type": "image",
        "meeting_generated": True,
        "meeting_source_key": "media:mwb:image",
        "children": [],
        "media_ref": {"mime_type": "image/jpeg", "file_path": str(image)},
    }
    detached = {
        **canonical,
        "image_framing": {"scale": 1.4},
        "media_ref": {"mime_type": "image/jpeg", "file_path": ""},
    }
    store = MeetingTreeStore(tmp_path / "meeting_trees.json")
    incoming = store.save(
        "mwb:2026-05-25:T:20260500",
        [canonical],
        "baseline",
        canonical_nodes=[canonical],
        source_checksum="applied",
    )
    controller = SimpleNamespace(
        _store=store,
        _nodes=[detached],
        _tree_key=incoming.tree_key,
        _image_framing_save_pending=pending_framing,
        _image_framing_save_timer=SimpleNamespace(stop=lambda: None),
        _refresh_sync_availability=lambda: None,
        _request_sync_refresh=lambda: None,
        _start_media_requests=lambda: None,
        _meeting_folder_pending_sources=set(),
        chromeChanged=_Signal(),
        syncStateChanged=_Signal(),
        stateChanged=_Signal(),
    )

    def save_pending_edit():
        controller._image_framing_save_pending = False
        store.save(incoming.tree_key, controller._nodes, "baseline")
        return True

    controller._save = save_pending_edit
    loaded = MeetingTreeController.load_saved_tree(controller, incoming)

    assert loaded is not None
    assert loaded.nodes[0]["media_ref"]["file_path"] == str(image)
    assert loaded.source_checksum == "applied"
    if pending_framing:
        assert loaded.nodes[0]["image_framing"] == {"scale": 1.4}


@pytest.mark.parametrize("auto_recover", [False, True])
@pytest.mark.parametrize("second_missing", [False, True])
@pytest.mark.parametrize("pending_framing", [False, True])
def test_canonical_recovery_delivers_already_repaired_snapshot_to_open_view(
    tmp_path, monkeypatch, auto_recover, second_missing, pending_framing
):
    from tests.unit.test_meeting_preparation import _spin_until

    image = tmp_path / "official.jpg"
    image.write_bytes(b"official image")
    canonical = {
        "id": "image",
        "type": "media",
        "media_type": "image",
        "meeting_generated": True,
        "meeting_source_key": "media:mwb:image",
        "children": [],
        "media_ref": {"mime_type": "image/jpeg", "file_path": str(image)},
    }
    canonical_nodes = [canonical]
    if second_missing:
        canonical_nodes.append(
            {
                **canonical,
                "id": "other-image",
                "meeting_source_key": "media:mwb:other-image",
                "media_ref": {
                    "mime_type": "image/jpeg",
                    "file_path": str(tmp_path / "missing.jpg"),
                },
            }
        )
    store = MeetingTreeStore(tmp_path / "meeting_trees.json")
    prepared = store.save(
        "mwb:2026-05-25:T:20260500", canonical_nodes, "baseline", canonical_nodes=canonical_nodes
    )
    # The local snapshot writer has persisted the healed binding while the view
    # still holds the detached source from before that write completed.
    stored = store.save(prepared.tree_key, prepared.nodes, prepared.canonical_hash)
    controller = SimpleNamespace(
        _store=store,
        _tree_key=prepared.tree_key,
        _nodes=[{**canonical, "media_ref": {"mime_type": "image/jpeg", "file_path": ""}}],
        _image_framing_save_pending=pending_framing,
        _image_framing_save_timer=SimpleNamespace(stop=lambda: None),
        _refresh_sync_availability=lambda: None,
        _request_sync_refresh=lambda: None,
        _start_media_requests=lambda: None,
        _meeting_folder_pending_sources=set(),
        chromeChanged=_Signal(),
        syncStateChanged=_Signal(),
        stateChanged=_Signal(),
    )
    controller._nodes[0]["image_framing"] = {"scale": 1.4}

    def save_pending_edit():
        controller._image_framing_save_pending = False
        store.save(prepared.tree_key, controller._nodes, prepared.canonical_hash)
        return True

    controller._save = save_pending_edit
    publication = JwpubService(tmp_path / "jwpub", JwpubChecksumStore(tmp_path / "checksums.json"))
    loads = []
    monkeypatch.setattr(publication, "load_week", lambda *_args, **_kwargs: loads.append(True))
    service = MeetingPreparationService(
        publication,
        store,
        MediaCacheManager(tmp_path / "media", downloader_factory=lambda *_: pytest.fail("Unexpected AV download")),
        content_policy=MeetingContentPolicy(auto_recover_images=auto_recover),
    )
    service._today = lambda: prepared.monday
    delivered = []

    def reload_view(_key, _pub_type, snapshot):
        delivered.append(snapshot)
        MeetingTreeController.load_saved_tree(controller, snapshot)

    service.tree_changed.connect(reload_view)
    try:
        service.recover_missing_canonical_media(
            MeetingPreparationKey(prepared.monday, "T"), "mwb", ""
        )
        service._flush_canonical_media_recoveries()
        _spin_until(lambda: bool(delivered))
        _spin_until(lambda: bool(loads) or not service._source_maintenance.pending)

        assert controller._nodes[0]["media_ref"]["file_path"] == str(image)
        assert delivered[-1].revision == stored.revision
        current = store.snapshot(prepared.tree_key)
        assert current.revision == stored.revision + int(pending_framing)
        if pending_framing:
            assert controller._nodes[0]["image_framing"] == {"scale": 1.4}
            assert current.nodes[0]["image_framing"] == {"scale": 1.4}
        assert len(loads) == int(second_missing and auto_recover)
        assert (
            service.state(MeetingPreparationKey(prepared.monday, "T"), "mwb").repair_required
            is second_missing
        )
    finally:
        service.shutdown(wait_ms=1000)


def test_maintenance_reassesses_images_after_controller_flushes_pending_framing(
    monkeypatch, tmp_path
):
    from tests.unit.test_meeting_preparation import _service, _spin_until
    from solin.core.meetings.content_policy import MeetingContentOperation
    from solin.core.meetings.tree_types import clone_nodes

    service, publication, store, cache = _service(monkeypatch, tmp_path)
    service._policy = MeetingContentPolicy(auto_update=False, auto_recover_images=False)
    key = MeetingPreparationKey(date(2026, 5, 25), "T")
    restored, missing = tmp_path / "restored.jpg", tmp_path / "missing.jpg"
    canonical = [
        {"id": name, "type": "media", "children": [], "meeting_generated": True,
         "meeting_source_key": f"media:{name}",
         "media_ref": {"mime_type": "image/jpeg", "file_path": str(path)}}
        for name, path in (("restored", restored), ("missing", missing))
    ]
    visible = clone_nodes(canonical)
    visible[0]["media_ref"]["file_path"] = ""
    original = store.save(
        "mwb:2026-05-25:T:20260500", visible, "baseline",
        canonical_nodes=canonical, source_checksum="applied",
    )
    restored.write_bytes(b"available after the saved view was loaded")
    controller = SimpleNamespace(
        _store=store,
        _tree_key=original.tree_key,
        _nodes=clone_nodes(visible),
        _image_framing_save_pending=True,
        _image_framing_save_timer=SimpleNamespace(stop=lambda: None),
        _refresh_sync_availability=lambda: None,
        _request_sync_refresh=lambda: None,
        _start_media_requests=lambda: None,
        _meeting_folder_pending_sources=set(),
        chromeChanged=_Signal(), syncStateChanged=_Signal(), stateChanged=_Signal(),
    )
    controller._nodes[0]["image_framing"] = {"scale": 1.4}

    def save_pending_edit():
        controller._image_framing_save_pending = False
        store.save(original.tree_key, controller._nodes, original.canonical_hash)
        return True

    controller._save = save_pending_edit
    states = []

    def reload_view(_key, _pub_type, snapshot):
        # The real load flushes the operator edit, advancing the persisted revision
        # inside the maintenance result's tree_changed delivery.
        MeetingTreeController.load_saved_tree(controller, snapshot)

    def observe_state(changed_key, pub_type, state):
        if changed_key == key and pub_type == "mwb":
            states.append(state)

    service.tree_changed.connect(reload_view)
    service.state_changed.connect(observe_state)
    try:
        service.maintain_prepared(key)
        _spin_until(lambda: not service._source_maintenance.pending)

        current = store.snapshot(original.tree_key)
        assert current is not None
        assert states and states[-1].repair_required
        assert states[-1].snapshot.revision == current.revision
        assert current.revision > original.revision
        assert controller._nodes[0]["media_ref"]["file_path"] == str(restored)
        assert controller._nodes[0]["image_framing"] == {"scale": 1.4}
        assert current.nodes[0]["image_framing"] == {"scale": 1.4}
        assert current.canonical_hash == original.canonical_hash
        assert current.canonical_nodes == original.canonical_nodes
        assert current.source_checksum == original.source_checksum
        assert not missing.exists()
        assert [load["content_request"].operation for load in publication.loads] == [
            MeetingContentOperation.CHECK,
        ]
        assert not cache.prefetch_calls
    finally:
        service.shutdown(wait_ms=1000)


@pytest.mark.parametrize("pub_type", ["mwb", "wt"])
@pytest.mark.parametrize("surface", ["overview", "destination"])
def test_saved_image_card_and_destination_state_do_not_probe_files_on_gui(
    monkeypatch, tmp_path, pub_type, surface, overview_widget, qt_object_owner,
):
    from tests.unit.test_meeting_preparation import _service, _spin_until

    service, publication, store, _cache = _service(monkeypatch, tmp_path)
    image = tmp_path / "official.jpg"
    image.write_bytes(b"official image")
    node = {"id": "image", "type": "media", "children": [], "meeting_generated": True,
            "meeting_source_key": "media:image",
            "media_ref": {"mime_type": "image/jpeg", "file_path": str(image)}}
    snapshot = store.save(f"{pub_type}:2026-05-25:T:20260500", [node], "baseline",
                          canonical_nodes=[node])
    destinations = _destination_service(service, publication, parent=qt_object_owner)
    widget = overview_widget(destinations=destinations) if surface == "overview" else None
    main_thread = threading.get_ident()
    is_file = Path.is_file

    def worker_only_image_probe(path):
        if path == image:
            assert threading.get_ident() != main_thread, "Image availability probed on GUI thread"
        return is_file(path)

    def read_ui_state():
        if widget is not None:
            widget._refresh_overview_cards(snapshot.monday)
            assert _cards(widget)[pub_type]["cardState"] == "ready"
        else:
            target = next(
                target for target in destinations.destination_targets(snapshot.monday)
                if target.pub_type == pub_type
            )
            assert target.available
            assert target.status == "ready"

    monkeypatch.setattr(Path, "is_file", worker_only_image_probe)
    try:
        read_ui_state()
        _spin_until(lambda: not service._source_maintenance.pending)
        read_ui_state()
    finally:
        destinations.shutdown()


def test_canonical_recovery_callback_keeps_enabled_sync_sources_authoritative(
    monkeypatch, tmp_path, qt_object_owner,
):
    from tests.unit.test_meeting_preparation import _service, _spin_until

    service, publication, store, _cache = _service(monkeypatch, tmp_path)
    service._policy = MeetingContentPolicy(auto_update=False, auto_recover_images=False)
    image = tmp_path / "official.jpg"
    image.write_bytes(b"official image")
    canonical = {"id": "image", "type": "media", "children": [], "meeting_generated": True,
                 "meeting_source_key": "media:image",
                 "media_ref": {"mime_type": "image/jpeg", "file_path": str(image)}}
    detached = {**canonical, "media_ref": {"mime_type": "image/jpeg", "file_path": ""}}
    original = store.save(
        "mwb:2026-05-25:T:20260500", [detached], "baseline", canonical_nodes=[canonical],
        linked_sync={"enabled": True},
    )
    delivered = []
    service.tree_changed.connect(lambda *args: delivered.append(args))
    destinations = _destination_service(service, publication, parent=qt_object_owner)
    try:
        destinations._on_canonical_media_recovery_requested(original.tree_key, "")
        service._flush_canonical_media_recoveries()
        _spin_until(lambda: not service._source_maintenance.pending)
        assert not delivered
        assert not publication.loads
        assert store.snapshot(original.tree_key) == original
    finally:
        destinations.shutdown()


@pytest.mark.parametrize("physical_missing", [False, True], ids=["predispatch", "postfinish"])
def test_native_image_repair_writes_sources_off_gui_and_acknowledges_open_view(
    monkeypatch, tmp_path, physical_missing
):
    from tests.unit.test_meeting_preparation import _save_detached_image, _service, _spin_until

    service, publication, store, _cache = _service(monkeypatch, tmp_path)
    service._policy = MeetingContentPolicy(auto_update=False, auto_recover_images=False)
    key = MeetingPreparationKey(date(2026, 5, 25), "T")
    image = tmp_path / "official.jpg"
    original = _save_detached_image(store, image)
    if physical_missing:
        image.unlink()
    controller = SimpleNamespace(
        _store=store,
        _nodes=original.nodes,
        _refresh_sync_availability=lambda: None,
        _request_sync_refresh=lambda: None,
        _start_media_requests=lambda: None,
        _meeting_folder_pending_sources=set(),
        chromeChanged=_Signal(), syncStateChanged=_Signal(), stateChanged=_Signal(),
    )
    delivered = []

    def reload_view(_key, _pub_type, snapshot):
        delivered.append(snapshot)
        MeetingTreeController.load_saved_tree(controller, snapshot)

    service.tree_changed.connect(reload_view)
    write_threads = []
    write = store._write

    def record_source_write(data):
        write_threads.append(threading.get_ident())
        write(data)

    monkeypatch.setattr(store, "_write", record_source_write)
    widget = SimpleNamespace(_monday=key.monday, _preparation=service,
                             _preparation_key=lambda _: key)
    try:
        MeetingsWidget._repair_meeting(widget, "mwb")
        if physical_missing:
            _spin_until(lambda: bool(publication.loads))
            request = publication.loads[0]
            assert request["content_request"].publications == {"mwb"}
            assert len(request["content_request"].repair_refs) == 1
            image.write_bytes(b"restored by image repair")
            publication.context_load_finished.emit(
                key.monday.isoformat(), "T", False, request["generation"],
            )
        _spin_until(lambda: bool(delivered))
        assert controller._nodes[0]["media_ref"]["file_path"] == str(image)
        assert delivered[-1].canonical_hash == original.canonical_hash
        assert delivered[-1].canonical_nodes == original.canonical_nodes
        assert write_threads and all(thread != threading.get_ident() for thread in write_threads)
        assert len(publication.loads) == int(physical_missing)
    finally:
        service.shutdown(wait_ms=1000)


def test_controller_merges_fresh_resolution_into_pending_manifest_publish() -> None:
    snapshot = _snapshot("mwb")
    snapshot.nodes[:] = [
        {
            "id": "official",
            "type": "media",
            "children": [],
            "meeting_generated": True,
            "meeting_source_key": "media:mwb:official",
            "media_ref": {"key_symbol": "mwbv", "track": 1},
            "resolved_url": "https://cdn.example/fresh.mp4",
        }
    ]
    pending = SimpleNamespace(
        nodes=[
            {
                "id": "official",
                "type": "media",
                "children": [],
                "meeting_generated": True,
                "meeting_source_key": "media:mwb:official",
                "media_ref": {"key_symbol": "mwbv", "track": 1},
                "resolved_url": "https://cdn.example/stale.mp4",
                "start_trim_ticks": 10,
            }
        ],
        deleted_source_keys=set(),
        linked_folder_files={},
        meeting_folder_imports={},
        folder="C:/tmp/2026-05-25 MW",
        expected_revision=4,
        snapshot=ReplicaSnapshot(),
    )
    save_events: list[str] = []
    controller = SimpleNamespace(
        _refresh_sync_availability=lambda: None,
        _pending_sync_save_for_identity=lambda _identity: pending,
        _linked_folder_availability_signature=lambda: (),
        _start_media_requests=lambda: None,
        _image_framing_save_pending=False,
        _image_framing_save_timer=SimpleNamespace(stop=lambda: None),
        _schedule_sync_manifest_save=lambda: save_events.append("publish"),
        _save_local_cache=lambda: save_events.append("local") or True,
        _meeting_folder_pending_sources=set(),
        chromeChanged=_Signal(),
        syncStateChanged=_Signal(),
        stateChanged=_Signal(),
    )
    controller._save = lambda: MeetingTreeController._save(controller)

    MeetingTreeController.load_saved_tree(controller, snapshot)

    assert controller._nodes[0]["resolved_url"] == "https://cdn.example/fresh.mp4"
    assert controller._nodes[0]["start_trim_ticks"] == 10
    assert save_events == ["local"]


def test_automatic_download_requests_current_and_next_week_through_preparation() -> None:
    requests = []
    widget = SimpleNamespace(
        _media_settings=SimpleNamespace(meetings_auto_download=lambda: True),
        _ensure_week=lambda monday, **options: requests.append((monday, options)),
        _maintain_prepared_meetings=lambda: None,
    )

    MeetingsWidget.sync_automatic_downloads(widget)

    assert len(requests) == 2
    assert (requests[1][0] - requests[0][0]).days == 7
    assert all(options["download_media"] is True for _, options in requests)
    assert all(
        options["priority"] is MeetingPreparationPriority.BACKGROUND for _, options in requests
    )


def test_initial_shell_schedules_automatic_downloads_before_snapshot_result(
    monkeypatch, overview_widget,
) -> None:
    widget = overview_widget(_preparation())
    widget._monday = current_monday()
    scheduled = []

    def start_snapshot_worker():
        scheduled.append(widget._auto_download_timer.isActive())

    monkeypatch.setattr(
        meetings_widget_module,
        "AsyncLoadHandle",
        lambda *_args, **_kwargs: Mock(start=start_snapshot_worker),
    )

    widget._finish_initial_shell()

    assert scheduled == [True]


def test_periodic_maintenance_retires_expired_views_before_collecting(monkeypatch) -> None:
    weeks = (date(2026, 10, 19), date(2026, 10, 26), date(2026, 11, 2))
    monkeypatch.setattr("solin.widgets.meetings.widget.selectable_meeting_weeks", lambda: weeks)
    events = []
    widget = SimpleNamespace(
        _preparation=SimpleNamespace(
            prune_expired=lambda: events.append("prune"),
            maintain_prepared=lambda key: events.append(key.monday),
        ),
        _monday=weeks[-1],
        _destinations=SimpleNamespace(
            retire_expired_sessions=lambda: events.append("close session"),
            request_assets_collection=lambda: events.append("collect"),
        ),
        _details={"mwb:2026-10-12": object(), "wt:2026-11-02": object()},
        _discard_detail=lambda key: events.append(("discard", key)),
        _memorial_svc=SimpleNamespace(has_prepared_content=lambda: False),
        _preparation_key=lambda day: MeetingPreparationKey(day, "T"),
    )

    MeetingsWidget._maintain_prepared_meetings(widget)

    assert events == ["close session", "prune", ("discard", "mwb:2026-10-12"), "collect", *weeks]


def test_memorial_maintenance_updates_an_open_view_without_closing_it(
    monkeypatch, overview_widget,
) -> None:
    class Detail:
        data = None

        def update_data(self, data):
            self.data = data

    monkeypatch.setattr(meetings_widget_module, "_MemorialDetailView", Detail)
    memorial = Mock(content_policy=MeetingContentPolicy(), update_available=False, repair_required=False)
    memorial.is_memorial_week.return_value = True
    widget = overview_widget(_preparation(), memorial=memorial)
    widget._shell_ready = True
    detail = Detail()
    detail_key = f"memorial:{widget._monday.isoformat()}"
    widget._details[detail_key] = detail
    data = MemorialData(status="ready", memorial_week=widget._monday, memorial_date=widget._monday)
    memorial.get_data.return_value = data

    try:
        widget._on_memorial_ready(data)

        assert _cards(widget)["memorial"]["cardState"] == "ready"
        assert widget._details[detail_key] is detail
        assert detail.data is data
    finally:
        widget._details.pop(detail_key, None)
