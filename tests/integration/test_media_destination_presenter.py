from __future__ import annotations

from threading import Thread
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QObject, QTimer, Signal
from PySide6.QtWidgets import QDialog

from solin.core.media.destinations import (
    MediaDestinationAsset,
    MediaDestinationOutcome,
    MediaDestinationRequest,
    PlaylistDestinationTarget,
    PreparedMediaBatch,
)
from solin.core.media.insertion import MediaInsertResult
from solin.ui.qml.media_destination import MediaDestinationDialog
from solin.ui.qml.media_destination_presenter import MediaDestinationPresenter
from solin.widgets.meetings.destinations import MeetingDestinationSession


class _MeetingsStub(QObject):
    destinationTargetsChanged = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.requested_weeks = []
        self.prepared_meetings = []
        self.session = _MeetingSession()

    def request_destination_week(self, monday, *, force=False):
        self.requested_weeks.append((monday, force))

    def prepare_destination_meeting(self, monday, pub_type, *, force=False):
        self.prepared_meetings.append((monday.isoformat(), pub_type, force))

    def destination_targets(self, _monday):
        return [
            {
                "pub_type": "mwb",
                "title": "Midweek",
                "status": "ready",
                "available": True,
            },
            {
                "pub_type": "wt",
                "title": "Weekend",
                "status": "loading",
                "available": False,
            },
        ]

    def open_destination_session(self, _monday, pub_type):
        return self.session if pub_type == "mwb" else None


class _MeetingSession(MeetingDestinationSession):
    def __init__(self) -> None:
        super().__init__(controller=None, owned_controller=False)
        self.added = []

    def placement_ref(self):
        return {"items": [], "sections": []}

    def add_items(self, items, target):
        self.added.append((items, target.list_id, target.insert_index))
        return MediaInsertResult(added_items=tuple(items))


class _PlaylistImportsStub:
    def __init__(self) -> None:
        self.calls = []

    def add_items_to_playlist_target(self, target, items, source_name):
        self.calls.append((target, items, source_name))
        return MediaDestinationOutcome(
            len(items),
            tuple(str(item["url"]) for item in items),
        )

    def prepare_destination_assets(self, assets, completed):
        completed(
            PreparedMediaBatch(
                tuple(asset.item for asset in assets if asset.item is not None),
                tuple(asset.source_id for asset in assets),
            )
        )


class _NotificationsStub:
    def __init__(self) -> None:
        self.events = []

    def success(self, message, **_kwargs):
        self.events.append(("success", message))

    def error(self, message, **_kwargs):
        self.events.append(("error", message))

    def warning(self, message, **_kwargs):
        self.events.append(("warning", message))


class _DialogStub:
    def __init__(self, bridge, _parent, drive) -> None:
        self._bridge = bridge
        self._drive = drive

    @property
    def selection(self):
        return self._bridge.result

    def exec(self):
        self._drive(self._bridge)
        return (
            QDialog.DialogCode.Accepted
            if self._bridge.result is not None
            else QDialog.DialogCode.Rejected
        )

    def deleteLater(self):
        pass


def _presenter(
    drive=None, *, playlist_ref=None, playlist_available=True,
    select_publications=None, dialog_factory=None,
):
    meetings = _MeetingsStub()
    playlist_imports = _PlaylistImportsStub()
    notifications = _NotificationsStub()
    def placement_ref(_playlist_id):
        if not playlist_available:
            return None
        return playlist_ref if playlist_ref is not None else {"items": [], "sections": []}

    presenter = MediaDestinationPresenter(
        playlists=SimpleNamespace(
            get_playlist_names=lambda: [("saved", "Saved")],
            playlist_placement_ref=placement_ref,
            import_publications_to_playlist_target=select_publications,
        ),
        meetings=meetings,
        assets=playlist_imports,
        notifications=notifications,
        dialog_factory=dialog_factory or (lambda bridge, parent: _DialogStub(bridge, parent, drive)),
    )
    return presenter, meetings, playlist_imports, notifications


def _request(*, can_play=False):
    return MediaDestinationRequest(
        title="Clip",
        assets=(
            MediaDestinationAsset(
                title="Clip",
                source_id="clip.mp4",
                item={"title": "Clip", "url": "clip.mp4", "type": "video"},
            ),
        ),
        can_play=can_play,
    )


def test_play_route_does_not_mutate_any_destination() -> None:
    presenter, meetings, playlist_imports, _notifications = _presenter(
        lambda bridge: bridge.choosePlay()
    )
    played = []
    playlist_imports.prepare_destination_assets = lambda *_args: pytest.fail("Unexpected batch")

    presenter.route(
        _request(can_play=True),
        play=lambda: played.append(True),
        prepare=lambda *_args: pytest.fail("Unexpected preparation"),
        completed=lambda _outcome: pytest.fail("Unexpected insertion outcome"),
    )

    assert played == [True]
    assert meetings.session.added == []
    assert playlist_imports.calls == []


