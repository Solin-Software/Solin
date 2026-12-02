from unittest.mock import Mock

from solin.core.media.destination_flow import (
    AssetOperations,
    DestinationError,
    DestinationFeedback,
    DestinationOperations,
    DestinationProblem,
    MediaDestinationFlow,
    MeetingDestinations,
    MeetingSession,
    PlaylistDestinations,
)
from solin.core.media.destinations import (
    MediaDestinationOutcome,
    MediaDestinationRequest,
    MediaDestinationSelection,
    MediaRouteAction,
    MeetingDestinationTarget,
    PlaylistDestinationTarget,
    PreparedMediaBatch,
    create_media_destination_request,
)


def test_empty_request_reports_failure_without_preparing_or_writing() -> None:
    assets = Mock(spec=AssetOperations)
    feedback = Mock(spec=DestinationFeedback)
    outcomes = []
    flow = MediaDestinationFlow(
        MediaDestinationRequest("Empty"),
        DestinationOperations(
            playlists=Mock(spec=PlaylistDestinations),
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
    assets.add_items_to_playlist_target.assert_not_called()
    assert outcomes == [MediaDestinationOutcome(0)]


def test_meeting_write_failure_reports_the_error_and_releases_the_session() -> None:
    request = create_media_destination_request({"url": "clip.mp4", "title": "Clip"})
    assert request is not None
    session = Mock(spec=MeetingSession, is_closed=False)
    session.placement_ref.return_value = {"items": [], "sections": []}
    session.add_items.return_value = "Write failed"
    meetings = Mock(spec=MeetingDestinations)
    meetings.open_destination_session.return_value = session
    assets = Mock(spec=AssetOperations)
    assets.prepare_destination_assets.side_effect = lambda _assets, complete: complete(
        PreparedMediaBatch(({"url": "clip.mp4"},), ("clip.mp4",))
    )
    feedback = Mock(spec=DestinationFeedback)
    completed = Mock()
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
    )

    target = MeetingDestinationTarget("2026-05-25", "mwb", "root", 0)
    flow.choose_meeting(target.pub_type, target.monday)
    flow.finish(MediaDestinationSelection(MediaRouteAction.ADD, target))

    feedback.error.assert_called_once_with("Write failed")
    feedback.meeting_insertion.assert_not_called()
    completed.assert_not_called()
    session.close.assert_called_once()
