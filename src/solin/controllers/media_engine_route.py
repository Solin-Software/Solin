"""Route media playback through the libobs scene-engine sidecar.

Media files are decoded by the sidecar's ``ffmpeg_source``: the frames are
composited straight into the content slot and never shipped as BGRA. This adapts
the small transport vocabulary the :class:`~solin.core.media.playback.MediaController`
needs onto the scene-engine control protocol (``open_media`` / ``control_media`` /
``set_media_properties``), turning percents and actions into engine requests.

Playback state arrives asynchronously as ``media_playback_state`` events.
Opening also returns its acknowledgement future so the controller can handle
a request that fails before any playback state arrives.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from concurrent.futures import Future
from functools import partial
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from PySide6.QtCore import QObject, Qt, Signal, Slot

from solin.core.media.qt_contracts import MediaCloseResult
from solin.core.scenes.media_control import MEDIA_SLOT_FOREGROUND, MediaControlAction
from solin.core.scenes.process_engine import (
    SceneEngineCommandRejectedError,
    SceneEngineRequestTimeoutError,
)

if TYPE_CHECKING:
    from solin.core.scenes.engine import SceneEngineAck

log = logging.getLogger(__name__)

_DEFAULT_DEADLINE_MS = 4000
_RETRYABLE_CLOSE_ERRORS = frozenset({"media_close_failed", "deadline_exceeded"})
_RETRYABLE_AUDIO_ACTIVITY_ERRORS = frozenset({"deadline_exceeded", "runtime_unavailable"})


class SceneEngineMediaRoute(QObject):
    """Adapts MediaController transport calls onto the scene-engine media protocol."""

    _audio_activity_update_finished = Signal(str, bool, object)

    def __init__(
        self,
        engine: Any,
        *,
        deadline_ms: int = _DEFAULT_DEADLINE_MS,
        slot: int = 0,
        presentation_id: Callable[[], int | None] | None = None,
    ) -> None:
        super().__init__()
        self._engine = engine
        self._deadline_ms = deadline_ms
        self._slot = int(slot)
        self._presentation_id = presentation_id
        self._monitor_audio_activity = False
        self._audio_activity_synced = True
        self._audio_activity_request_id: str | None = None
        self._audio_activity_update_finished.connect(
            self._complete_audio_activity_update, Qt.ConnectionType.QueuedConnection,
        )

    def is_ready(self) -> bool:
        """True when the sidecar is READY to accept media commands."""
        from solin.core.scenes.engine import SceneEngineStatus

        try:
            return self._engine.health.status == SceneEngineStatus.READY
        except Exception:  # noqa: BLE001 - health probe is best-effort
            return False

    @staticmethod
    def _request_id(tag: str) -> str:
        return f"media-{tag}-{uuid4().hex}"

    def _watch(self, future: Future, tag: str) -> None:
        def _log(done: Future) -> None:
            try:
                done.result()
            except Exception:  # noqa: BLE001 - transport is best-effort
                log.debug("engine media %s request failed", tag, exc_info=True)

        try:
            future.add_done_callback(_log)
        except Exception:  # noqa: BLE001 - defensive; a plain value is fine too
            log.debug("could not attach media engine done-callback", exc_info=True)

    def open(
        self,
        path: str,
        *,
        is_local_file: bool,
        autoplay: bool,
        volume_percent: int,
        speed_percent: int,
        trim_start_ms: int,
        trim_end_ms: int,
        source_released: Callable[[], None] | None = None,
    ) -> tuple[str, Future[SceneEngineAck]]:
        request_id = self._request_id("open")
        options = {"source_released": source_released} if source_released is not None else {}
        return self._engine.open_media(
            path,
            is_local_file=is_local_file,
            autoplay=autoplay,
            volume_percent=volume_percent,
            speed_percent=speed_percent,
            trim_start_ms=trim_start_ms,
            trim_end_ms=trim_end_ms,
            monitor_audio_activity=self._monitor_audio_activity,
            slot=self._slot,
            content_media_epoch=(self._presentation_id() if self._presentation_id is not None else None),
            request_id=request_id,
            deadline_ms=self._deadline_ms,
            **options,
        )

    def _send_control(
        self, action: MediaControlAction, *, position_ms: int = 0,
        source_id: str | None = None,
    ) -> Future[SceneEngineAck]:
        options = {"source_id": source_id} if source_id is not None else {}
        return self._engine.control_media(
            action,
            position_ms=position_ms,
            slot=self._slot,
            request_id=self._request_id(action.value),
            deadline_ms=self._deadline_ms,
            **options,
        )

    def _control(self, action: MediaControlAction, *, position_ms: int = 0) -> None:
        self._watch(self._send_control(action, position_ms=position_ms), action.value)

    def play(self) -> None:
        self._control(MediaControlAction.PLAY)

    def pause(self) -> None:
        self._control(MediaControlAction.PAUSE)

    def stop(self) -> None:
        self._control(MediaControlAction.STOP)

    def restart(self) -> None:
        self._control(MediaControlAction.RESTART)

    def seek(self, position_ms: int) -> None:
        self._control(MediaControlAction.SEEK, position_ms=max(0, int(position_ms)))

    def close(self, source_id: str) -> Future[MediaCloseResult]:
        outcome: Future[MediaCloseResult] = Future()

        def failed(error: Exception) -> None:
            if isinstance(error, SceneEngineCommandRejectedError):
                result = MediaCloseResult(error.error_code, error.error_code in _RETRYABLE_CLOSE_ERRORS)
            else:
                log.debug("engine media close request failed", exc_info=True)
                result = MediaCloseResult(
                    type(error).__name__, isinstance(error, (OSError, SceneEngineRequestTimeoutError)),
                )
            outcome.set_result(result)

        def complete(done: Future[SceneEngineAck]) -> None:
            try:
                ack = done.result()
            except Exception as error:  # noqa: BLE001 - the close outcome can be unknown
                failed(error)
            else:
                error_code = ack.error_code
                outcome.set_result(MediaCloseResult(error_code, error_code in _RETRYABLE_CLOSE_ERRORS))

        try:
            future = self._send_control(MediaControlAction.CLOSE, source_id=source_id)
        except Exception as error:  # noqa: BLE001 - dispatch can fail before creating a future
            failed(error)
        else:
            future.add_done_callback(complete)
        return outcome

    def set_audio_activity_enabled(self, enabled: bool) -> None:
        if self._slot != MEDIA_SLOT_FOREGROUND:
            return
        if self._monitor_audio_activity == enabled and (
            self._audio_activity_synced or self._audio_activity_request_id is not None
        ):
            return
        self._monitor_audio_activity = enabled
        self._audio_activity_synced = False
        self._audio_activity_request_id = None
        self._send_audio_activity_update(may_retry=True)

    def _send_audio_activity_update(self, *, may_retry: bool) -> None:
        if not self.is_ready():
            return
        request_id = self._request_id("audio-activity")
        self._audio_activity_request_id = request_id
        completion = self._engine.set_media_audio_activity(
            self._monitor_audio_activity, request_id=request_id, deadline_ms=self._deadline_ms,
        )
        # Process completions on the same thread as settings changes and opens.
        completion.add_done_callback(partial(self._audio_activity_update_finished.emit, request_id, may_retry))

    @Slot(str, bool, object)
    def _complete_audio_activity_update(
        self, request_id: str, may_retry: bool, completion: Future[SceneEngineAck],
    ) -> None:
        if request_id != self._audio_activity_request_id:
            return
        self._audio_activity_request_id = None
        try:
            ack = completion.result()
        except SceneEngineRequestTimeoutError:
            error_code = "deadline_exceeded"
        except SceneEngineCommandRejectedError as error:
            error_code = error.error_code
        except Exception:  # noqa: BLE001 - engine transport errors leave the update unconfirmed
            log.debug("engine media audio-activity request failed", exc_info=True)
            return
        else:
            if ack.applied:
                self._audio_activity_synced = True
                return
            error_code = ack.error_code
        if may_retry and error_code in _RETRYABLE_AUDIO_ACTIVITY_ERRORS:
            self._send_audio_activity_update(may_retry=False)
        else:
            log.debug("engine media audio-activity update not confirmed: %s", error_code)

    def set_properties(self, *, volume_percent: int, speed_percent: int) -> None:
        self._watch(
            self._engine.set_media_properties(
                volume_percent=volume_percent,
                speed_percent=speed_percent,
                slot=self._slot,
                request_id=self._request_id("props"),
                deadline_ms=self._deadline_ms,
            ),
            "props",
        )