def test_playlist_route_returns_durable_references_to_source() -> None:
    def drive(bridge):
        bridge.showPlaylists()
        bridge.choosePlaylist("saved", "Saved")

    presenter, _meetings, playlist_imports, _notifications = _presenter(drive)
    outcomes = []
    add = playlist_imports.add_items_to_playlist_target

    def persist(target, items, source_name):
        outcome = add(target, items, source_name)
        return MediaDestinationOutcome(outcome.added_count, ("stored/clip.mp4",))

    playlist_imports.add_items_to_playlist_target = persist

    presenter.route(_request(), completed=outcomes.append)

    assert playlist_imports.calls[0][0] == PlaylistDestinationTarget("saved", "Saved")
    assert outcomes == [MediaDestinationOutcome(1, ("stored/clip.mp4",), ("clip.mp4",))]


def test_playlist_route_requests_placement_for_a_structured_playlist() -> None:
    def drive(bridge):
        bridge.showPlaylists()
        bridge.choosePlaylist("saved", "Saved")
        assert bridge.step == "placement"
        bridge.confirmPlacement("top")

    presenter, _meetings, playlist_imports, _notifications = _presenter(
        drive,
        playlist_ref={
            "items": [{} for _ in range(14)],
            "sections": [{"id": "talk", "name": "Talk"}],
        },
    )

    presenter.route(_request())

    assert playlist_imports.calls[0][0] == PlaylistDestinationTarget(
        "saved",
        "Saved",
        list_id="root",
        insert_index=0,
    )


def _publication_request(*, select_contents=True):
    return MediaDestinationRequest(
        title="Publication",
        assets=(MediaDestinationAsset(
            title="Publication", source_id="source.jwpub", import_path="source.jwpub",
            import_kind="jwpub",
        ),),
        select_import_contents=select_contents,
    )


@pytest.mark.parametrize("new_playlist", [False, True])
def test_publication_target_defers_position_until_shared_content_selection(new_playlist):
    events = []

    def drive(bridge):
        bridge.showPlaylists()
        if new_playlist:
            bridge.createPlaylist("New")
        else:
            bridge.choosePlaylist("saved", "Saved")
        assert not bridge.showPlacement
        events.append("destination")

    def select(paths, target):
        assert paths == ["source.jwpub"]
        assert target.create_new == new_playlist
        events.append("contents")
        return MediaDestinationOutcome(2, ("one.png", "two.mp4"))

    presenter, _meetings, imports, _notifications = _presenter(
        drive, playlist_ref={"items": [{}] * 14, "sections": [{"id": "talk"}]},
        select_publications=select,
    )
    imports.prepare_destination_assets = lambda *_args: pytest.fail("Premature whole import")
    outcomes = []
    presenter.route(_publication_request(), completed=outcomes.append)

    assert events == ["destination", "contents"]
    assert imports.calls == []
    assert outcomes == [MediaDestinationOutcome(2, ("one.png", "two.mp4"), ("source.jwpub",))]


def test_cancelled_publication_selection_does_not_import_or_report_success():
    presenter, _meetings, imports, notifications = _presenter(
        lambda bridge: bridge.choosePlaylist("saved", "Saved"),
        select_publications=lambda *_args: None,
    )
    outcomes = []
    presenter.route(_publication_request(), completed=outcomes.append)
    assert imports.calls == []
    assert outcomes == []
    assert notifications.events == []


def test_publication_meeting_session_stays_open_through_selection_then_closes():
    def drive(bridge):
        bridge.showMeetings()
        bridge.chooseMeeting("mwb")
        assert not bridge.showPlacement

    presenter, meetings, imports, _notifications = _presenter(drive)
    meetings.session.placement_ref = lambda: {"items": [{}] * 14, "sections": [{"id": "talk"}]}
    selected = []

    def select(paths):
        assert not meetings.session.is_closed
        selected.extend(paths)
        return MediaDestinationOutcome(1, ("selected.png",))

    meetings.session.import_publications = select
    outcomes = []
    presenter.route(_publication_request(), completed=outcomes.append)
    assert selected == ["source.jwpub"]
    assert meetings.session.is_closed
    assert meetings.session.added == []
    assert imports.calls == []
    assert outcomes == [MediaDestinationOutcome(1, ("selected.png",), ("source.jwpub",))]


