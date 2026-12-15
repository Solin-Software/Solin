"""Supervised libobs process. Only the control thread writes protocol messages."""

import logging
import sys
from dataclasses import dataclass
from queue import Empty, SimpleQueue
from threading import Thread
from time import monotonic
from typing import BinaryIO

from solin.core.media import protocol

from .player import Player
from .preview import Preview
from .runtime import Runtime


@dataclass(frozen=True)
class _PreviewError:
    binding: int
    reason: str


type _Inbox = SimpleQueue[dict | _PreviewError | None]


def _read(stream: BinaryIO, inbox: _Inbox) -> None:
    try:
        while message := protocol.read_message(stream):
            if message["type"] == "shutdown":
                break
            inbox.put(message)
    except (EOFError, OSError, ValueError, RecursionError):
        logging.exception("Invalid control stream")
    finally:
        inbox.put(None)


class Control:
    def __init__(self, runtime: Runtime, output: BinaryIO):
        self._player = Player(runtime)
        self._output = output
        self._inbox: _Inbox = SimpleQueue()
        self._preview: Preview | None = None
        self._binding: int | None = None
        self._epoch = -1
        self._last: dict | None = None

    def _send(self, message: dict) -> None:
        protocol.write_message(self._output, message)

    def _detach(self) -> None:
        if self._preview is not None:
            self._binding = None
            self._preview.close()
            self._preview = None
            self._player.set_preview(False)

    def _bind(self, message: dict) -> None:
        self._detach()
        endpoint = message["endpoint"]
        if not endpoint:
            return
        binding = message["binding"]
        if type(binding) is not int or binding <= 0:
            raise ValueError("Invalid preview binding")
        self._binding = binding
        try:
            self._preview = Preview(
                self._player.runtime,
                self._player.graph.resolve,
                lambda error: self._inbox.put(_PreviewError(binding, error)),
            )
            self._player.set_preview(True)
            self._preview.bind(endpoint, message["width"], message["height"])
        except Exception as exc:  # noqa: BLE001 - a publisher failure must not interrupt audio
            logging.exception("Cannot configure preview")
            self._send(dict(type="preview_error", epoch=self._epoch, binding=binding, error=str(exc)))
            self._detach()

    def _dispatch(self, message: dict) -> None:
        action = message["type"]
        if action == "ping":
            self._send({"type": "pong"})
            return
        epoch = message.get("epoch")
        if type(epoch) is not int or epoch < 0:
            return
        if action == "open" and epoch > self._epoch:
            self._detach()
            self._epoch = epoch
        elif action == "open" or epoch != self._epoch:
            return
        if action == "preview":
            self._bind(message)
            return
        try:
            self._player.command(message)
        except Exception:  # noqa: BLE001 - reject failed commands without poisoning subsequent opens
            logging.exception("Media command failed")
            self._player.fail()

    def _publish(self) -> None:
        if self._epoch < 0:
            return
        state = self._player.snapshot(self._epoch)
        if state["state"] in ("stopped", "ended", "error"):
            self._detach()
        if state != self._last:
            self._send(state)
            self._last = state

    def run(self, stream: BinaryIO) -> None:
        reader = Thread(target=_read, args=(stream, self._inbox), name="media-input", daemon=True)
        reader.start()
        due: float | None = None
        try:
            while True:
                # A continuous stream of controls must not postpone native acknowledgements or EOF.
                interval = self._player.interval
                timeout = None
                if interval is None:
                    due = None
                else:
                    now = monotonic()
                    due = min(due, now + interval) if due is not None else now + interval
                    timeout = due - now
                try:
                    if timeout is not None and timeout <= 0:
                        raise Empty
                    event = self._inbox.get(timeout=timeout)
                except Empty:
                    due = None
                    try:
                        self._player.sample()
                    except Exception:  # noqa: BLE001 - decoder errors are terminal for this input
                        logging.exception("Playback failed")
                        self._player.fail()
                else:
                    if event is None:
                        break
                    if isinstance(event, _PreviewError):
                        if event.binding == self._binding:
                            self._send(
                                dict(
                                    type="preview_error",
                                    epoch=self._epoch,
                                    binding=event.binding,
                                    error=event.reason,
                                )
                            )
                            self._detach()
                        continue
                    self._dispatch(event)
                self._publish()
        finally:
            try:
                self._detach()
            finally:
                self._player.close()


def main() -> int:
    with protocol.reserve_protocol_stream() as output:
        try:
            runtime = Runtime()
            runtime.start()
        except Exception as exc:  # noqa: BLE001 - report missing or incompatible runtimes to the supervisor
            logging.exception("Cannot start media runtime")
            protocol.write_message(
                output, dict(type="hello", version=protocol.VERSION, available=False, error=str(exc))
            )
            return 1
        try:
            protocol.write_message(
                output, dict(type="hello", version=protocol.VERSION, available=True, error="")
            )
            Control(runtime, output).run(sys.stdin.buffer)
        finally:
            runtime.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
