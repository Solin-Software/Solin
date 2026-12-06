"""Cancellable, bounded analysis for the current local playback source."""

from __future__ import annotations

import logging
import stat
import threading
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from .media_extract import (
    ImagePolicy,
    MediaExtractCancelled,
    MediaExtractError,
    MediaExtractRequest,
    MediaExtractService,
    TerminalSilence,
    TerminalSilenceRequest,
)

log = logging.getLogger(__name__)

ANALYSIS_BUDGET_S = 2.0
_CACHE_SIZE = 32


@dataclass(frozen=True, slots=True)
class TerminalSilenceJob:
    window: TerminalSilenceRequest
    result: Future[TerminalSilence | None]
    _cancelled: threading.Event

    def cancel(self) -> None:
        self._cancelled.set()
        self.result.cancel()


@dataclass(frozen=True, slots=True)
class _FileIdentity:
    device: int
    inode: int
    size: int
    modified_ns: int
    changed_ns: int

    @classmethod
    def read(cls, path: Path) -> _FileIdentity:
        info = path.stat()
        if not stat.S_ISREG(info.st_mode):
            raise OSError("Audio analysis requires a regular file")
        return cls(info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


class TerminalSilenceAnalyzer:
    """One worker and a small cache, owned by the media playback sidecar."""

    def __init__(self, *, service: MediaExtractService | None = None) -> None:
        self._service = service or MediaExtractService(max_concurrent=1, timeout=ANALYSIS_BUDGET_S)
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="solin-terminal-audio")
        self._cache: OrderedDict[
            tuple[Path, _FileIdentity, TerminalSilenceRequest], TerminalSilence
        ] = OrderedDict()

    def submit(self, source: str, window: TerminalSilenceRequest) -> TerminalSilenceJob:
        cancelled = threading.Event()
        result = self._worker.submit(self._analyze, source, window, cancelled)
        return TerminalSilenceJob(window, result, cancelled)

    def _analyze(
        self, source: str, window: TerminalSilenceRequest, cancelled: threading.Event,
    ) -> TerminalSilence | None:
        try:
            path = Path(source).resolve(strict=True)
            identity = _FileIdentity.read(path)
            key = path, identity, window
            if cancelled.is_set():
                return None
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
                return cached
            result = self._service.extract(
                MediaExtractRequest(
                    str(path), ImagePolicy.NONE, require_title=False, require_duration=False,
                    terminal_silence=window,
                ),
                cancel=cancelled,
            ).terminal_silence
            if result is None or cancelled.is_set() or _FileIdentity.read(path) != identity:
                return None
            self._cache[key] = result
            if len(self._cache) > _CACHE_SIZE:
                self._cache.popitem(last=False)
            return result
        except MediaExtractCancelled:
            return None
        except (OSError, RuntimeError, ValueError) as error:
            code = error.failure.code if isinstance(error, MediaExtractError) else type(error).__name__
            log.debug("Terminal silence analysis was inconclusive (%s)", code)
            return None

    def close(self) -> None:
        self._worker.shutdown(wait=False, cancel_futures=True)
        self._service.close()
        self._worker.shutdown(wait=True)
