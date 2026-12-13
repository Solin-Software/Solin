"""Microphone authorization shared by the desktop and scene sidecar."""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable
from typing import Any, Literal

log = logging.getLogger(__name__)


def _avfoundation() -> Any | None:
    # PyObjC resolves these framework symbols dynamically.
    if sys.platform == "darwin":
        import AVFoundation

        return AVFoundation
    return None


def microphone_access() -> Literal["granted", "undetermined", "denied"]:
    try:
        av = _avfoundation()
        if av is not None:
            status = av.AVCaptureDevice.authorizationStatusForMediaType_(av.AVMediaTypeAudio)
            if status == av.AVAuthorizationStatusAuthorized:
                return "granted"
            if status == av.AVAuthorizationStatusNotDetermined:
                return "undetermined"
    except Exception:  # noqa: BLE001 - OS authorization boundary
        log.warning("Could not check macOS microphone access", exc_info=True)
    return "denied"


def request_microphone_access(completed: Callable[[], None]) -> bool:
    """Return whether a new authorization request was submitted."""
    if microphone_access() != "undetermined":
        return False

    def authorization_resolved(_granted: bool) -> None:
        # PyObjC converts exceptions crossing this void block into native exceptions.
        try:
            completed()
        except Exception:  # noqa: BLE001 - never unwind through the native completion block
            log.exception("Could not deliver macOS microphone authorization")

    try:
        av = _avfoundation()
        if av is None:
            return False
        av.AVCaptureDevice.requestAccessForMediaType_completionHandler_(
            av.AVMediaTypeAudio, authorization_resolved,
        )
    except Exception:  # noqa: BLE001 - OS authorization boundary
        log.warning("Could not request macOS microphone access", exc_info=True)
        return False
    return True
