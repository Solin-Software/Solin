"""The hosted meeting's remote-control page (``/<code>/r``), on Solin's side.

:class:`MeetingRemoteControl` is the meeting's
:class:`~solin.core.hosted_meeting.remote_control.RemoteControlHost`. It drives the same
adapters as the local-network remote (:class:`~.remote_backends.RemoteBackends`), with the
same command objects, checks and idempotency, limited to what the page offers:

* **media** — the current meeting's media and the playlists: play, pause, resume, stop; a
  small thumbnail of each video and image, for reference;
* **scenes** — as in Solin's scenes strip, choose the virtual camera's scene (the projection
  is left to Solin), turn the virtual camera on or off, start and stop recording Program; a
  still picture of each scene;
* **Timer** — start, stop and reset a part.

The view and the commands are used from the meeting's event loop (another thread): the
adapters' state stores are thread-safe, and commands reach the Qt thread through each
adapter's command bridge. Activation (:meth:`set_active`) happens on the Qt thread while a
meeting runs.
"""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import threading
from collections.abc import Callable
from datetime import date
from typing import Any

from PySide6.QtCore import QObject

from solin.core.hosted_meeting.remote_control import MAX_THUMBNAILS_PER_REQUEST, error_result
from solin.core.remote_control.media.contracts import (
    CatalogKind,
    CatalogNodeKind,
    CommandError,
    CommandType,
    PlayCommand,
    ProjectionSource,
    RemoteCommand,
    RemoteMediaKind,
    parse_projection_command,
)
from solin.core.remote_control.media.scenes import (
    SceneCommandSession,
    SceneOutput,
    SelectSceneCommand,
    parse_scene_command,
)
from solin.core.remote_control.media.state import ProjectionCommandSession
from solin.core.remote_control.timer.contracts import (
    ResetPartCommand,
    StartPartCommand,
    StopPartCommand,
    TimerCommandError,
    parse_timer_command,
)
from solin.core.remote_control.timer.state import TimerCommandSession

from .remote_backends import RemoteBackends

log = logging.getLogger(__name__)

OWNER = "hosted-meeting"
COMMAND_TIMEOUT_S = 10.0
PICTURE_TIMEOUT_S = 4.0
THUMBNAIL_TIMEOUT_S = 8.0
# Thumbnails are for reference only: small, to keep the traffic through the hub low.
THUMBNAIL_SIZE = (128, 72)
THUMBNAIL_QUALITY = 60
_THUMBNAIL_KINDS = frozenset({RemoteMediaKind.VIDEO, RemoteMediaKind.IMAGE})
_MEDIA_COMMANDS = frozenset({CommandType.PLAY, CommandType.PAUSE, CommandType.RESUME, CommandType.STOP})
_TIMER_COMMANDS = (StartPartCommand, StopPartCommand, ResetPartCommand)
# The hosted meeting's kinds, as the catalog names meeting types.
_MEETING_TYPES = {"midweek": "midweek", "weekend": "weekend"}


