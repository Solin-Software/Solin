"""Shared native camera sources owned by the compositor preparation worker."""

import logging
import sys
from concurrent.futures import CancelledError, ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass
from threading import Event, Lock
from time import monotonic
from typing import Any

from solin.core.cameras import settings
from solin.core.cameras.diagnostics import CaptureError, CaptureIssue
from solin.core.cameras.discovery import discover
from solin.core.cameras.frames import FRAME_TIMEOUT, Frames
from solin.core.cameras.identity import device_key
from solin.core.cameras.modes import Mode
from solin.core.hosted_meeting import participant_video

from .runtime import MEDIA_SOURCE_ID, Runtime

type Key = tuple[str, str, str]


def _key(camera: dict) -> Key:
    if camera["kind"] == "local":
        return ("local", "", device_key(camera["deviceId"]))
    if camera["kind"] == "rtsp":
        return ("rtsp", camera["profileId"], camera["id"])
    if camera["kind"] == "participant" and participant_video.valid_slot(camera["slot"]):
        return ("participant", camera["profileId"], camera["id"])
    raise ValueError("Unknown camera type")


@dataclass(slots=True)
class _Capture:
    source: Any
    frames: Frames
    signature: tuple | None
    # Network settings contain credentials and must never enter this cache.
    local: dict | None
    size: tuple[int, int] | None
    lifetime: ExitStack


