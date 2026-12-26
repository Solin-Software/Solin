"""Publish prepared idle assets independently of foreground playback and its clock."""

import logging
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from threading import Event

from .graph import Graph
from .idle import IdleProducer
from .runtime import Runtime

_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class Prepared:
    revision: int
    future: Future[IdleProducer | None]


@dataclass(frozen=True)
class IdleFailure:
    source: IdleProducer
    reason: str


class IdleChannel:
    """Serialize native preparation and retirement outside the OBS control and render loops."""

    def __init__(
        self,
        runtime: Runtime,
        graph: Graph,
        notify: Callable[[Prepared | IdleFailure], None],
        send: Callable[[dict], None],
    ):
        self._runtime = runtime
        self._graph = graph
        self._notify = notify
        self._send = send
        self._worker = ThreadPoolExecutor(1, thread_name_prefix="idle-source")
        self._pending: dict[Future[IdleProducer | None], Event] = {}
        self._revision = 0
        self._confirmed = 0
        self._current: IdleProducer | None = None
        self._key = ("", "")
        self._wanted = self._key
        self._live = False

    def _ack(self, revision: int, error: str = "") -> None:
        self._send(dict(type="idle_applied", revision=revision, error=error))

    def request(self, message: dict) -> None:
        revision = message.get("revision")
        if type(revision) is not int or not 0 < revision < 2**31:
            return
        path, kind = message.get("path"), message.get("kind")
        if not isinstance(path, str) or not (
            (kind == "" and not path)
            or (
                kind in ("image", "video")
                and len(path) <= 4096
                and Path(path).is_absolute()
                and "://" not in path
                and not any(ord(c) < 32 for c in path)
            )
        ):
            self._ack(revision, "invalid_source")
            return
        if revision <= self._revision:
            self._ack(revision, "stale_revision")
            return
        self._revision = revision
        for pending, token in self._pending.items():
            token.set()
            pending.cancel()
        self._wanted = path, kind
        if self._wanted == self._key:
            self._confirmed = revision
            self._ack(revision)
            return
        cancel = Event()
        future = self._worker.submit(self._prepare, path, kind, cancel)
        self._pending[future] = cancel
        future.add_done_callback(lambda result: self._notify(Prepared(revision, result)))

    def _prepare(self, path: str, kind: str, cancel: Event) -> IdleProducer | None:
        if not path:
            return None
        producer = IdleProducer(self._runtime, path, kind)
        try:
            producer.prepare(cancel)
        except BaseException:
            self._dispose(producer)
            raise
        return producer

    @staticmethod
    def _dispose(source: IdleProducer) -> None:
        try:
            source.on_error = lambda _reason: None
            source.close()
        except Exception:  # noqa: BLE001 - continue draining other native owners
            _LOG.exception("Cannot retire idle source")

    def finish(self, event: Prepared) -> None:
        cancelled = self._pending.pop(event.future).is_set()
        if cancelled:
            self._ack(event.revision, "superseded")
            if (
                not event.future.cancelled()
                and not event.future.exception()
                and (unused := event.future.result())
            ):
                self._worker.submit(self._dispose, unused)
            return
        source = None
        try:
            source = event.future.result()
            if source and self._wanted[1] == "video":
                source.on_error = lambda reason: self._notify(IdleFailure(source, reason))
            self._graph.replace_idle(source.source if source else None, static=self._wanted[1] != "video")
        except Exception as exc:  # noqa: BLE001 - an invalid replacement must preserve the current scene
            _LOG.warning("Idle preparation failed", exc_info=True)
            if source:
                self._worker.submit(self._dispose, source)
            self._ack(event.revision, getattr(exc, "error_code", "idle_unavailable"))
            return
        if self._current:
            self._worker.submit(self._dispose, self._current)
        self._confirmed = event.revision
        self._current = source
        self._key = self._wanted
        self._live = False
        self._ack(event.revision)
        self.reconcile()

    def reconcile(self) -> None:
        if self._current and self._key[1] == "video" and self._live != self._graph.idle_live:
            self._live = self._graph.idle_live
            try:
                self._current.set_live(self._live)
            except Exception:  # noqa: BLE001 - a failing background must not stop foreground audio
                _LOG.exception("Cannot change idle video demand")
                self.failed(IdleFailure(self._current, "idle_unavailable"))

    def failed(self, event: IdleFailure) -> None:
        if event.source is not self._current:
            return
        self._graph.replace_idle(None, static=True)
        self._worker.submit(self._dispose, event.source)
        self._current = None
        self._key = ("", "")
        self._live = False
        self._send(dict(type="idle_failed", revision=self._confirmed, error=event.reason))

    def close(self) -> None:
        for future, cancel in self._pending.items():
            cancel.set()
            future.cancel()
        self._worker.shutdown(wait=True)
        for future in self._pending:
            if not future.cancelled() and not future.exception() and (candidate := future.result()):
                self._dispose(candidate)
        self._pending.clear()
        if self._current:
            self._dispose(self._current)
            self._current = None
