"""Serialized scene preparation, separate from control IPC and OBS render callbacks."""

import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import Lock

from .graph import Graph
from .scene_previews import PreviewSampler


@dataclass(frozen=True)
class SceneReply:
    message: dict


class SceneCommands:
    """The sender admits a single edit at a time and coalesces pending pointer motion."""

    def __init__(
        self,
        graph: Graph,
        deliver: Callable[[SceneReply], None],
        *,
        windows: Callable[[], tuple[list[dict], bool]] | None = None,
    ):
        self._graph = graph
        self._windows = windows
        self._deliver = deliver
        self._serial = 0
        self._last_command = 0
        self._previews: PreviewSampler | None = None
        self._events = Lock()
        self._configuring = False
        self._changed = False
        graph.on_sizes_changed = self._resized
        graph.on_retire = self._retire
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="scene-prepare")

    def _resized(self) -> None:
        # Graphics callbacks only wake the control loop. Never write to IPC here.
        with self._events:
            if self._configuring:
                self._changed = True
            else:
                self._status()

    def _status(self) -> None:
        self._deliver(SceneReply(dict(type="scene_status", serial=self._serial)))

    def _preview(self, preview: dict) -> None:
        self._deliver(SceneReply(dict(type="scene_status", preview=preview)))

    def _retire(self) -> None:
        self._deliver(SceneReply(dict(type="retire_captures")))

    def retire(self) -> None:
        self._pool.submit(self._graph.retire_captures)

    def submit(self, message: dict) -> None:
        if message["serial"] <= self._last_command:
            # Replayed selections and drafts must not replace a newer session or subscription.
            return
        self._last_command = message["serial"]
        self._pool.submit(self._apply, message)

    def _apply(self, message: dict) -> None:
        result: dict = dict(type="scene_result", serial=message["serial"], command=message["type"], error="")
        if message["type"] == "window_choices":
            # Use the same worker as capture creation. A failed scan must never change live routes.
            try:
                if self._windows is None:
                    raise RuntimeError("Window discovery unavailable")
                result["choices"], result["wgcAvailable"] = self._windows()
            except PermissionError:
                result["error"] = "screen_permission"
            except Exception:  # noqa: BLE001 - isolate native discovery and keep window titles private
                result["error"] = "window_choices"
            self._deliver(SceneReply(result))
            return
        # Retirement can outlast a short transition. Queue its edge after the result
        # so an older snapshot cannot restore protection for a finished transition.
        with self._events:
            self._configuring = True
        try:
            match message["type"]:
                case "scenes":
                    if self._previews and not message.get("previewToken"):
                        self._previews.close()
                        self._previews = None
                    result.update(self._graph.configure(message))
                    if message.get("previewToken"):
                        if self._previews is None:
                            self._previews = PreviewSampler(self._graph.preview, self._preview)
                        self._previews.configure(self._graph.preview_subscription())
                case "scene_draft":
                    self._graph.draft(message["layer"])
                    result.update(self._graph.routes())
                case "image_draft":
                    self._graph.image_draft(message["imageDrafts"])
                case "cameras_changed":
                    result.update(self._graph.reconcile())
        except Exception:  # noqa: BLE001 - isolate the failed edit from foreground playback
            logging.exception("Scene command failed")
            result["error"] = "composition"
            if self._previews and message["type"] == "scenes":
                self._previews.close()
                self._previews = None
            result.update(self._graph.status())
        with self._events:
            if message["type"] == "scenes":
                self._serial = message["serial"]
            self._deliver(SceneReply(result))
            self._configuring = False
            if self._changed:
                self._changed = False
                self._status()

    def close(self) -> None:
        self._pool.shutdown(wait=True, cancel_futures=True)
        if self._previews:
            self._previews.close()