class Captures:
    """Consumers borrow sources. Only issue() is called from the graphics thread."""

    def __init__(self, runtime: Runtime):
        self._runtime = runtime
        self._sources: dict[Key, _Capture] = {}
        self._closed = False
        self._changes = Lock()
        self._recovery = ThreadPoolExecutor(max_workers=1, thread_name_prefix="camera-recovery")
        self._stop = Event()

    def issue(self, camera: dict) -> CaptureIssue | None:
        # Never acquire the preparation lock from the graphics thread.
        entry = self._sources.get(_key(camera))
        return entry.frames.issue() if entry else CaptureIssue.UNAVAILABLE

    def decoded(self, camera: dict) -> bool:
        entry = self._sources.get(_key(camera))
        return bool(entry and entry.frames.sequence)

    def get(self, camera: dict) -> Any:
        if self._closed:
            raise RuntimeError("Camera captures closed")
        try:
            return self._prepare(camera)
        except CaptureError:
            raise
        except Exception:  # noqa: BLE001 - native errors can echo the authenticated URI
            raise CaptureError(CaptureIssue.UNAVAILABLE) from None

    def _prepare(self, camera: dict) -> Any:
        key = _key(camera)
        if not key[2]:
            raise ValueError("Missing camera identity")
        local = key[0] == "local"
        mode = Mode(**camera["mode"]) if local and camera["mode"] else None
        if local:
            signature = (mode,)
        elif key[0] == "participant":
            signature = (camera["slot"],)
        else:
            signature = tuple(camera[k] for k in ("uri", "transport", "latency", "credentialRef"))
        with self._changes:
            current = self._sources.get(key)
            if current and current.signature == signature:
                return current.source
            if local:
                # Cache the requested signature. A later inventory refresh must not
                # restart an already configured Automatic capture.
                if mode is None and camera.get("automaticMode"):
                    mode = Mode(**camera["automaticMode"])
                kind, options = settings.local(camera["deviceId"], mode)
            elif key[0] == "participant":
                path = participant_video.ensure_sdp_file(camera["slot"])
                kind = MEDIA_SOURCE_ID
                options = participant_video.source_settings(path) | dict(
                    live_video_only=True, log_changes=False
                )
            else:
                if camera["credentialRef"]:
                    defaults = self._runtime.ob.get_source_defaults(MEDIA_SOURCE_ID)
                    if defaults is None:
                        raise CaptureError(CaptureIssue.DECODER)
                    try:
                        if not defaults.get_default_bool("private_live_input"):
                            raise CaptureError(CaptureIssue.DECODER)
                    finally:
                        defaults.release()
                kind, options = MEDIA_SOURCE_ID, settings.network(camera)
            size = (mode.width, mode.height) if mode else None
            if current:
                current.signature = None
                try:
                    current.frames.update(current.source, options, size)
                except Exception:  # noqa: BLE001 - discard driver details
                    raise CaptureError(CaptureIssue.UPDATE) from None
                current.signature = signature
                current.size = size
                current.local = options if local else None
                return current.source
            runtime = self._runtime
            if kind not in runtime.ob.enum_source_types():
                raise RuntimeError("Missing camera module")
            with ExitStack() as stack:
                source = runtime.ob.Source.create_private(kind, f"solin-camera-{len(self._sources)}", options)
                if source is None:
                    raise RuntimeError("Missing camera source")
                stack.callback(source.release)
                source.muted = True
                runtime.monitor(source, enabled=False)
                if not local:
                    runtime.lib.obs_source_set_async_unbuffered(source._ptr, True)
                try:
                    frames = Frames(runtime, source, size)
                except Exception:  # noqa: BLE001 - discard driver details
                    raise CaptureError(CaptureIssue.OBSERVATION) from None
                stack.callback(frames.close)
                self._sources[key] = _Capture(
                    source, frames, signature, options if local else None, size, stack.pop_all()
                )
                return source

    def release_participants(self, cameras: list[dict]) -> None:
        """Drain decoder destruction before reusing the same loopback ports."""
        with self._changes:
            for camera in cameras:
                entry = self._sources.pop(_key(camera), None)
                if entry:
                    entry.lifetime.close()
        if cameras:
            self._runtime.lib.obs_wait_for_destroy_queue()

    def retain(self, borrowed: set[int]) -> None:
        """Release unreferenced captures on the preparation worker, outside OBS graphics."""
        with self._changes:
            retired = [key for key, capture in self._sources.items() if id(capture.source) not in borrowed]
            with ExitStack() as cleanup:
                for key in retired:
                    entry = self._sources.pop(key)
                    entry.signature = None  # Invalidate queued reconnect attempts.
                    cleanup.callback(entry.lifetime.close)

    def reconcile(self) -> None:
        """Only DirectShow needs a restart. AVFoundation and V4L2 recover natively."""
        if self._closed or sys.platform != "win32":
            return
        self._stop.set()
        self._stop = Event()
        with self._changes:
            targets = {
                key[2]: (entry, entry.local, entry.frames.sequence)
                for key, entry in self._sources.items()
                if entry.local is not None
            }
        if targets:
            self._recovery.submit(self._recover, self._stop, targets)

    def _recover(self, stop: Event, targets: dict[str, tuple[_Capture, dict, int]]) -> None:
        # Enrollment is edge-triggered. Never replace a selector by friendly name.
        deadline = monotonic() + 30
        present: set[str] = set()
        for delay in (0, 1, 3):
            if monotonic() + delay >= deadline or stop.wait(delay):
                return
            try:
                present = {device_key(d["id"]) for d in discover(cancel=stop, deadline=deadline)}
            except CancelledError:
                return
            except (RuntimeError, TimeoutError):
                continue
            if present.issuperset(targets):
                break
        pending = present.intersection(targets)
        for backoff in (0, 1, 3):
            if not pending:
                return
            delay = backoff
            if backoff or not all(targets[key][0].frames.issue() for key in pending):
                delay += FRAME_TIMEOUT
            if monotonic() + delay >= deadline or stop.wait(delay):
                return
            for identifier in pending.copy():
                entry, options, sequence = targets[identifier]
                with self._changes:
                    if stop.is_set():
                        return
                    if entry.local is not options or entry.signature is None:
                        pending.remove(identifier)
                        continue
                    try:
                        if not entry.frames.update(entry.source, options, entry.size, stalled=sequence):
                            pending.remove(identifier)
                    except Exception:  # noqa: BLE001 - bounded retry after a driver failure
                        logging.warning("Camera reconnect failed")

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._stop.set()
        self._recovery.shutdown(wait=True, cancel_futures=True)
        self.retain(set())
