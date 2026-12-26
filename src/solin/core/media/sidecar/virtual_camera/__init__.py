"""Main-mix virtual camera supervised by the sidecar control heartbeat."""

import logging
import sys
from contextlib import ExitStack
from time import monotonic

from ..runtime import Runtime
from .health import Observe, OutputFailure

_RETRY_DELAYS = (0.5, 1.0, 2.0)
_STABLE_SECONDS = 10.0


def _open(runtime: Runtime, stack: ExitStack) -> Observe:
    if sys.platform == "win32":
        from .windows import open_windows

        return open_windows(runtime, stack)
    if sys.platform == "darwin":
        from .native import open_cmio

        return open_cmio(stack)
    if sys.platform.startswith("linux"):
        from .native import open_v4l2

        return open_v4l2(runtime, stack)
    raise RuntimeError("Unsupported virtual camera platform")


class VirtualCamera:
    """One start request survives rehydration until an explicit stop."""

    def __init__(self, runtime: Runtime) -> None:
        self._runtime = runtime
        self._stack = ExitStack()
        self._observe: Observe | None = None
        self._state = "off"
        self.error = ""
        self._attempt = 0
        self._retry_at = 0.0
        self._ready_since: float | None = None

    def start(self) -> None:
        if self._state == "off":
            self._attempt = 0
            self._launch()

    def _launch(self) -> None:
        self._ready_since = None
        self.error = ""
        try:
            self._observe = _open(self._runtime, self._stack)
        except Exception:  # noqa: BLE001 - optional native plugins may fail independently of playback
            logging.exception("Cannot open virtual camera")
            self._recover("virtual_camera_unavailable")
        else:
            self._state = "starting"

    def poll(self) -> str:
        now = monotonic()
        if self._state == "recovering" and now >= self._retry_at:
            self._attempt += 1
            self._launch()
        elif self._observe is not None:
            try:
                ready = self._observe(now)
            except OutputFailure as failure:
                self._recover(str(failure))
            except Exception:  # noqa: BLE001 - native observation must not interrupt the heartbeat
                logging.exception("Cannot observe virtual camera")
                self._recover("output_observation_failed")
            else:
                self._state = "ready" if ready else "starting"
                if not ready:
                    self._ready_since = None
                elif self._ready_since is None:
                    self._ready_since = now
                elif now - self._ready_since >= _STABLE_SECONDS:
                    self._attempt = 0
        return self._state

    def _recover(self, error: str) -> None:
        self._release()
        self.error = error
        if self._attempt == len(_RETRY_DELAYS):
            self._state = "failed"
        else:
            self._state = "recovering"
            self._retry_at = monotonic() + _RETRY_DELAYS[self._attempt]
        logging.warning("Virtual camera %s after attempt %d: %s", self._state, self._attempt + 1, error)

    def _release(self) -> None:
        self._observe = None
        try:
            self._stack.close()
        except Exception:  # noqa: BLE001 - ExitStack has attempted all native releases
            logging.exception("Cannot close virtual camera")

    def stop(self) -> None:
        self._release()
        self._state = "off"
        self.error = ""

    def close(self) -> None:
        self.stop()
