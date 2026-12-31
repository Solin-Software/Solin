"""Window sources owned by the scene preparation worker."""

from contextlib import ExitStack
from typing import Any

from . import window_capture
from .runtime import Runtime

type Key = tuple[str, frozenset[tuple[str, str | bool]]]


class WindowSources:
    """Keep different capture settings alive independently through edits and transitions."""

    def __init__(self, runtime: Runtime):
        self._runtime = runtime
        self._sources: dict[Key, Any] = {}

    def acquire(self, profile: str, windows: dict[str, dict]) -> dict[str, Any]:
        result = {}
        unavailable: set[Key] = set()
        for layer_id, settings in windows.items():
            options = frozenset((k, v) for k, v in settings.items() if k != "label")
            key = profile, options
            if key in unavailable:
                continue
            if key not in self._sources:
                try:
                    self._sources[key] = window_capture.create_source(self._runtime, settings)
                except RuntimeError:
                    # Retry only on a subsequent configuration. Never forward native target details.
                    unavailable.add(key)
                    continue
            result[layer_id] = self._sources[key]
        return result

    def retain(self, borrowed: set[int]) -> None:
        with ExitStack() as cleanup:
            for key, source in list(self._sources.items()):
                if id(source) not in borrowed:
                    cleanup.callback(self._sources.pop(key).release)