class MeetingRemoteControl(QObject):
    def __init__(
        self,
        backends: RemoteBackends,
        *,
        meeting_week_start: Callable[[], date],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._backends = backends
        self._week_start = meeting_week_start
        self._lock = threading.Lock()
        self._listeners: list[Callable[[], None]] = []
        self._active = False
        self._meeting_type = ""
        self._stopped = False
        self._media_commands = ProjectionCommandSession(backends.media.state)
        scenes = backends.scenes
        self._scene_commands = SceneCommandSession(scenes.operations.state) if scenes is not None else None
        self._timer_commands = TimerCommandSession(backends.timer.state)
        backends.media.snapshot_updated.connect(self._changed)
        backends.timer.snapshot_updated.connect(self._changed)
        if scenes is not None:
            scenes.snapshot_updated.connect(self._changed)

    # ── Qt thread ─────────────────────────────────────────────────────────

    def set_active(self, active: bool, meeting_kind: str = "") -> None:
        """A meeting runs (its remote devices may control Solin), or it ended."""

        if self._stopped:
            return
        with self._lock:
            self._active = bool(active)
            self._meeting_type = _MEETING_TYPES.get(meeting_kind, "") if active else ""
        if not active:
            self._backends.abort_pending_commands(OWNER)
        self._backends.set_active(OWNER, media=bool(active), timer=bool(active))
        self._changed()

    def stop(self) -> None:
        if self._stopped:
            return
        self.set_active(False)
        self._stopped = True

    def _changed(self) -> None:
        with self._lock:
            listeners = list(self._listeners)
        for listener in listeners:
            try:
                listener()
            except Exception:  # noqa: BLE001 - listener boundary
                log.debug("remote view listener failed", exc_info=True)

    # ── RemoteControlHost (any thread) ────────────────────────────────────

    def subscribe(self, callback: Callable[[], None]) -> Callable[[], None]:
        with self._lock:
            self._listeners.append(callback)

        def unsubscribe() -> None:
            with self._lock:
                if callback in self._listeners:
                    self._listeners.remove(callback)

        return unsubscribe

    @property
    def active(self) -> bool:
        with self._lock:
            return self._active and not self._stopped

    def view(self) -> dict[str, Any]:
        if not self.active:
            return {"media": None, "scenes": None, "timer": None}
        return {"media": self._media_view(), "scenes": self._scenes_view(), "timer": self._timer_view()}

    async def command(self, family: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.active:
            return error_result("unavailable", "Remote control is not available right now.")
        try:
            if family == "media":
                return await self._media_command(payload)
            if family == "scenes":
                return await self._scene_command(payload)
            if family == "timer":
                return await self._timer_command(payload)
        except (TypeError, ValueError):
            return error_result("invalid", "The command is not valid.")
        return error_result("invalid", "The command is not valid.")

    async def pictures(self) -> dict[str, str]:
        scenes = self._backends.scenes
        if not self.active or scenes is None:
            return {}
        operations = scenes.operations
        hub = operations.previews
        if hub is None:
            return {}
        scene_ids = tuple(scene_id for scene_id, _name in operations.state.snapshot().scenes)
        frames = await hub.capture(scene_ids, PICTURE_TIMEOUT_S)
        return {scene_id: "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")
                for scene_id, jpeg in frames.items()}

    async def thumbnails(self, items: list[dict[str, Any]]) -> dict[str, str]:
        """Small thumbnails of videos and images the page shows: ``{collectionId, nodeId,
        thumbnailId}`` items → thumbnail id → ``data:image/jpeg;base64,…``. Items that are not
        on the page, not a video or image, or whose thumbnail changed are left out."""

        if not self.active or not self._backends.media.is_ready:
            return {}
        collections = self._meeting_collections(self._backends.media.state.snapshot().catalog.collections)
        known: dict[tuple[str, str], tuple[str, str]] = {}   # (collection, node) → (source, thumbnail id)
        for collection in collections:
            source = (ProjectionSource.PLAYLIST if collection.kind is CatalogKind.PLAYLIST
                      else ProjectionSource.MEETING).value
            stack = list(collection.nodes)
            while stack:
                node = stack.pop()
                stack.extend(node.children)
                if (node.kind is CatalogNodeKind.MEDIA and node.thumbnail_id
                        and node.media_kind in _THUMBNAIL_KINDS):
                    known[(collection.id, node.id)] = (source, node.thumbnail_id)
        wanted: list[tuple[str, str, str, str]] = []
        for item in items[:MAX_THUMBNAILS_PER_REQUEST]:
            if not isinstance(item, dict):
                continue
            key = (str(item.get("collectionId") or ""), str(item.get("nodeId") or ""))
            entry = known.get(key)
            if entry is not None and entry[1] == item.get("thumbnailId"):
                wanted.append((entry[0], key[0], key[1], entry[1]))
        if not wanted:
            return {}
        media = self._backends.media
        gate = asyncio.Semaphore(3)

        async def one(source: str, collection_id: str, node_id: str) -> bytes | None:
            async with gate:
                data = await media.load_thumbnail(source, collection_id, node_id)
                return await asyncio.to_thread(_small_jpeg, data) if data else None

        try:
            results = await asyncio.wait_for(
                asyncio.gather(*(one(src, cid, nid) for src, cid, nid, _ in wanted), return_exceptions=True),
                THUMBNAIL_TIMEOUT_S,
            )
        except TimeoutError:
            return {}
        return {thumbnail_id: "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")
                for (_src, _cid, _nid, thumbnail_id), data in zip(wanted, results, strict=True)
                if isinstance(data, bytes) and data}

    # ── views ─────────────────────────────────────────────────────────────

    def _meeting_collections(self, collections: Any) -> list[Any]:
        """The current meeting's media (this week; its type when the meeting has one) and the
        playlists. Linked folders and other weeks stay on the local-network remote."""

        week = self._week_start()
        with self._lock:
            meeting_type = self._meeting_type
        this_week = [c for c in collections if c.kind is CatalogKind.MEETING and c.week_start == week]
        typed = [c for c in this_week if c.meeting_type is not None and c.meeting_type.value == meeting_type]
        meetings = typed or this_week
        playlists = [c for c in collections if c.kind is CatalogKind.PLAYLIST]
        return [*meetings, *playlists]

    def _media_view(self) -> dict[str, Any] | None:
        media = self._backends.media
        if not media.is_ready:
            return {"ready": False}
        snapshot = media.state.snapshot()
        playback = snapshot.playback
        origin = playback.origin
        return {
            "ready": True,
            "catalogRevision": snapshot.catalog.catalog_revision,
            "collections": [c.to_dict() for c in self._meeting_collections(snapshot.catalog.collections)],
            "playback": {
                "state": playback.state.value,
                "sessionId": playback.playback_session_id,
                "title": playback.title,
                "mediaKind": playback.media_kind.value if playback.media_kind else None,
                "origin": origin.to_dict() if origin is not None else None,
                "canPause": playback.capabilities.can_pause,
                "canResume": playback.capabilities.can_resume,
                "canStop": playback.capabilities.can_stop,
            },
        }

    def _scenes_view(self) -> dict[str, Any] | None:
        scenes = self._backends.scenes
        if scenes is None:
            return None
        snapshot = scenes.operations.state.snapshot().to_dict()
        recording = dict(snapshot.get("recording") or {})
        recording.pop("elapsedMs", None)   # the page counts from startedAtEpochMs
        snapshot["recording"] = recording
        snapshot.pop("previewEnabled", None)
        return snapshot

    def _timer_view(self) -> dict[str, Any] | None:
        state = self._backends.timer.state
        schedule = state.schedule
        live = state.live
        return {
            "scheduleRevision": schedule.schedule_revision,
            "weekLabel": schedule.week_label,
            "meetingType": schedule.meeting_type.value,
            "parts": [
                {
                    "id": part.id,
                    "number": part.display_number,
                    "title": part.title,
                    "section": part.section_header_title if part.show_section_header else "",
                    "plannedSeconds": part.planned_seconds,
                    "plannedLabel": part.planned_label,
                    "state": part.state.value,
                }
                for part in schedule.parts
            ],
            "live": {
                "active": live.active,
                "state": live.state.value,
                "direction": live.direction.value,
                "partId": live.active_part_id,
                "title": live.active_part_title,
                "plannedSeconds": live.planned_seconds,
                "elapsedSeconds": live.elapsed_seconds,
                "epochMs": live.server_epoch_ms,
            },
        }

    # ── commands ──────────────────────────────────────────────────────────

    def _playable(self, command: RemoteCommand) -> bool:
        """A play command names an item the page shows (not a linked folder, not another week)."""

        if not isinstance(command, PlayCommand):
            return True
        origin = command.origin
        if origin.source not in (ProjectionSource.MEETING, ProjectionSource.PLAYLIST):
            return False
        collections = self._meeting_collections(self._backends.media.state.snapshot().catalog.collections)
        return any(c.id == origin.collection_id for c in collections)

    async def _media_command(self, payload: dict[str, Any]) -> dict[str, Any]:
        command = parse_projection_command(payload)
        if command.type not in _MEDIA_COMMANDS or not self._playable(command):
            return error_result("forbidden", "This command is not available on this page.")
        session = self._media_commands
        decision = session.prepare(command)
        if not decision.should_execute:
            assert decision.result is not None
            return _result(decision.result)
        error = await self._run(self._backends.media.execute(command), _failed)
        result = session.complete_success(command) if error is None else session.complete_failure(command, error)
        return _result(result)

    async def _scene_command(self, payload: dict[str, Any]) -> dict[str, Any]:
        scenes = self._backends.scenes
        session = self._scene_commands
        if scenes is None or session is None:
            return error_result("unavailable", "Scenes are not available.")
        command = parse_scene_command(payload)
        if isinstance(command, SelectSceneCommand) and command.output is not SceneOutput.VIRTUAL_CAMERA:
            return error_result("forbidden", "This command is not available on this page.")
        decision = session.prepare(command)
        if not decision.should_execute:
            assert decision.result is not None
            return _result(decision.result)
        error = await self._run(scenes.operations.execute(command, lambda: self.active), _failed)
        result = session.complete_success(command) if error is None else session.complete_failure(command, error)
        return _result(result)

    async def _timer_command(self, payload: dict[str, Any]) -> dict[str, Any]:
        command = parse_timer_command(payload)
        if not isinstance(command, _TIMER_COMMANDS):
            return error_result("forbidden", "This command is not available on this page.")
        session = self._timer_commands
        decision = session.prepare(command)
        if not decision.should_execute:
            assert decision.result is not None
            return _result(decision.result)
        outcome = await self._run(self._backends.timer.execute(command), _timer_failed)
        if isinstance(outcome, TimerCommandError):
            result = session.complete_failure(command, outcome)
        else:
            result = session.complete_success(command)
        return _result(result)

    @staticmethod
    async def _run(operation: Any, on_timeout: Callable[[], Any]) -> Any:
        try:
            return await asyncio.wait_for(operation, COMMAND_TIMEOUT_S)
        except TimeoutError:
            return on_timeout()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - desktop command boundary
            log.exception("remote-control command failed")
            return on_timeout()


