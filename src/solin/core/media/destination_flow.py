"""Application flow for preparing and routing a single media request."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import date
from enum import Enum, auto
from typing import Any, Protocol

from .destinations import (
    CompletionCallback,
    HoldMediaSources,
    MediaDestinationAsset,
    MediaDestinationOutcome,
    MediaDestinationRequest,
    MediaDestinationSelection,
    MediaDestinationTarget,
    MediaRouteAction,
    MeetingDestinationTarget,
    PlaylistDestinationTarget,
    PlaylistInsertResult,
    PrepareMedia,
    PreparedMediaBatch,
)
from .insertion import MediaInsertResult
from .placement import END_OF_LIST_INDEX, MediaPlacementOption, build_media_placement_options


class PreparationStatus(Enum):
    PREPARING = auto()
    READY = auto()


class DestinationProblem(Enum):
    PREPARATION_FAILED = auto()
    PLAYLIST_UNAVAILABLE = auto()
    INVALID_WEEK = auto()
    MEETING_NOT_READY = auto()
    MEETING_UNAVAILABLE = auto()
    MEETING_INSERT_FAILED = auto()
    NO_MEDIA = auto()


@dataclass(frozen=True, slots=True)
class DestinationError:
    problem: DestinationProblem
    detail: str = ""


@dataclass(frozen=True, slots=True)
class MeetingDestinationAvailability:
    pub_type: str
    subtitle: str
    status: str

    @property
    def available(self) -> bool:
        return self.status == "ready"


@dataclass(frozen=True, slots=True)
class WeekTargets:
    monday: str
    targets: list[MeetingDestinationAvailability]


@dataclass(frozen=True, slots=True)
class DestinationPlacement:
    target: MediaDestinationTarget
    options: list[MediaPlacementOption]


DestinationUpdate = PreparationStatus | DestinationError | WeekTargets | DestinationPlacement
CallbackScheduler = Callable[[Callable[[], None]], None]
MeetingInsertCompletion = Callable[[MediaInsertResult | None], None]


class MeetingSession(Protocol):
    @property
    def is_closed(self) -> bool: ...

    def placement_ref(self) -> Mapping[str, Any]: ...
    def watch_closed(self, callback: Callable[[], None], /) -> Callable[[], None]: ...
    def import_publications(self, paths: list[str], /) -> MediaDestinationOutcome | None: ...
    def add_items(
        self, items: list[dict[str, Any]], target: MeetingDestinationTarget,
        completed: MeetingInsertCompletion, /
    ) -> None: ...
    def close(self) -> None: ...


class PlaylistDestinationSession(Protocol):
    def import_publications(
        self, paths: list[str], report_error: Callable[[PlaylistInsertResult], None], /
    ) -> MediaDestinationOutcome | None: ...

    def add_items(
        self, items: list[dict[str, Any]], completed: Callable[[PlaylistInsertResult], None], /
    ) -> None: ...


class PlaylistDestinations(Protocol):
    def get_playlist_names(self) -> list[tuple[str, str]]: ...
    def playlist_placement_ref(self, playlist_id: str, /) -> Mapping[str, Any] | None: ...
    def open_playlist_destination(
        self, target: PlaylistDestinationTarget, /
    ) -> PlaylistDestinationSession | None: ...


class AssetOperations(Protocol):
    def prepare_destination_assets(
        self,
        assets: list[MediaDestinationAsset],
        completed: Callable[[PreparedMediaBatch], None],
        /,
    ) -> None: ...

class MeetingDestinations(Protocol):
    def destination_targets(self, monday: date, /) -> list[MeetingDestinationAvailability]: ...
    def request_destination_week(self, monday: date, /, *, force: bool) -> None: ...
    def prepare_destination_meeting(
        self, monday: date, pub_type: str, /, *, force: bool
    ) -> None: ...
    def open_destination_session(self, monday: date, pub_type: str, /) -> MeetingSession | None: ...


class DestinationFeedback(Protocol):
    def error(self, error: DestinationError | str, /) -> None: ...
    def meeting_insertion(self, result: MediaInsertResult, /) -> None: ...
    def playlist_insertion(
        self, target: PlaylistDestinationTarget, result: PlaylistInsertResult, source_name: str, /
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class DestinationOperations:
    playlists: PlaylistDestinations
    assets: AssetOperations
    meetings: MeetingDestinations


@dataclass(slots=True)
class _MeetingChoice:
    monday: str
    pub_type: str
    session: MeetingSession
    unwatch: Callable[[], None]


@dataclass(slots=True)
class _PreparationAttempt:
    started: bool = False


class MediaDestinationFlow:
    """Own preparation and the selected meeting session for one modal route."""

    def __init__(
        self,
        request: MediaDestinationRequest,
        operations: DestinationOperations,
        *,
        publish: Callable[[DestinationUpdate], None],
        dispatch: CallbackScheduler,
        feedback: DestinationFeedback,
        translate_placement: Callable[[str], str],
        prepare: PrepareMedia | None,
        play: Callable[[], None] | None,
        completed: CompletionCallback | None,
        hold_playlist_sources: HoldMediaSources | None = None,
    ) -> None:
        self._request = request
        self._operations = operations
        self._publish: Callable[[DestinationUpdate], None] | None = publish
        self._dispatch = dispatch
        self._feedback = feedback
        self._translate_placement = translate_placement
        self._prepare = prepare
        self._play = play
        self._completed = completed
        self._hold_playlist_sources = hold_playlist_sources
        self._release_playlist_sources: Callable[[tuple[str, ...]], None] | None = None
        self._attempt: _PreparationAttempt | None = None
        self._meeting: _MeetingChoice | None = None

    def start(self, defer: CallbackScheduler) -> None:
        """Schedule automatic preparation after the dialog enters its event loop."""
        if self._publish is None:
            return
        self._hold_sources()
        if not self._request.can_play and self._prepare is not None:
            self._start_preparation(defer)

    def request_add(self) -> None:
        self._start_preparation()

    def _start_preparation(self, defer: CallbackScheduler | None = None) -> None:
        if self._publish is None or self._attempt is not None:
            return
        prepare = self._prepare
        if prepare is None:
            self._emit(PreparationStatus.READY)
            return

        self._hold_sources()
        attempt = _PreparationAttempt()
        self._attempt = attempt
        self._emit(PreparationStatus.PREPARING)

        def ready(request: MediaDestinationRequest) -> None:
            self._dispatch(lambda: self._preparation_ready(attempt, request))

        def failed(error: str) -> None:
            self._dispatch(lambda: self._preparation_failed(attempt, error))

        def run() -> None:
            if self._attempt is not attempt:
                return
            attempt.started = True
            try:
                prepare(ready, failed)
            except (OSError, ValueError, RuntimeError) as error:
                failed(str(error))
            except BaseException:  # noqa: BLE001 - release if preparation cannot acknowledge
                if self._settle_preparation(attempt):
                    self._release_sources()
                raise

        if defer is None:
            run()
        else:
            defer(run)

    def _preparation_ready(
        self, attempt: _PreparationAttempt, request: MediaDestinationRequest
    ) -> None:
        if not self._settle_preparation(attempt):
            return
        self._request = request
        self._prepare = None
        self._emit(PreparationStatus.READY)

    def _preparation_failed(self, attempt: _PreparationAttempt, error: str) -> None:
        if not self._settle_preparation(attempt):
            return
        self._emit(DestinationError(DestinationProblem.PREPARATION_FAILED, error.strip()))

    def _settle_preparation(self, attempt: _PreparationAttempt) -> bool:
        if self._attempt is not attempt:
            return False
        self._attempt = None
        if self._publish is not None:
            return True
        self._release_sources()
        return False

    def request_week(self, monday_text: str, force: bool) -> None:
        if self._publish is None:
            return
        if self._meeting is not None and self._meeting.monday != monday_text:
            self._close_meeting()
        monday = _parse_week(monday_text)
        self._publish_week(monday_text, monday)
        if monday is not None and self._publish is not None:
            self._operations.meetings.request_destination_week(monday, force=force)

    def refresh_week(self, monday_text: str) -> None:
        if self._publish is not None:
            self._publish_week(monday_text, _parse_week(monday_text))

    def _publish_week(self, monday_text: str, monday: date | None) -> None:
        targets = (
            self._operations.meetings.destination_targets(monday) if monday is not None else []
        )
        self._emit(WeekTargets(monday_text, targets))

    def download_meeting(self, pub_type: str, monday_text: str, force: bool) -> None:
        if self._publish is None or pub_type not in {"mwb", "wt"}:
            return
        monday = _parse_week(monday_text)
        if monday is not None:
            self._operations.meetings.prepare_destination_meeting(monday, pub_type, force=force)

    def choose_playlist(self, playlist_id: str, playlist_name: str) -> None:
        if self._publish is None:
            return
        self._close_meeting()
        placement_ref = self._operations.playlists.playlist_placement_ref(playlist_id)
        if placement_ref is None:
            self._emit(DestinationError(DestinationProblem.PLAYLIST_UNAVAILABLE))
            return
        self._offer_placement(PlaylistDestinationTarget(playlist_id, playlist_name), placement_ref)

    def choose_meeting(self, pub_type: str, monday_text: str) -> None:
        if self._publish is None:
            return
        self._close_meeting()
        monday = _parse_week(monday_text)
        if monday is None:
            self._emit(DestinationError(DestinationProblem.INVALID_WEEK))
            return

        session = self._operations.meetings.open_destination_session(monday, pub_type)
        if session is None or session.is_closed:
            self._emit(DestinationError(DestinationProblem.MEETING_NOT_READY))
            return

        def closed() -> None:
            if self._meeting is not None and self._meeting.session is session:
                self._release_meeting()
                self._emit(DestinationError(DestinationProblem.MEETING_UNAVAILABLE))

        self._meeting = _MeetingChoice(monday_text, pub_type, session, session.watch_closed(closed))
        placement_ref = None if self._request.select_import_contents else session.placement_ref()
        # Loading the placement can retire the session through a reentrant notification.
        if self._meeting is not None and self._meeting.session is session:
            target = MeetingDestinationTarget(monday_text, pub_type, "root", END_OF_LIST_INDEX)
            self._offer_placement(target, placement_ref)

    def _offer_placement(
        self, target: MediaDestinationTarget, placement_ref: Mapping[str, Any] | None
    ) -> None:
        options = (
            []
            if self._request.select_import_contents
            else build_media_placement_options(
                placement_ref,
                translate=self._translate_placement,
            )
        )
        self._emit(DestinationPlacement(target, options))

    def abandon_placement(self) -> None:
        self._close_meeting()

    def finish(self, selection: MediaDestinationSelection | None) -> None:
        """Retire the choice before any playback, import, or insertion can reenter."""
        if self._publish is None:
            return
        self._publish = None
        self._prepare = None
        if (
            selection is None
            and self._attempt is not None
            and self._attempt.started
            and self._release_playlist_sources is not None
        ):
            # The dialog is gone, but its request preparation can still read the sources.
            self._close_meeting()
            return
        self._attempt = None
        if (
            selection is not None
            and selection.action is MediaRouteAction.ADD
            and isinstance(selection.target, PlaylistDestinationTarget)
        ):
            try:
                self._close_meeting()
                self._hold_sources()
                self._add_to_playlist(selection.target)
            except BaseException:  # noqa: BLE001 - release if the route cannot acknowledge
                self._release_sources()
                raise
            return

        if selection is None:
            self._release_sources()
            self._close_meeting()
        elif selection.action is MediaRouteAction.PLAY:
            self._release_sources()
            self._close_meeting()
            if self._play is not None:
                self._play()
        elif isinstance(selection.target, MeetingDestinationTarget):
            self._add_to_meeting(selection.target)
        else:
            self._release_sources()
            self._close_meeting()

    def _add_to_playlist(self, target: PlaylistDestinationTarget) -> None:
        session = self._operations.playlists.open_playlist_destination(target)

        def report(result: PlaylistInsertResult) -> None:
            self._feedback.playlist_insertion(target, result, self._request.title)

        if session is None:
            self._release_sources()
            try:
                report(PlaylistInsertResult(target_valid=False))
            finally:
                self._complete(MediaDestinationOutcome(0, destination_accepted=False))
            return
        if self._request.select_import_contents:
            outcome = session.import_publications(self._import_paths(), report)
            self._release_sources(outcome.referenced_urls if outcome is not None else ())
            self._report_import(outcome)
            return

        def add_prepared(batch: PreparedMediaBatch) -> None:
            items = batch.items
            if not items:
                self._release_sources()
                self._complete(MediaDestinationOutcome(0))
                return

            def committed(result: PlaylistInsertResult) -> None:
                added = tuple(str(item["url"]) for item in result.added_items if item.get("url"))
                added_urls = set(added)
                urls = (*added, *(url for url in result.existing_reference_urls if url not in added_urls))
                retained = tuple(
                    str(item["url"]) for item in result.retained_items if item.get("url")
                )
                self._release_sources((*urls, *retained))
                try:
                    report(result)
                finally:
                    self._complete(MediaDestinationOutcome(
                        result.added_count,
                        urls,
                        batch.confirmed_sources(result.confirmed_item_indices),
                        result.target_valid,
                    ))

            try:
                session.add_items([dict(item) for item in items], committed)
            except BaseException:  # noqa: BLE001 - release the sources if submission raises
                self._release_sources()
                raise

        self._prepare_assets(add_prepared)

    def _hold_sources(self) -> None:
        if self._hold_playlist_sources is not None and self._release_playlist_sources is None:
            self._release_playlist_sources = self._hold_playlist_sources()

    def _release_sources(self, retained: tuple[str, ...] = ()) -> None:
        release = self._release_playlist_sources
        self._release_playlist_sources = None
        if release is not None:
            release(retained)

    def _add_to_meeting(self, target: MeetingDestinationTarget) -> None:
        choice = self._release_meeting()
        if choice is None:
            self._reject_expired_meeting()
            return
        session = choice.session
        if (choice.monday, choice.pub_type) != (
            target.monday,
            target.pub_type,
        ) or session.is_closed:
            session.close()
            self._reject_expired_meeting()
            return

        if self._request.select_import_contents:
            outcome = None
            try:
                self._hold_sources()
                outcome = session.import_publications(self._import_paths())
            finally:
                self._release_sources(outcome.referenced_urls if outcome is not None else ())
                session.close()
            self._report_import(outcome)
            return

        def add_prepared(batch: PreparedMediaBatch) -> None:
            if session.is_closed:
                self._reject_expired_meeting()
                return
            if not batch.items:
                self._release_sources()
                session.close()
                self._complete(MediaDestinationOutcome(0))
                return
            try:
                self._insert_in_meeting(session, target, batch)
            except BaseException:  # noqa: BLE001 - a failed submission owns no source hold
                self._release_sources()
                session.close()
                raise

        try:
            self._hold_sources()
            self._prepare_assets(add_prepared)
        except BaseException:  # noqa: BLE001 - close the meeting session if preparation raises before returning
            self._release_sources()
            session.close()
            raise

    def _insert_in_meeting(
        self, session: MeetingSession, target: MeetingDestinationTarget, batch: PreparedMediaBatch
    ) -> None:
        def inserted(result: MediaInsertResult | None) -> None:
            try:
                if result is None:
                    self._reject_expired_meeting()
                else:
                    urls = tuple(dict.fromkeys(
                        [str(item["url"]) for item in result.added_items if item.get("url")]
                        + list(result.existing_reference_urls)
                    ))
                    retained = tuple(str(item["url"]) for item in result.retained_items if item.get("url"))
                    self._release_sources((*urls, *retained))
                    accepted = result.target_valid and bool(result.added_count or result.duplicate_count)
                    if accepted:
                        self._feedback.meeting_insertion(result)
                    elif not result.storage_failed:
                        self._feedback.error(DestinationError(DestinationProblem.MEETING_INSERT_FAILED))
                    self._complete(MediaDestinationOutcome(
                        result.added_count, urls, batch.confirmed_sources(result.confirmed_item_indices),
                        destination_accepted=accepted,
                    ))
            finally:
                session.close()

        session.add_items([dict(item) for item in batch.items], target, inserted)

    def _reject_expired_meeting(self) -> None:
        self._release_sources()
        self._feedback.error(DestinationError(DestinationProblem.MEETING_UNAVAILABLE))
        self._complete(MediaDestinationOutcome(0, destination_accepted=False))

    def _prepare_assets(self, completed: Callable[[PreparedMediaBatch], None]) -> None:
        if not self._request.assets:
            self._feedback.error(DestinationError(DestinationProblem.NO_MEDIA))
            completed(PreparedMediaBatch())
            return

        def prepared(batch: PreparedMediaBatch) -> None:
            self._dispatch(lambda: completed(batch))

        self._operations.assets.prepare_destination_assets(list(self._request.assets), prepared)

    def _import_paths(self) -> list[str]:
        return [asset.import_path for asset in self._request.assets if asset.import_path]

    def _report_import(self, outcome: MediaDestinationOutcome | None) -> None:
        if outcome is not None:
            self._complete(
                replace(
                    outcome,
                    handled_sources=(
                        tuple(asset.source_id for asset in self._request.assets)
                        if outcome.destination_accepted
                        else ()
                    ),
                )
            )

    def _complete(self, outcome: MediaDestinationOutcome) -> None:
        if self._completed is not None:
            self._completed(outcome)

    def _emit(self, update: DestinationUpdate) -> None:
        if self._publish is not None:
            self._publish(update)

    def _release_meeting(self) -> _MeetingChoice | None:
        choice = self._meeting
        self._meeting = None
        if choice is not None:
            choice.unwatch()
        return choice

    def _close_meeting(self) -> None:
        choice = self._release_meeting()
        if choice is not None:
            choice.session.close()


def _parse_week(monday_text: str) -> date | None:
    try:
        return date.fromisoformat(monday_text)
    except ValueError:
        return None
