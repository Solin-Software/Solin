"""Private, lazily scheduled preview on the shared OBS runtime."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from threading import Condition, Thread
from time import monotonic

from .. import protocol
from .player import Player
from .runtime import Runtime
from .surface import Surface


@dataclass(frozen=True, slots=True)
class TrimReply:
    message: dict


class TrimPreview:
    """One decoder worker. Never let preview open/seek block the live transport."""

    def __init__(self, runtime: Runtime, deliver: Callable[[TrimReply], None]):
        self._runtime = runtime
        self._deliver = deliver
        self._condition = Condition()
        self._pending: list[dict] = []
        self._latest = -1
        self._closed = False
        self._worker: Thread | None = None
        self._surface: Surface | None = None
        self._epoch = -1
        self._active = False
        self._binding = 0
        self._failure: tuple[int, str] | None = None

    def _release(self, epoch: int) -> None:
        self._deliver(TrimReply(dict(type="trim_released", epoch=epoch)))

    def submit(self, message: dict) -> None:
        epoch = message.get("epoch")
        action = message.get("operation")
        if type(epoch) is not int or epoch < 0:
            return
        with self._condition:
            if self._closed:
                return
            if action == "open":
                if epoch <= self._latest:
                    return
                self._latest = epoch
                if not self._worker:
                    self._worker = Thread(target=self._run, name="trim-preview")
                    self._worker.start()
            elif epoch != self._latest or action not in protocol.TRIM_CONTROLS:
                return
            for skipped in protocol.queue_trim(self._pending, message):
                if skipped.get("leased"):
                    self._release(skipped["epoch"])
            self._condition.notify()

    def _detach(self) -> None:
        self._binding = 0
        surface, self._surface = self._surface, None
        if surface:
            surface.close()

    def _bind(self, player: Player, message: dict) -> None:
        self._detach()
        binding = self._binding = message["binding"]

        def failed(reason: str) -> None:
            # A render callback must not remove itself or wait for native teardown.
            with self._condition:
                if self._binding == binding:
                    self._failure = binding, reason
                    self._condition.notify()

        if message["endpoint"]:
            try:
                self._surface = Surface(
                    self._runtime,
                    player.graph,
                    message["endpoint"],
                    message["width"],
                    message["height"],
                    failed,
                )
            except Exception:  # noqa: BLE001 - keep audio and timeline available
                logging.exception("Cannot configure trim preview")
                failed("surface_unavailable")
        player.set_rendering(player.graph.rendering)

    def _surface_failed(self, player: Player, binding: int, reason: str) -> None:
        self._detach()
        player.set_rendering(False)
        error = dict(type="trim_surface_error", epoch=self._epoch, binding=binding, error=reason)
        self._deliver(TrimReply(error))

    def _command(self, player: Player, message: dict) -> None:
        action = message["operation"]
        if action in ("open", "stop"):
            # A stop can supersede an open still waiting behind a native operation.
            self._epoch = message["epoch"]
            self._active = action == "open"
            self._detach()
            player.set_rendering(False)
        elif not self._active:
            # A late Play after EOF must never reopen a decoder without a lease.
            return
        if action == "preview":
            self._bind(player, message)
        elif action == "open":
            player.command(message | dict(type="open", volume=0.0, rate=1.0, monitorAudio=False))
        else:
            player.command(message | {"type": action})

    def _run(self) -> None:
        player = Player(self._runtime, on_release=self._release)
        due: float | None = None
        last = None
        try:
            while True:
                with self._condition:
                    timeout = None if due is None else max(0, due - monotonic())
                    self._condition.wait_for(
                        lambda: self._closed or bool(self._pending) or self._failure is not None, timeout
                    )
                    if self._closed:
                        break
                    commands, self._pending = self._pending, []
                    failure, self._failure = self._failure, None
                try:
                    for command in commands:
                        self._command(player, command)
                    if failure and failure[0] == self._binding:
                        self._surface_failed(player, *failure)
                    if due is not None and monotonic() >= due:
                        player.sample()
                        due = None
                except Exception:  # noqa: BLE001 - retire only this input
                    logging.exception("Trim preview failed")
                    player.fail()
                state = player.snapshot(self._epoch)
                if state != last:
                    if state["state"] in ("stopped", "ended", "error"):
                        self._active = False
                        self._detach()
                    elif state["videoWidth"] and (not last or not last["videoWidth"]):
                        player.set_rendering(player.graph.rendering)
                    self._deliver(TrimReply(state | {"type": "trim_state"}))
                    last = state
                interval = player.interval
                if interval is None:
                    due = None
                else:
                    deadline = monotonic() + interval
                    due = deadline if due is None else min(deadline, due)
        finally:
            self._detach()
            player.shutdown()
            player.graph.shutdown()

    def close(self) -> None:
        with self._condition:
            self._closed = True
            self._condition.notify()
        if self._worker:
            self._worker.join()
