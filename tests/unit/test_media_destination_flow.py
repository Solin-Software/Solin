from unittest.mock import Mock

import pytest

from solin.core.media.destination_flow import (
    AssetOperations,
    DestinationError,
    DestinationFeedback,
    DestinationOperations,
    DestinationProblem,
    MediaDestinationFlow,
    MeetingDestinations,
    MeetingSession,
    PlaylistDestinationSession,
    PlaylistDestinations,
    PreparationStatus,
)
from solin.core.media.destinations import (
    MediaDestinationOutcome,
    MediaDestinationRequest,
    MediaDestinationSelection,
    MediaRouteAction,
    MeetingDestinationTarget,
    PlaylistDestinationTarget,
    PlaylistInsertResult,
    PreparedMediaBatch,
    PreparedMediaSource,
    create_media_destination_request,
)
from solin.core.media.insertion import MediaInsertResult


def test_empty_request_reports_failure_without_preparing_or_writing() -> None:
    assets = Mock(spec=AssetOperations)
    playlists = Mock(spec=PlaylistDestinations)
    feedback = Mock(spec=DestinationFeedback)
    outcomes = []
    flow = MediaDestinationFlow(
        MediaDestinationRequest("Empty"),
        DestinationOperations(
            playlists=playlists,
            assets=assets,
            meetings=Mock(spec=MeetingDestinations),
        ),
        publish=lambda _update: None,
        dispatch=lambda callback: callback(),
        feedback=feedback,
        translate_placement=str,
        prepare=None,
        play=None,
        completed=outcomes.append,
    )

    flow.finish(
        MediaDestinationSelection(MediaRouteAction.ADD, PlaylistDestinationTarget("p", "P"))
    )

    feedback.error.assert_called_once_with(DestinationError(DestinationProblem.NO_MEDIA))
    assets.prepare_destination_assets.assert_not_called()
    playlists.open_playlist_destination.return_value.add_items.assert_not_called()
    assert outcomes == [MediaDestinationOutcome(0)]


def test_meeting_write_failure_reports_the_error_and_releases_the_session() -> None:
    request = create_media_destination_request({"url": "clip.mp4", "title": "Clip"})
    assert request is not None
    session = Mock(spec=MeetingSession, is_closed=False)
    session.placement_ref.return_value = {"items": [], "sections": []}
    session.add_items.side_effect = lambda _items, _target, complete: complete(
        MediaInsertResult(target_valid=False)
    )
    meetings = Mock(spec=MeetingDestinations)
    meetings.open_destination_session.return_value = session
    assets = Mock(spec=AssetOperations)
    assets.prepare_destination_assets.side_effect = lambda _assets, complete: complete(
        PreparedMediaBatch((PreparedMediaSource("clip.mp4", ({"url": "clip.mp4"},)),))
    )
    feedback = Mock(spec=DestinationFeedback)
    completed = Mock()
    release = Mock()
    flow = MediaDestinationFlow(
        request,
        DestinationOperations(
            playlists=Mock(spec=PlaylistDestinations), assets=assets, meetings=meetings
        ),
        publish=lambda _update: None,
        dispatch=lambda callback: callback(),
        feedback=feedback,
        translate_placement=str,
        prepare=None,
        play=None,
        completed=completed,
        hold_playlist_sources=lambda: release,
    )

    target = MeetingDestinationTarget("2026-05-25", "mwb", "root", 0)
    flow.start(lambda callback: callback())
    flow.choose_meeting(target.pub_type, target.monday)
    flow.finish(MediaDestinationSelection(MediaRouteAction.ADD, target))

    feedback.error.assert_called_once_with(DestinationError(DestinationProblem.MEETING_INSERT_FAILED))
    feedback.meeting_insertion.assert_not_called()
    completed.assert_called_once_with(MediaDestinationOutcome(0, destination_accepted=False))
    session.close.assert_called_once()
    release.assert_called_once_with(())


@pytest.fixture
def playlist_route():
    def create(*, prepare=None, select_import_contents=False):
        direct = create_media_destination_request({"url": "clip.mp4", "title": "Clip"})
        assert direct is not None
        request = MediaDestinationRequest(
            "Media", assets=direct.assets, select_import_contents=select_import_contents,
        )
        assets = Mock(spec=AssetOperations)
        playlists = Mock(spec=PlaylistDestinations)
        session = Mock(spec=PlaylistDestinationSession)
        playlists.open_playlist_destination.return_value = session
        publish = Mock()
        completed = Mock()
        release = Mock()
        flow = MediaDestinationFlow(
            request,
            DestinationOperations(playlists, assets, Mock(spec=MeetingDestinations)),
            publish=publish,
            dispatch=lambda callback: callback(),
            feedback=Mock(spec=DestinationFeedback),
            translate_placement=str,
            prepare=prepare,
            play=None,
            completed=completed,
            hold_playlist_sources=lambda: release,
        )
        return flow, assets, playlists, session, publish, completed, release

    return create


