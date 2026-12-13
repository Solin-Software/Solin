"""Leases and bounded removal retries for temporary media sources."""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable, Iterable
from pathlib import Path
from threading import Condition, RLock, Thread
from time import monotonic
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from solin.core.media.profile_store import ProfileMediaStore

log = logging.getLogger(__name__)

_RETRY_DELAYS_SECONDS = (0.5, 1.0, 2.0, 4.0, 8.0)


class TemporaryMediaSources:
    """Retire owned sources only after their references and leases are gone.

    Changes to references use the same lock as deletion. The reference lookup
    and store must remain usable after the caller's session has closed.
    """

    def __init__(
        self,
        store: ProfileMediaStore,
        *,
        is_referenced: Callable[[str], bool],
        lock: RLock,
    ) -> None:
        self._store = store
        self._is_referenced = is_referenced
        self._changed = Condition(lock)
        self._owned: set[str] = set()
        self._holds: Counter[str] = Counter()
        self._pending: dict[str, tuple[float, int]] = {}
        self._retry_running = False

    def track(self, paths: Iterable[str]) -> None:
        with self._changed:
            self._owned.update(paths)

    def acquire(self, path: str) -> Callable[[], None] | None:
        with self._changed:
            if path not in self._owned:
                return None
            release = self.hold((path,))
        return lambda: release(())

    def hold(self, paths: tuple[str, ...]) -> Callable[[tuple[str, ...]], None]:
        with self._changed:
            held = self._owned.intersection(paths)
            self._holds.update(held)
            for path in held:
                self.cancel_retry(path)

        def release(retained: tuple[str, ...]) -> None:
            with self._changed:
                if not held:
                    return
                transferred = held.intersection(retained)
                self._owned.difference_update(transferred)
                unheld = []
                for path in held:
                    self._holds[path] -= 1
                    if self._holds[path] == 0:
                        del self._holds[path]
                        unheld.append(path)
                held.clear()
                self.discard_unused(unheld)

        return release

    def cancel_retry(self, path: str) -> None:
        with self._changed:
            if self._pending.pop(path, None) is not None:
                self._changed.notify()

    def discard_unused(self, paths: Iterable[str] | None = None) -> None:
        with self._changed:
            now = monotonic()
            for path in tuple(self._owned) if paths is None else paths:
                if self._remove_if_unused(path):
                    self.cancel_retry(path)
                elif path not in self._pending:
                    self._schedule_retry(path, 0, now)
            if self._pending and not self._retry_running:
                # Native owners may release on a worker after Qt teardown. The
                # daemon also lets app exit proceed if an external reader persists.
                worker = Thread(target=self._run_retries, name="temporary-media-removal", daemon=True)
                self._retry_running = True
                try:
                    worker.start()
                except RuntimeError:
                    self._retry_running = False
                    log.warning("Could not start temporary media removal worker", exc_info=True)

    def _remove_if_unused(self, path: str) -> bool:
        if path not in self._owned or self._holds[path] or self._is_referenced(path):
            return True
        try:
            if not self._store.remove_file(path):
                Path(path).lstat()
                return False
        except FileNotFoundError:
            pass
        except OSError:
            return False
        self._owned.discard(path)
        return True

    def _schedule_retry(self, path: str, attempt: int, now: float) -> None:
        if attempt == len(_RETRY_DELAYS_SECONDS):
            self._pending.pop(path)
            log.warning("Could not remove temporary media after retries: %s", path)
        else:
            self._pending[path] = (now + _RETRY_DELAYS_SECONDS[attempt], attempt)
            self._changed.notify()

    def _run_retries(self) -> None:
        with self._changed:
            try:
                while self._pending:
                    now = monotonic()
                    delay = min(due for due, _attempt in self._pending.values()) - now
                    if delay > 0:
                        self._changed.wait(delay)
                        continue
                    for path, (due, attempt) in tuple(self._pending.items()):
                        if due <= now:
                            if self._remove_if_unused(path):
                                self._pending.pop(path)
                            else:
                                self._schedule_retry(path, attempt + 1, now)
            finally:
                self._retry_running = False
