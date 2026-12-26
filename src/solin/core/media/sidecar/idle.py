"""One stable idle scene shared by all views, with edge-triggered live playback."""

import logging
from collections.abc import Callable
from concurrent.futures import CancelledError
from threading import Event, Lock, Thread
from typing import Any

from .idle_media import Decoder, Preparation, first_frame
from .runtime import Runtime


class IdleProducer:
    """Prepare and close on workers. Only the control thread changes live demand.

    Set on_error before preparation to enqueue asynchronous failures from the
    decoder worker. The scene keeps its original still until replaced or closed.
    """

    def __init__(self, runtime: Runtime, path: str, kind: str):
        if kind not in ("image", "video"):
            raise ValueError("Unsupported idle media kind")
        self._runtime = runtime
        self._path = path
        self._video = kind == "video"
        self.on_error: Callable[[str], None] = lambda _reason: None
        self.source: Any = None  # Borrowed by the graph until detached.
        self._scene: Any = None
        self._still: Any = None
        self._still_item: Any = None
        self._playing_item: Any = None
        self._decoder = Decoder(runtime)
        self._lifetime = Lock()
        self._closed = Event()
        self._wake = Event()
        self._stop: Event | None = None
        self._worker: Thread | None = None

    def prepare(self, cancelled: Event) -> None:
        request = Preparation(self._closed, cancelled)
        with self._lifetime:
            request.check()
            if self._still is not None or self._decoder.native is not None:
                raise RuntimeError("Idle producer already prepared")
            ob = self._runtime.ob
            if not self._video:
                request.check_file(self._path)
                # Persistent images load synchronously at creation. A deferred
                # file update would instead decode the file on the video thread.
                self._still = ob.Source.create_private(
                    "image_source", "solin-idle-image", {"file": self._path, "unload": False}
                )
                request.check()
                if not self._still.width or not self._still.height:
                    raise ValueError("Cannot decode idle image")
                self.source = self._still
                return
            self._decoder.open(self._path, request)
            self._still = first_frame(self._runtime, self._decoder.native, request)
            self._scene = ob.Scene.create_private("solin-idle")
            source = self._scene.as_source()
            # A fixed 16:9 inner canvas would letterbox twice on other outputs.
            # Load dimensions before adding items: OBS scene load clears its children.
            source.update({"custom_size": True, "cx": self._still.width, "cy": self._still.height})
            self._runtime.lib.obs_source_load(source._ptr)
            self._still_item = self._scene.add(self._still)
            worker = Thread(target=self._run, name="idle-decoder", daemon=True)
            worker.start()
            self._worker = worker
            request.check()
            self.source = source

    def _atomic(self, change: Callable[[], None]) -> None:
        """Serialize only item changes with scene rendering, never decoder work."""
        ffi = self._runtime.ffi
        errors: list[BaseException] = []

        @ffi.callback("obs_scene_atomic_update_func")
        def apply(_data: Any, _scene: Any) -> None:
            try:
                change()
            except BaseException as exc:  # noqa: BLE001 - propagate outside the C callback
                errors.append(exc)

        self._runtime.lib.obs_scene_atomic_update(self._scene._ptr, apply, ffi.NULL)
        if errors:
            raise errors[0]

    def set_live(self, live: bool) -> None:
        if not self._video or self.source is None or self._closed.is_set():
            return
        if live and self._stop is None:
            self._stop = Event()
            self._wake.set()
        elif not live and self._stop is not None:
            self._leave()

    def _leave(self) -> None:
        # Invalidate the exact request under the same lock as reveal. A rapid
        # return cannot expose a later frame or revive the outgoing decoder.
        def hide() -> None:
            if self._playing_item is not None:
                self._still_item.visible = True
                self._playing_item.remove()
                self._playing_item.release()
                self._playing_item = None
            stop, self._stop = self._stop, None
            if stop is not None:
                stop.set()

        self._atomic(hide)

    def _run(self) -> None:
        try:
            while True:
                self._wake.wait()
                self._wake.clear()
                if self._closed.is_set():
                    return
                stop = self._stop
                if stop is None:
                    continue
                self._play(stop)
                self._decoder.close()
                if self._closed.is_set():
                    return
                # Native seeks have no first-frame acknowledgement. Retire
                # before reopening and leave the immutable preview untouched.
                request = Preparation(self._closed)
                self._runtime.lib.obs_wait_for_destroy_queue()
                self._decoder.open(self._path, request)
                native = self._decoder.native
                if (native.width, native.height) != (self._still.width, self._still.height):
                    raise ValueError("Idle video dimensions changed")
        except CancelledError:
            return
        except Exception:  # noqa: BLE001 - report worker failures without replacing the shared scene
            if not self._closed.is_set():
                logging.exception("Cannot play idle video")
                self.on_error("idle_unavailable")
        finally:
            if not self._closed.is_set():
                try:
                    self._decoder.close()
                except Exception:  # noqa: BLE001 - close retries with callback ownership intact
                    logging.exception("Cannot release failed idle decoder")

    def _play(self, stop: Event) -> None:
        def reveal() -> None:
            if not stop.is_set():
                item = self._scene.add(self._decoder.native)
                try:
                    self._still_item.visible = False
                except BaseException:
                    item.remove()
                    item.release()
                    raise
                self._playing_item = item

        self._decoder.restart(stop)
        self._atomic(reveal)
        stop.wait()
        if self._stop is stop:
            # A looping source must never reach EOF while live.
            self._leave()
            raise RuntimeError("Idle video ended unexpectedly")
        self._decoder.native.media_play_pause(True)

    def close(self) -> None:
        self._closed.set()
        with self._lifetime:
            self.source = None
            if self._worker is not None:
                self._leave()
                self._wake.set()
                self._worker.join()
                self._worker = None
            self._decoder.close()
            if self._still_item is not None:
                self._still_item.remove()
                self._still_item.release()
                self._still_item = None
            if self._scene is not None:
                self._scene.release()
                self._scene = None
            if self._still is not None:
                self._still.release()
                self._still = None
