"""PTZ contracts, cooperative cancellation and bounded camera execution."""

from __future__ import annotations

import asyncio
import math
import threading
import time
from collections.abc import Callable, Coroutine, Mapping
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol

from .model import (
    CameraPreset,
    OnvifPtzBinding,
    PtzBinding,
    PtzProtocol,
    ViscaIpPtzBinding,
    ViscaSerialPtzBinding,
    validate_axis,
    validate_text,
)


class PtzExecutionError(RuntimeError):
    def __init__(self, error_code: str) -> None:
        validate_text(error_code, 128)
        super().__init__(error_code)
        self.error_code = error_code


class PtzCancelledError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class PtzCredentials:
    username: str = field(repr=False)
    password: str = field(repr=False)

    def __post_init__(self) -> None:
        validate_text(self.username, 256)
        if not isinstance(self.password, str) or not 1 <= len(self.password) <= 1024 or "\0" in self.password:
            raise ValueError("Invalid PTZ password")


class PtzCredentialResolver(Protocol):
    def resolve(self, credential_ref: str) -> PtzCredentials | None: ...


class PtzCancellation:
    """Wake synchronous waiters and interrupt pending async I/O from any thread."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._tasks: set[asyncio.Task[Any]] = set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def cancel(self) -> None:
        with self._lock:
            if self.cancelled:
                return
            self._event.set()
            for task in self._tasks:
                task.get_loop().call_soon_threadsafe(task.cancel)

    def wait(self, timeout: float) -> bool:
        return self._event.wait(max(0.0, timeout))

    def raise_if_cancelled(self) -> None:
        if self.cancelled:
            raise PtzCancelledError

    async def run[T](self, operation: Callable[[], Coroutine[Any, Any, T]], timeout: float) -> T:
        with self._lock:
            self.raise_if_cancelled()
            if timeout <= 0 or not math.isfinite(timeout):
                raise TimeoutError
            task = asyncio.create_task(operation())
            self._tasks.add(task)
        try:
            async with asyncio.timeout(timeout):
                result = await task
            self.raise_if_cancelled()
            return result
        except asyncio.CancelledError:
            self.raise_if_cancelled()
            raise
        finally:
            with self._lock:
                self._tasks.remove(task)


class PtzRecallStatus(StrEnum):
    SUCCEEDED = "succeeded"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"
    FAILED = "failed"
    BUSY = "busy"


class PtzControlKind(StrEnum):
    MOVE = "move"
    STOP = "stop"
    STORE_PRESET = "store_preset"
    CREATE_PRESET = "create_preset"


def _check_request(request: PtzRecallRequest | PtzControlRequest) -> None:
    if not request.request_id or not request.camera_source_id:
        raise ValueError("Missing PTZ request identity")
    if not isinstance(request.binding, (OnvifPtzBinding, ViscaIpPtzBinding, ViscaSerialPtzBinding)):
        raise TypeError("Invalid PTZ binding")
    if not isinstance(request.deadline_monotonic, float) or not math.isfinite(request.deadline_monotonic):
        raise TypeError("Expected a monotonic deadline")
    if request.preset is not None and request.preset.camera_source_id != request.camera_source_id:
        raise ValueError("Preset belongs to another camera")


@dataclass(frozen=True, slots=True)
class PtzRecallRequest:
    request_id: str
    camera_source_id: str
    binding: PtzBinding
    preset: CameraPreset
    deadline_monotonic: float

    def __post_init__(self) -> None:
        _check_request(self)
        if not isinstance(self.preset, CameraPreset):
            raise ValueError("Missing PTZ preset")

    def remaining_seconds(self, clock: Callable[[], float] = time.monotonic) -> float:
        return max(0.0, self.deadline_monotonic - clock())


@dataclass(frozen=True, slots=True)
class PtzControlRequest:
    request_id: str
    camera_source_id: str
    binding: PtzBinding
    kind: PtzControlKind
    deadline_monotonic: float
    pan: float = 0.0
    tilt: float = 0.0
    zoom: float = 0.0
    preset: CameraPreset | None = None
    preset_name: str = ""

    def __post_init__(self) -> None:
        _check_request(self)
        if not isinstance(self.kind, PtzControlKind):
            raise TypeError("Invalid PTZ command")
        for value in (self.pan, self.tilt, self.zoom):
            validate_axis(value)
        if any((self.pan, self.tilt, self.zoom)) != (self.kind is PtzControlKind.MOVE):
            raise ValueError("Only movement accepts and requires velocity")
        if (self.preset is not None) != (self.kind is PtzControlKind.STORE_PRESET):
            raise ValueError("Only store accepts and requires a preset")
        if self.kind is PtzControlKind.CREATE_PRESET:
            validate_text(self.preset_name, 120)
        elif self.preset_name:
            raise ValueError("Only create accepts a preset name")

    def remaining_seconds(self, clock: Callable[[], float] = time.monotonic) -> float:
        return max(0.0, self.deadline_monotonic - clock())


@dataclass(frozen=True, slots=True)
class PtzRecallResult:
    request_id: str
    camera_source_id: str
    preset_id: str
    status: PtzRecallStatus
    error_code: str = ""

    @property
    def succeeded(self) -> bool:
        return self.status is PtzRecallStatus.SUCCEEDED


@dataclass(frozen=True, slots=True)
class PtzControlResult:
    request_id: str
    camera_source_id: str
    kind: PtzControlKind
    status: PtzRecallStatus
    error_code: str = ""
    preset_token: str = ""

    @property
    def succeeded(self) -> bool:
        return self.status is PtzRecallStatus.SUCCEEDED


class PtzAdapter(Protocol):
    @property
    def protocol(self) -> PtzProtocol: ...

    def recall(self, request: PtzRecallRequest, cancellation: PtzCancellation) -> None: ...

    def control(self, request: PtzControlRequest, cancellation: PtzCancellation) -> str | None: ...


@dataclass(slots=True)
class _WorkBase[Request: (PtzControlRequest, PtzRecallRequest), Result: (PtzControlResult, PtzRecallResult)]:
    request: Request
    future: Future[Result]
    cancellation: PtzCancellation = field(default_factory=PtzCancellation)
    reason: str = ""

    @property
    def kind(self) -> PtzControlKind | None:
        return self.request.kind if isinstance(self.request, PtzControlRequest) else None

    def cancel(self, reason: str) -> None:
        self.reason = reason
        # Cancelling UI interest in a stop must never cancel the physical stop.
        if self.kind is not PtzControlKind.STOP:
            self.cancellation.cancel()

    def resolve(self, status: PtzRecallStatus, code: str = "", token: str = "") -> None:
        # Future callbacks may synchronously submit work, cancel or close the executor.
        if not self.future.running() and not self.future.set_running_or_notify_cancel():
            return
        if self.reason:
            status, code, token = PtzRecallStatus.CANCELLED, self.reason, ""
        self.future.set_result(self.result(status, code, token))

    def result(self, status: PtzRecallStatus, code: str, token: str) -> Result:
        raise NotImplementedError


class _Recall(_WorkBase[PtzRecallRequest, PtzRecallResult]):
    def result(self, status: PtzRecallStatus, code: str, token: str) -> PtzRecallResult:
        request = self.request
        return PtzRecallResult(request.request_id, request.camera_source_id, request.preset.id, status, code)


class _Control(_WorkBase[PtzControlRequest, PtzControlResult]):
    def result(self, status: PtzRecallStatus, code: str, token: str) -> PtzControlResult:
        request = self.request
        return PtzControlResult(
            request.request_id, request.camera_source_id, request.kind, status, code, token
        )


type _Work = _Recall | _Control


@dataclass(slots=True)
class _Lane:
    running: _Work | None = None
    job: Future[None] | None = None
    stop: _Work | None = None
    pending: _Work | None = None
    moving: PtzBinding | None = None
    timer: threading.Timer | None = None

    def interrupt(self, reason: str, discarded: list[_Work], *, urgent: bool = True) -> None:
        if self.running and self.running.kind is not PtzControlKind.STOP:
            self.running.cancel(reason)
            # A queued renewal must not delay a stop behind other cameras.
            if urgent and self.job and self.job.cancel():
                discarded.append(self.running)
                self.running = None
                self.job = None
        if self.pending:
            self.pending.cancel(reason)
            discarded.append(self.pending)
            self.pending = None

    def disarm(self) -> None:
        if self.timer:
            self.timer.cancel()
            self.timer = None


class PtzExecutor:
    """Serialize each camera, retaining one stop and the latest intent behind it."""

    def __init__(
        self,
        adapters: Mapping[PtzProtocol, PtzAdapter],
        *,
        request_id_factory: Callable[[], str],
        clock: Callable[[], float] = time.monotonic,
        maximum_parallel_cameras: int = 4,
        maximum_camera_lanes: int = 16,
    ) -> None:
        if any(key != adapter.protocol for key, adapter in adapters.items()):
            raise ValueError("Mismatched PTZ adapter")
        if not 1 <= maximum_parallel_cameras <= maximum_camera_lanes:
            raise ValueError("Invalid PTZ capacity")
        self._adapters = dict(adapters)
        self._request_id = request_id_factory
        self._clock = clock
        self._limit = maximum_camera_lanes
        self._workers = ThreadPoolExecutor(maximum_parallel_cameras, thread_name_prefix="solin-ptz")
        self._stops = ThreadPoolExecutor(
            min(4, maximum_parallel_cameras), thread_name_prefix="solin-ptz-stop"
        )
        self._lanes: dict[str, _Lane] = {}
        self._lock = threading.Lock()
        self._closed = False

    def _deadline(self, timeout_ms: int, minimum: int = 100) -> float:
        if type(timeout_ms) is not int or not minimum <= timeout_ms <= 60_000:
            raise ValueError("Invalid PTZ timeout")
        return self._clock() + timeout_ms / 1000

    def recall(
        self, *, camera_source_id: str, binding: PtzBinding, preset: CameraPreset, timeout_ms: int
    ) -> Future[PtzRecallResult]:
        request = PtzRecallRequest(
            self._request_id(), camera_source_id, binding, preset, self._deadline(timeout_ms, 1)
        )
        future: Future[PtzRecallResult] = Future()
        self._enqueue(_Recall(request, future))
        return future

    def move(
        self,
        *,
        camera_source_id: str,
        binding: PtzBinding,
        pan: float = 0.0,
        tilt: float = 0.0,
        zoom: float = 0.0,
        timeout_ms: int = 1500,
        deadman_ms: int = 750,
    ) -> Future[PtzControlResult]:
        if type(deadman_ms) is not int or not 100 <= deadman_ms <= 5000:
            raise ValueError("Invalid PTZ deadman timeout")
        request = PtzControlRequest(
            self._request_id(),
            camera_source_id,
            binding,
            PtzControlKind.MOVE,
            self._deadline(timeout_ms),
            pan,
            tilt,
            zoom,
        )
        return self._control(request, deadman_ms)

    def stop(
        self, *, camera_source_id: str, binding: PtzBinding, timeout_ms: int = 1500
    ) -> Future[PtzControlResult]:
        return self._control(
            PtzControlRequest(
                self._request_id(), camera_source_id, binding, PtzControlKind.STOP, self._deadline(timeout_ms)
            )
        )

    def store_preset(
        self, *, camera_source_id: str, binding: PtzBinding, preset: CameraPreset, timeout_ms: int = 3000
    ) -> Future[PtzControlResult]:
        return self._control(
            PtzControlRequest(
                self._request_id(),
                camera_source_id,
                binding,
                PtzControlKind.STORE_PRESET,
                self._deadline(timeout_ms),
                preset=preset,
            )
        )

    def create_preset(
        self, *, camera_source_id: str, binding: PtzBinding, name: str, timeout_ms: int = 3000
    ) -> Future[PtzControlResult]:
        return self._control(
            PtzControlRequest(
                self._request_id(),
                camera_source_id,
                binding,
                PtzControlKind.CREATE_PRESET,
                self._deadline(timeout_ms),
                preset_name=name,
            )
        )

    def _control(self, request: PtzControlRequest, deadman_ms: int = 0) -> Future[PtzControlResult]:
        future: Future[PtzControlResult] = Future()
        self._enqueue(_Control(request, future), deadman_ms)
        return future

    def _enqueue(self, work: _Work, deadman_ms: int = 0) -> None:
        camera = work.request.camera_source_id
        replaced = []
        with self._lock:
            if self._closed:
                work.cancel("ptz_executor_closed")
                replaced.append(work)
            elif camera not in self._lanes and len(self._lanes) >= self._limit:
                work.resolve(PtzRecallStatus.BUSY, "ptz_camera_lane_limit")
                return
            else:
                lane = self._lanes.setdefault(camera, _Lane())
                replaced = self._queue(camera, lane, work, deadman_ms)
        for item in replaced:
            item.resolve(PtzRecallStatus.CANCELLED)

    def _queue(self, camera: str, lane: _Lane, work: _Work, deadman_ms: int) -> list[_Work]:
        reason = "ptz_recall_superseded" if work.kind is None else "ptz_command_superseded"
        replaced = []
        lane.interrupt(
            reason, replaced, urgent=work.kind is PtzControlKind.STOP or bool(lane.moving and not deadman_ms)
        )
        lane.disarm()
        if work.kind is PtzControlKind.STOP:
            if lane.stop:
                lane.stop.cancel(reason)
                replaced.append(lane.stop)
            lane.stop = work
        else:
            # A preset or a changed endpoint must not strand the previous continuous move.
            if lane.moving and (not deadman_ms or lane.moving != work.request.binding):
                self._ensure_stop(camera, lane)
            lane.pending = work
        if deadman_ms:
            timer = threading.Timer(deadman_ms / 1000, lambda: self._expire(camera, timer))
            timer.daemon = True
            lane.timer = timer
            timer.start()
        self._start(camera, lane)
        return replaced

    def _ensure_stop(self, camera: str, lane: _Lane) -> None:
        if lane.moving and not lane.stop and not (lane.running and lane.running.kind is PtzControlKind.STOP):
            request = PtzControlRequest(
                self._request_id(), camera, lane.moving, PtzControlKind.STOP, self._deadline(1000)
            )
            lane.stop = _Control(request, Future())

    def _start(self, camera: str, lane: _Lane) -> None:
        if lane.running:
            return
        if lane.stop:
            lane.running, lane.stop = lane.stop, None
        elif lane.pending:
            lane.running, lane.pending = lane.pending, None
        else:
            if not lane.moving:
                lane.disarm()
                del self._lanes[camera]
            return
        pool = self._stops if lane.running.kind is PtzControlKind.STOP else self._workers
        lane.job = pool.submit(self._execute, camera, lane, lane.running)

    def _expire(self, camera: str, timer: threading.Timer) -> None:
        with self._lock:
            lane = self._lanes.get(camera)
            if not lane or lane.timer is not timer:
                return
            lane.timer = None
            discarded = []
            lane.interrupt("ptz_command_superseded", discarded)
            self._ensure_stop(camera, lane)
            self._start(camera, lane)
        for work in discarded:
            work.resolve(PtzRecallStatus.CANCELLED)

    def cancel(self, future: Future[PtzRecallResult] | Future[PtzControlResult]) -> None:
        with self._lock:
            for camera, lane in self._lanes.items():
                if lane.stop and lane.stop.future is future:
                    lane.stop.cancel("ptz_recall_cancelled")
                    return
                if lane.running and lane.running.future is future:
                    lane.running.cancel("ptz_recall_cancelled")
                    if lane.running.kind is PtzControlKind.STOP or not lane.job or not lane.job.cancel():
                        return
                    item, lane.running, lane.job = lane.running, None, None
                    self._start(camera, lane)
                    break
                if lane.pending and lane.pending.future is future:
                    item, lane.pending = lane.pending, None
                    break
            else:
                return
        item.resolve(PtzRecallStatus.CANCELLED, "ptz_recall_cancelled")

    def close(self) -> None:
        discarded = []
        stops = []
        with self._lock:
            if self._closed:
                return
            self._closed = True
            for camera, lane in tuple(self._lanes.items()):
                lane.disarm()
                lane.interrupt("ptz_executor_closed", discarded)
                self._ensure_stop(camera, lane)
                self._start(camera, lane)
                if lane.stop:
                    stops.append(lane.stop.future)
                elif lane.running and lane.running.kind is PtzControlKind.STOP:
                    stops.append(lane.running.future)
            self._shutdown_if_idle()
        for work in discarded:
            work.resolve(PtzRecallStatus.CANCELLED, "ptz_executor_closed")
        if stops:
            wait(stops, timeout=1.0)

    def _shutdown_if_idle(self) -> None:
        if self._closed and not self._lanes:
            self._workers.shutdown(wait=False)
            self._stops.shutdown(wait=False)

    def _execute(self, camera: str, lane: _Lane, work: _Work) -> None:
        request = work.request
        claimed = work.future.set_running_or_notify_cancel()
        with self._lock:
            if claimed and not work.reason and work.kind is PtzControlKind.MOVE:
                lane.moving = request.binding
        if claimed or work.kind is PtzControlKind.STOP:
            status, code, token = self._perform(work)
        else:
            status, code, token = PtzRecallStatus.CANCELLED, "", ""
        with self._lock:
            if work.kind is PtzControlKind.STOP and (status is PtzRecallStatus.SUCCEEDED or self._closed):
                lane.moving = None
            lane.running = None
            lane.job = None
            self._start(camera, lane)
            self._shutdown_if_idle()
        if claimed:
            work.resolve(status, code, token)

    def _perform(self, work: _Work) -> tuple[PtzRecallStatus, str, str]:
        request = work.request
        recall = isinstance(request, PtzRecallRequest)
        try:
            work.cancellation.raise_if_cancelled()
            if not request.remaining_seconds(self._clock):
                raise TimeoutError
            adapter = self._adapters.get(request.binding.protocol)
            if adapter is None:
                raise PtzExecutionError("ptz_protocol_unavailable")
            token = ""
            if isinstance(request, PtzRecallRequest):
                adapter.recall(request, work.cancellation)
            else:
                if not hasattr(adapter, "control"):
                    raise PtzExecutionError("ptz_control_unsupported")
                returned = adapter.control(request, work.cancellation)
                if request.kind is PtzControlKind.CREATE_PRESET:
                    if not returned:
                        raise PtzExecutionError("ptz_preset_token_missing")
                    validate_text(returned, 512)
                    token = returned
                elif request.preset:
                    token = returned or request.preset.remote_token
            if not request.remaining_seconds(self._clock):
                raise TimeoutError
            return PtzRecallStatus.SUCCEEDED, "", token
        except PtzCancelledError:
            return PtzRecallStatus.CANCELLED, work.reason, ""
        except TimeoutError:
            return PtzRecallStatus.TIMED_OUT, "ptz_recall_timeout" if recall else "ptz_control_timeout", ""
        except PtzExecutionError as exc:
            return PtzRecallStatus.FAILED, exc.error_code, ""
        except Exception:  # noqa: BLE001 - settle the future without disclosing transport or vault details.
            return PtzRecallStatus.FAILED, "ptz_recall_failed" if recall else "ptz_control_failed", ""