def _small_jpeg(data: bytes) -> bytes | None:
    from PIL import Image, UnidentifiedImageError

    try:
        with Image.open(io.BytesIO(data)) as source:
            source.draft("RGB", THUMBNAIL_SIZE)
            image = source.convert("RGB")
    except (OSError, UnidentifiedImageError, ValueError):
        return None
    image.thumbnail(THUMBNAIL_SIZE, Image.Resampling.LANCZOS)
    out = io.BytesIO()
    image.save(out, "JPEG", quality=THUMBNAIL_QUALITY, optimize=True)
    return out.getvalue()


def _failed() -> CommandError:
    from solin.core.remote_control.media.contracts import CommandErrorCode

    return CommandError(CommandErrorCode.FAILED, "The command could not be completed.")


def _timer_failed() -> TimerCommandError:
    from solin.core.remote_control.timer.contracts import TimerCommandErrorCode

    return TimerCommandError(TimerCommandErrorCode.FAILED, "The timer command could not be completed.")


def _result(result: Any) -> dict[str, Any]:
    """A command result as the page reads it: ok, and the error's code and message."""

    data = result.to_dict()
    error = data.get("error")
    if isinstance(error, dict):
        error = {"code": str(error.get("code") or "failed"), "message": str(error.get("message") or "")}
    else:
        error = None
    return {"ok": bool(data.get("ok")), "error": error}
