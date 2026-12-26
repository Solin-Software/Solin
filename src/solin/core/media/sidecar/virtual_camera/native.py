"""Service consumption on macOS and main-mix V4L2 output on Linux."""

import logging
import plistlib
from collections.abc import Callable
from contextlib import ExitStack
from importlib import import_module
from pathlib import Path
from typing import Any
from uuid import UUID

from ..runtime import Runtime
from .health import Observe, OutputFailure, Progress


def _observe(output: Any, count: Callable[[], int]) -> Observe:
    progress = Progress()
    previous = 0

    def check(now: float) -> bool:
        nonlocal previous
        if not output.active:
            raise OutputFailure("output_stopped")
        frames = count()
        if frames != previous:
            previous = frames
            progress.delivered(now)
        return progress.ready(now) and frames > 0

    return check


def open_v4l2(runtime: Runtime, stack: ExitStack) -> Observe:
    kind = "virtualcam_output"
    if kind not in runtime.ob.enum_output_types():
        raise RuntimeError("Missing v4l2loopback output")
    output = runtime.ob.Output.create(kind, "Solin Virtual Camera", {})
    stack.callback(output.release)
    output.set_media(runtime.context.get_video(), runtime.context.get_audio())
    if not output.start():
        raise RuntimeError("Cannot start v4l2loopback output")
    stack.callback(output.stop, wait=False)
    return _observe(output, lambda: int(output.total_frames))


def _camera_uid() -> str:
    workspace = import_module("AppKit").NSWorkspace.sharedWorkspace()
    app = workspace.URLForApplicationWithBundleIdentifier_("com.obsproject.obs-studio")
    if app is None:
        raise RuntimeError("OBS camera extension is not installed")
    path = Path(app.path()) / "Contents/PlugIns/mac-virtualcam.plugin/Contents/Info.plist"
    with path.open("rb") as stream:
        metadata = plistlib.load(stream)
    if (
        not isinstance(metadata, dict)
        or metadata.get("CFBundleIdentifier") != "com.obsproject.mac-virtualcam"
    ):
        raise ValueError("Invalid OBS camera plugin")
    uid = metadata.get("OBSCameraDeviceUUID")
    if not isinstance(uid, str):
        raise ValueError("Missing OBS camera device UID")
    UUID(uid)
    return uid


def open_cmio(stack: ExitStack) -> Observe:
    uid = _camera_uid()
    output = import_module("pylibobs.macos_camera").CameraOutput(uid)

    def close() -> None:
        output.close()
        if output.last_error:
            logging.warning("CoreMediaIO output closed with an error: %s", output.last_error)

    stack.callback(close)
    return _observe(output, lambda: int(output.frames_consumed))
