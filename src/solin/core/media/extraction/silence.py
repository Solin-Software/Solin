"""Bounded analysis of local playback files on one sidecar worker."""

import stat
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from time import monotonic

from .process import extract
from .protocol import ImagePolicy, SilenceWindow, TerminalSilence

ANALYSIS_BUDGET_S = 2.0
_CACHE_SIZE = 32


@dataclass(frozen=True, slots=True)
class SilenceJob:
    window: SilenceWindow
    future: Future[TerminalSilence | None]
    cancelled: Event

    def cancel(self) -> None:
        self.cancelled.set()
        self.future.cancel()


def _identity(path: Path) -> tuple[int, ...]:
    info = path.stat()
    if not stat.S_ISREG(info.st_mode):
        raise OSError("Analysis requires a regular file")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


class SilenceAnalyzer:
    """Only the worker touches the LRU. Never cache failed or interrupted reads."""

    def __init__(self) -> None:
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="terminal-audio")
        self._pending: list[SilenceJob] = []
        self._cache: OrderedDict[tuple[Path, tuple[int, ...], SilenceWindow], TerminalSilence] = OrderedDict()

    def submit(self, path: Path, window: SilenceWindow, deadline: float) -> SilenceJob:
        cancelled = Event()
        future = self._worker.submit(self._analyze, path, window, deadline, cancelled)
        job = SilenceJob(window, future, cancelled)
        self._pending = [item for item in self._pending if not item.future.done()]
        self._pending.append(job)
        return job

    def retire(self, release: Callable[[], None] | None) -> None:
        """A disabled monitor may still have a helper reading the retiring file."""
        pending, self._pending = self._pending, []
        for job in pending:
            job.cancel()
        if release:
            # All queued work was cancelled. At most one read can still be running.
            for job in pending:
                if job.future.running():
                    job.future.add_done_callback(lambda _: release())
                    return
            release()

    def _analyze(
        self, path: Path, window: SilenceWindow, deadline: float, cancelled: Event
    ) -> TerminalSilence | None:
        try:
            if cancelled.is_set() or monotonic() >= deadline:
                return None
            identity = _identity(path)
            if cancelled.is_set() or monotonic() >= deadline:
                return None
            key = path, identity, window
            if cached := self._cache.get(key):
                self._cache.move_to_end(key)
                return cached
            info = extract(
                path, policy=ImagePolicy.NONE, cancelled=cancelled.is_set, window=window, deadline=deadline
            )
            if info is None or info.terminal_silence is None or cancelled.is_set():
                return None
            if _identity(path) != identity or cancelled.is_set() or monotonic() >= deadline:
                return None
            self._cache[key] = info.terminal_silence
            if len(self._cache) > _CACHE_SIZE:
                self._cache.popitem(last=False)
            return info.terminal_silence
        except OSError:
            return None

    def close(self) -> None:
        self.retire(None)
        self._worker.shutdown(cancel_futures=True)