def test_automatic_publication_request_keeps_whole_import_and_existing_position_policy():
    def drive(bridge):
        bridge.choosePlaylist("saved", "Saved")
        assert bridge.showPlacement
        bridge.confirmPlacement("top")

    presenter, _meetings, imports, _notifications = _presenter(
        drive, playlist_ref={"items": [{}] * 14, "sections": []},
    )
    prepared = []

    def prepare(assets, completed):
        prepared.extend(assets)
        completed(PreparedMediaBatch(({"url": "all.png", "type": "image"},), ("source.jwpub",)))

    imports.prepare_destination_assets = prepare
    presenter.route(_publication_request(select_contents=False))
    assert prepared and prepared[0].import_kind == "jwpub"
    assert imports.calls[0][0].insert_index == 0
    assert imports.calls[0][1] == [{"url": "all.png", "type": "image"}]


def test_preparation_stays_in_same_wizard_before_playlist_selection() -> None:
    def drive(bridge):
        bridge.requestAdd()
        assert bridge.step == "destination"
        bridge.showPlaylists()
        bridge.choosePlaylist("saved", "Saved")

    presenter, _meetings, playlist_imports, _notifications = _presenter(drive)

    presenter.route(
        MediaDestinationRequest(title="Remote", can_play=True),
        prepare=lambda succeed, _fail: succeed(_request()),
    )

    assert len(playlist_imports.calls) == 1


@pytest.mark.parametrize("can_play", [False, True], ids=["auto-start", "play-or-add"])
def test_preparation_failure_can_retry_in_the_same_dialog(can_play) -> None:
    attempts = []

    def prepare(ready, failed):
        attempts.append((ready, failed))
        if len(attempts) == 1:
            failed("Offline")

    def drive(bridge):
        if can_play:
            bridge.requestAdd()
        else:
            assert bridge.step == "preparing"
            assert not attempts
            QCoreApplication.processEvents()
        assert bridge.step == "error"
        bridge.retry()
        assert bridge.step == "preparing"
        attempts[0][0](_request())
        assert bridge.step == "preparing"
        attempts[1][0](_request())
        assert bridge.step == "destination"
        bridge.showPlaylists()
        bridge.choosePlaylist("saved", "Saved")

    presenter, _meetings, imports, _notifications = _presenter(drive)
    presenter.route(MediaDestinationRequest(title="Remote", can_play=can_play), prepare=prepare)

    assert len(attempts) == 2
    assert len(imports.calls) == 1


def test_unavailable_playlist_retry_resumes_navigation() -> None:
    def drive(bridge):
        bridge.requestAdd()
        bridge.showPlaylists()
        bridge.choosePlaylist("saved", "Saved")
        assert bridge.step == "error"

        bridge.retry()
        assert bridge.step == "destination"
        bridge.back()
        assert bridge.step == "action"

    presenter, _meetings, imports, _notifications = _presenter(drive, playlist_available=False)
    presenter.route(_request(can_play=True))
    assert not imports.calls


def test_cancelled_download_cannot_advance_the_next_dialog() -> None:
    pending = []

    def prepare(ready, failed):
        pending.append((ready, failed))

    def drive(bridge):
        bridge.requestAdd()
        if len(pending) == 1:
            bridge.cancel()
            return
        worker = Thread(target=pending[0][0], args=(_request(),))
        worker.start()
        worker.join()
        assert bridge.step == "preparing"
        QCoreApplication.processEvents()
        assert bridge.step == "preparing"

        worker = Thread(target=pending[1][0], args=(_request(),))
        worker.start()
        worker.join()
        assert bridge.step == "preparing"
        QCoreApplication.processEvents()
        assert bridge.step == "destination"
        bridge.showPlaylists()
        bridge.choosePlaylist("saved", "Saved")

    presenter, _meetings, imports, _notifications = _presenter(drive)
    outcomes = []
    request = MediaDestinationRequest(title="Remote", can_play=True)
    presenter.route(request, prepare=prepare, completed=outcomes.append)
    assert not outcomes
    assert not imports.calls
    presenter.route(request, prepare=prepare, completed=outcomes.append)
    assert len(outcomes) == len(imports.calls) == 1


def test_meeting_route_loads_week_and_inserts_through_session() -> None:
    def drive(bridge):
        bridge.showMeetings()
        bridge.chooseMeeting("mwb")

    presenter, meetings, _playlist_imports, notifications = _presenter(drive)
    outcomes = []

    presenter.route(_request(), completed=outcomes.append)

    assert len(meetings.requested_weeks) == 1
    assert meetings.session.added[0][1:] == ("root", 2**31 - 1)
    assert meetings.session.is_closed is True
    assert outcomes == [MediaDestinationOutcome(1, ("clip.mp4",), ("clip.mp4",))]
    assert notifications.events[0][0] == "success"


