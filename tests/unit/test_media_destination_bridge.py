from __future__ import annotations

import pytest

from solin.core.media.destinations import (
    create_media_destination_request,
    MediaDestinationAsset,
    MediaRouteAction,
    MeetingDestinationTarget,
    PlaylistDestinationTarget,
)
from solin.core.media.placement import END_OF_LIST_INDEX
from solin.core.meetings.meeting_weeks import current_monday
from solin.ui.qml.media_destination import MediaDestinationBridge


def _bridge(*, can_play: bool = False) -> MediaDestinationBridge:
    return MediaDestinationBridge(
        media_title="Example",
        item_count=2,
        can_play=can_play,
        playlists=(("one", "One"), ("two", "Two")),
    )


def test_destination_asset_requires_one_explicit_payload_shape() -> None:
    with pytest.raises(ValueError):
        MediaDestinationAsset(title="Missing", source_id="missing")
    with pytest.raises(ValueError):
        MediaDestinationAsset(
            title="Ambiguous",
            source_id="source",
            item={"url": "clip.mp4"},
            import_path="document.pdf",
        )


def test_single_item_request_owns_an_independent_payload() -> None:
    source = {
        "title": "Media",
        "url": "https://example.test/media.mp4",
        "image_framing": {"scale": 1.25},
    }

    request = create_media_destination_request(source)
    assert request is not None
    source["image_framing"]["scale"] = 2.0

    asset = request.assets[0]
    assert request.title == "Media"
    assert asset.source_id == "https://example.test/media.mp4"
    assert asset.item is not source
    assert asset.item is not None
    assert asset.item["image_framing"] == {"scale": 1.25}


def test_single_item_request_rejects_an_empty_media_url() -> None:
    assert create_media_destination_request({"title": "Missing"}) is None


def test_play_finishes_without_selecting_a_destination() -> None:
    bridge = _bridge(can_play=True)
    finished = []
    bridge.finished.connect(lambda: finished.append(True))

    bridge.choosePlay()
    bridge.choosePlay()

    assert finished == [True]
    assert bridge.result is not None
    assert bridge.result.action is MediaRouteAction.PLAY
    assert bridge.result.target is None


def test_add_action_preserves_one_continuous_wizard_history() -> None:
    bridge = _bridge(can_play=True)
    requested = []
    bridge.addRequested.connect(lambda: requested.append(True))

    bridge.requestAdd()
    bridge.showDestinations()
    bridge.showPlaylists()
    bridge.back()

    assert requested == [True]
    assert bridge.step == "destination"
    assert bridge.canGoBack is True


def test_playlist_selection_returns_a_typed_target() -> None:
    bridge = _bridge()
    requested = []
    bridge.playlistTargetRequested.connect(
        lambda playlist_id, name: requested.append((playlist_id, name))
    )

    bridge.choosePlaylist("two", "Two")
    bridge.prepare_selection(PlaylistDestinationTarget("two", "Two"), [])

    assert requested == [("two", "Two")]
    assert bridge.result is not None
    assert bridge.result.action is MediaRouteAction.ADD
    assert bridge.result.target == PlaylistDestinationTarget("two", "Two")


def test_playlist_selection_uses_shared_placement_choice() -> None:
    bridge = _bridge()
    bridge.prepare_selection(
        PlaylistDestinationTarget("two", "Two"),
        [
            {
                "id": "section:talk",
                "label": "Talk",
                "type": "section",
                "color": "#456789",
            }
        ],
    )

    assert bridge.step == "placement"
    bridge.confirmPlacement("section:talk")

    assert bridge.result is not None
    assert bridge.result.target == PlaylistDestinationTarget(
        "two",
        "Two",
        list_id="section:talk",
        insert_index=0,
    )


def test_empty_playlist_name_cannot_finish_the_wizard() -> None:
    bridge = _bridge()

    bridge.createPlaylist("   ")

    assert bridge.result is None


def test_meeting_navigation_starts_at_current_week_and_stays_in_shared_range() -> None:
    bridge = _bridge()
    requested: list[tuple[str, bool]] = []
    bridge.weekRequested.connect(lambda monday, force: requested.append((monday, force)))

    bridge.showMeetings()
    assert requested[-1] == (current_monday().isoformat(), False)

    for _ in range(20):
        bridge.previousWeek()
    first = bridge.weekMonday
    assert bridge.canPreviousWeek is False

    for _ in range(20):
        bridge.nextWeek()
    assert bridge.canNextWeek is False
    assert bridge.weekMonday != first


def test_stale_meeting_response_does_not_replace_selected_week() -> None:
    bridge = _bridge()
    bridge.showMeetings()
    stale_week = bridge.weekMonday
    bridge.nextWeek()

    bridge.update_meeting_targets(
        stale_week,
        [{"pub_type": "mwb", "available": True, "status": "ready"}],
    )

    assert bridge.meetingTargets == []