@pytest.mark.parametrize("state", ["scheduled", "running_success", "running_failure"])
def test_cancelled_request_preparation_releases_after_the_last_reader(playlist_route, state):
    prepare = Mock()
    flow, _assets, playlists, _session, publish, completed, release = playlist_route(prepare=prepare)
    deferred = []
    flow.start(deferred.append)
    if state != "scheduled":
        deferred[0]()
    flow.finish(None)

    if state == "scheduled":
        deferred[0]()
        prepare.assert_not_called()
    else:
        release.assert_not_called()
        ready, failed = prepare.call_args.args
        if state == "running_success":
            ready(MediaDestinationRequest("Prepared"))
        else:
            failed("Source unavailable")
        failed("Late callback")

    release.assert_called_once_with(())
    publish.assert_called_once_with(PreparationStatus.PREPARING)
    playlists.open_playlist_destination.assert_not_called()
    completed.assert_not_called()


def test_request_preparation_can_retry_without_losing_sources(playlist_route):
    prepare = Mock()
    flow, _assets, _playlists, _session, publish, _completed, release = playlist_route(
        prepare=prepare,
    )
    flow.start(lambda callback: callback())
    _ready, failed = prepare.call_args.args
    failed("Preparation failed")
    release.assert_not_called()

    flow.request_add()
    ready, _failed = prepare.call_args.args
    ready(MediaDestinationRequest("Prepared"))
    assert publish.call_args.args == (PreparationStatus.READY,)
    release.assert_not_called()

    flow.finish(None)
    release.assert_called_once_with(())


def test_source_owner_receives_persisted_paths_after_request_preparation(playlist_route):
    prepare = Mock()
    flow, assets, _playlists, session, _publish, _completed, release = playlist_route(
        prepare=prepare,
    )
    resolved = {"url": "resolved.mp4", "title": "Resolved"}
    request = create_media_destination_request(resolved)
    assert request is not None
    assets.prepare_destination_assets.side_effect = lambda _assets, complete: complete(
        PreparedMediaBatch((PreparedMediaSource("resolved.mp4", (resolved,)),)),
    )
    session.add_items.side_effect = lambda items, complete: complete(
        PlaylistInsertResult(added_items=tuple(items), confirmed_item_indices=(0,)),
    )

    flow.start(lambda callback: callback())
    ready, _failed = prepare.call_args.args
    ready(request)
    flow.finish(MediaDestinationSelection(
        MediaRouteAction.ADD, PlaylistDestinationTarget("saved", "Saved"),
    ))

    release.assert_called_once_with(("resolved.mp4",))


@pytest.mark.parametrize("exit_path", ["unavailable", "empty", "selector_cancelled"])
def test_playlist_routes_without_a_write_release_the_sources(playlist_route, exit_path):
    flow, assets, playlists, session, _publish, _completed, release = playlist_route(
        select_import_contents=exit_path == "selector_cancelled",
    )
    if exit_path == "unavailable":
        playlists.open_playlist_destination.return_value = None
    elif exit_path == "empty":
        assets.prepare_destination_assets.side_effect = lambda _assets, complete: complete(
            PreparedMediaBatch(),
        )
    session.import_publications.return_value = None

    target = PlaylistDestinationTarget("saved", "Saved")
    flow.start(lambda callback: callback())
    flow.finish(MediaDestinationSelection(MediaRouteAction.ADD, target))

    release.assert_called_once_with(())
    session.add_items.assert_not_called()


@pytest.mark.parametrize("stage", ["preparing", "submitting"])
def test_playlist_sources_release_if_processing_raises(playlist_route, stage):
    flow, assets, _playlists, session, _publish, completed, release = playlist_route()
    selection = MediaDestinationSelection(
        MediaRouteAction.ADD, PlaylistDestinationTarget("saved", "Saved"),
    )
    error = RuntimeError("Operation interrupted")
    flow.start(lambda callback: callback())
    if stage == "preparing":
        assets.prepare_destination_assets.side_effect = error
        with pytest.raises(RuntimeError, match="Operation interrupted"):
            flow.finish(selection)
    else:
        flow.finish(selection)
        release.assert_not_called()
        session.add_items.side_effect = error
        _requested, prepared = assets.prepare_destination_assets.call_args.args
        with pytest.raises(RuntimeError, match="Operation interrupted"):
            prepared(PreparedMediaBatch((PreparedMediaSource("clip.mp4", ({"url": "clip.mp4"},)),)))

    release.assert_called_once_with(())
    completed.assert_not_called()