def test_cancel_closes_the_modal_and_releases_the_pending_meeting() -> None:
    steps = []
    dialogues = []

    def make_dialog(bridge, parent):
        dialog = MediaDestinationDialog(bridge, parent)
        dialogues.append(dialog)

        def cancel_from_placement():
            try:
                bridge.showMeetings()
                bridge.chooseMeeting("mwb")
                steps.append(bridge.step)
            finally:
                dialog.reject()

        QTimer.singleShot(0, dialog, cancel_from_placement)
        return dialog

    presenter, meetings, imports, notifications = _presenter(dialog_factory=make_dialog)
    meetings.session.placement_ref = lambda: {"items": [{}] * 14, "sections": []}
    outcomes = []

    presenter.route(_request(), completed=outcomes.append)

    assert steps == ["placement"]
    assert not dialogues[0].isVisible()
    assert meetings.session.is_closed
    assert not meetings.session.added and not imports.calls
    assert not outcomes and not notifications.events
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_back_releases_meeting_placement_before_navigating_weeks() -> None:
    def drive(bridge):
        bridge.showMeetings()
        bridge.chooseMeeting("mwb")
        assert bridge.step == "placement"
        assert not meetings.session.is_closed

        bridge.back()
        assert meetings.session.is_closed
        assert bridge.step == "meeting"
        bridge.confirmPlacement("top")
        assert bridge.result is None

        monday = bridge.weekMonday
        bridge.nextWeek()
        assert bridge.weekMonday != monday
        assert bridge.step == "meeting"

    presenter, meetings, imports, _notifications = _presenter(drive)
    meetings.session.placement_ref = lambda: {"items": [{}] * 14, "sections": []}
    presenter.route(_request())
    assert not meetings.session.added and not imports.calls


def test_meeting_expired_after_acceptance_is_never_reopened_for_insertion() -> None:
    def drive(bridge):
        bridge.showMeetings()
        bridge.chooseMeeting("mwb")
        assert bridge.result is not None
        step = bridge.step
        meetings.session.close()
        assert bridge.step == step

    presenter, meetings, imports, notifications = _presenter(drive)
    replacement = _MeetingSession()
    opened = []

    def open_meeting(monday, pub_type):
        opened.append((monday, pub_type))
        return meetings.session if len(opened) == 1 else replacement

    meetings.open_destination_session = open_meeting
    imports.prepare_destination_assets = lambda *_args: pytest.fail("Expired destination prepared")
    outcomes = []
    presenter.route(_request(), completed=outcomes.append)

    assert len(opened) == 1
    assert not meetings.session.added and not replacement.added
    assert outcomes == [MediaDestinationOutcome(0, destination_accepted=False)]
    assert notifications.events[0][0] == "error"


def test_expired_meeting_rejects_assets_prepared_after_session_closure() -> None:
    def drive(bridge):
        bridge.showMeetings()
        bridge.chooseMeeting("mwb")

    presenter, meetings, imports, notifications = _presenter(drive)
    pending = []
    imports.prepare_destination_assets = lambda _assets, callback: pending.append(callback)
    outcomes = []
    presenter.route(_request(), completed=outcomes.append)

    meetings.session.close()
    pending[0](PreparedMediaBatch(
        ({"url": "clip.mp4", "type": "video"},), ("clip.mp4",),
    ))

    assert not meetings.session.added
    assert outcomes == [MediaDestinationOutcome(0, destination_accepted=False)]
    assert notifications.events[0][0] == "error"


def test_meeting_duplicate_is_reported_as_warning_not_failure() -> None:
    def drive(bridge):
        bridge.showMeetings()
        bridge.chooseMeeting("mwb")

    presenter, meetings, _playlist_imports, notifications = _presenter(drive)
    outcomes = []

    def reject_duplicate(items, _target):
        return MediaInsertResult(duplicate_items=tuple(items))

    meetings.session.add_items = reject_duplicate
    presenter.route(_request(), completed=outcomes.append)

    assert meetings.session.is_closed is True
    assert outcomes == [MediaDestinationOutcome(0, (), ("clip.mp4",))]
    assert notifications.events == [("warning", "“Clip” is already added.")]


@pytest.mark.parametrize(("status", "force"), [("download", False), ("error", True)])
@pytest.mark.parametrize("pub_type", ["mwb", "wt"])
def test_meeting_preparation_forwards_the_selected_retry_policy(status, force, pub_type) -> None:
    selected_monday = []

    def drive(bridge):
        bridge.showMeetings()
        selected_monday.append(bridge.weekMonday)
        bridge.update_meeting_targets(bridge.weekMonday, [
            {"pub_type": pub_type, "available": False, "status": status},
        ])
        bridge.downloadMeeting(pub_type)

    presenter, meetings, _imports, _notifications = _presenter(drive)
    presenter.route(_request())

    assert meetings.prepared_meetings == [(selected_monday[0], pub_type, force)]
    assert not any(force for _monday, force in meetings.requested_weeks)