def test_small_meeting_tree_inserts_at_end_without_extra_prompt() -> None:
    bridge = _bridge()
    monday = bridge.weekMonday
    bridge.prepare_selection(
        MeetingDestinationTarget(monday, "mwb", "root", END_OF_LIST_INDEX),
        [],
    )

    assert bridge.result is not None
    assert bridge.result.target == MeetingDestinationTarget(
        monday=monday,
        pub_type="mwb",
        list_id="root",
        insert_index=END_OF_LIST_INDEX,
    )


def test_meeting_placement_rejects_unknown_choice() -> None:
    bridge = _bridge()
    bridge.prepare_selection(
        MeetingDestinationTarget(bridge.weekMonday, "wt", "root", END_OF_LIST_INDEX),
        [{"id": "top", "label": "Top", "type": "position", "color": ""}],
    )

    bridge.confirmPlacement("unknown")
    assert bridge.result is None

    bridge.confirmPlacement("top")
    assert bridge.result is not None
    assert bridge.result.target == MeetingDestinationTarget(
        monday=bridge.weekMonday,
        pub_type="wt",
        list_id="root",
        insert_index=0,
    )


def test_cancel_is_idempotent() -> None:
    bridge = _bridge()
    finished = []
    bridge.finished.connect(lambda: finished.append(True))

    bridge.cancel()
    bridge.cancel()

    assert finished == [True]
    assert bridge.result is None


def test_meeting_error_retry_reloads_selected_week() -> None:
    bridge = _bridge()
    requested = []
    bridge.weekRequested.connect(lambda monday, force: requested.append((monday, force)))
    bridge.showMeetings()
    requested.clear()

    bridge.show_meeting_error("Unavailable")
    bridge.retry()

    assert bridge.step == "meeting"
    assert requested == [(bridge.weekMonday, True)]


def test_expired_meeting_placement_retry_restores_back_navigation() -> None:
    bridge = _bridge()
    bridge.showMeetings()
    bridge.prepare_selection(
        MeetingDestinationTarget(bridge.weekMonday, "mwb", "root", END_OF_LIST_INDEX),
        [{"id": "top", "label": "Top", "type": "position", "color": ""}],
    )
    assert bridge.step == "placement"

    bridge.show_meeting_error("Unavailable")
    bridge.retry()
    assert bridge.step == "meeting"
    bridge.back()
    assert bridge.step == "destination"


def test_manual_download_targets_one_meeting_and_coalesces_repeated_clicks() -> None:
    bridge = _bridge()
    downloads = []
    bridge.meetingDownloadRequested.connect(lambda *args: downloads.append(args))
    bridge.showMeetings()
    bridge.update_meeting_targets(bridge.weekMonday, [
        {"pub_type": "mwb", "available": False, "status": "download"},
        {"pub_type": "wt", "available": False, "status": "download"},
    ])

    bridge.downloadMeeting("wt")
    bridge.downloadMeeting("wt")
    bridge.downloadMeeting("invalid")

    assert downloads == [("wt", bridge.weekMonday, False)]
    assert {target["pub_type"]: target["status"] for target in bridge.meetingTargets} == {
        "mwb": "download", "wt": "loading",
    }


def test_download_does_not_replace_an_available_meeting() -> None:
    bridge = _bridge()
    downloads = []
    bridge.meetingDownloadRequested.connect(lambda *args: downloads.append(args))
    bridge.update_meeting_targets(bridge.weekMonday, [
        {"pub_type": "mwb", "available": True, "status": "ready"},
    ])

    bridge.downloadMeeting("mwb")

    assert not downloads


@pytest.mark.parametrize(("status", "force"), [("download", False), ("error", True)])
def test_meeting_retry_refreshes_metadata_for_only_the_selected_publication(status, force) -> None:
    bridge = _bridge()
    downloads = []
    bridge.meetingDownloadRequested.connect(lambda *args: downloads.append(args))
    bridge.showMeetings()
    bridge.update_meeting_targets(bridge.weekMonday, [
        {"pub_type": "mwb", "available": False, "status": status},
        {"pub_type": "wt", "available": False, "status": "download"},
    ])

    bridge.downloadMeeting("mwb")
    bridge.downloadMeeting("mwb")

    assert downloads == [("mwb", bridge.weekMonday, force)]
    assert bridge.meetingTargets[1]["status"] == "download"


def test_preparation_retry_does_not_leave_error_page_in_back_history() -> None:
    bridge = _bridge(can_play=True)

    bridge.showPreparing()
    bridge.showError("Offline")
    bridge.retry()
    bridge.showPreparing()
    bridge.showDestinations()
    bridge.back()

    assert bridge.step == "action"


def test_initial_document_preparation_has_no_fake_back_destination() -> None:
    bridge = _bridge(can_play=False)

    bridge.showPreparing()
    bridge.showDestinations()

    assert bridge.step == "destination"
    assert bridge.canGoBack is False
