"""Private recording captures. Channel zero belongs to Program and playback is monitor-only."""

import logging
from contextlib import ExitStack
from importlib import import_module
from typing import Any

from ...recording import explicit_device
from ..runtime import Runtime
from .output import MIX_INDEX

_MAC_INPUT = "coreaudio_input_capture"
_MAC_OUTPUT = "solin_macos_output_capture"
_UNAVAILABLE = "device_unavailable"
_INPUTS = ("wasapi_input_capture", "pulse_input_capture", "alsa_input_capture", _MAC_INPUT)
_OUTPUTS = ("wasapi_output_capture", "pulse_output_capture", _MAC_OUTPUT)


def _devices(runtime: Runtime, kind: str) -> list[dict[str, str]]:
    props = runtime.ob.Properties.from_source_id(kind)
    try:
        prop = props.get("device_id") or props.get("device")
        devices = {}
        for item in prop.items if prop else ():
            key = item.value
            if not explicit_device(key) or item.disabled or key in devices:
                continue
            name = "".join(c for c in item.name if 32 <= ord(c) != 127).strip()
            devices[key] = {"id": key, "name": (name or key)[:512]}
            if len(devices) == 64:
                break
        return list(devices.values())
    finally:
        props.release()


def _microphone_allowed() -> bool:
    av = import_module("AVFoundation")
    status = av.AVCaptureDevice.authorizationStatusForMediaType_(av.AVMediaTypeAudio)
    return status == av.AVAuthorizationStatusAuthorized


def _stop_mac_capture(runtime: Runtime, source: Any) -> None:
    # The bundled binding declares this accessor with a placeholder signature.
    get_handler = runtime.ffi.cast(
        "proc_handler_t *(*)(obs_source_t *)",
        runtime.ffi.addressof(runtime.lib, "obs_source_get_proc_handler"),
    )
    if not runtime.lib.proc_handler_call(get_handler(source._ptr), b"stop_capture", runtime.ffi.NULL):
        logging.warning("Cannot drain system audio capture")


def _mac_status(source: Any) -> str:
    props = source.get_properties()
    try:
        status = props.get("solin_capture_error").description
        return status if status in ("", "capture_pending", "permission_denied") else _UNAVAILABLE
    finally:
        props.release()


class Capture:
    def __init__(self, runtime: Runtime, channel: int, kinds: tuple[str, ...]):
        self._runtime = runtime
        self._channel = channel
        self._kinds = kinds
        self._source: Any = None
        self._kind = ""
        self._device = ""
        self._lifetime = ExitStack()
        self.warning = ""

    def _registered(self) -> str:
        registered = self._runtime.ob.enum_source_types()
        return next((kind for kind in self._kinds if kind in registered), "")

    def devices(self) -> list[dict[str, str]]:
        try:
            kind = self._registered()
            return _devices(self._runtime, kind) if kind else []
        except Exception:  # noqa: BLE001 - isolate independent native inventories
            logging.exception("Could not enumerate recording devices")
            return []

    def close(self) -> None:
        self._source = None
        self._kind = self._device = self.warning = ""
        self._lifetime.close()

    def select(self, selection: dict) -> None:
        try:
            self.warning = self._select(selection)
        except Exception:  # noqa: BLE001 - optional capture cannot block video
            logging.exception("Cannot configure recording audio")
            self.close()
            self.warning = _UNAVAILABLE

    def _select(self, selection: dict) -> str:
        mode, device = selection.get("mode"), selection.get("device_id", "")
        if mode == "none":
            self.close()
            return ""
        if mode == "system_default" and not device:
            device = "default"
        elif mode != "device" or not explicit_device(device):
            self.close()
            return _UNAVAILABLE

        if device != self._device:
            self.close()
            kind = self._registered()
            if not kind:
                return _UNAVAILABLE
            if kind == _MAC_INPUT and not _microphone_allowed():
                return "permission_denied"
            runtime = self._runtime
            source = runtime.ob.Source.create_private(
                kind, f"solin-audio-{self._channel}", {"device_id": device}
            )
            self._lifetime.callback(source.release)
            if kind == _MAC_OUTPUT:
                self._lifetime.callback(_stop_mac_capture, runtime, source)
            source.audio_mixers = 1 << MIX_INDEX
            self._lifetime.callback(runtime.lib.obs_set_output_source, self._channel, runtime.ffi.NULL)
            runtime.lib.obs_set_output_source(self._channel, source._ptr)
            self._source, self._kind, self._device = source, kind, device

        if self._kind == _MAC_OUTPUT:
            return _mac_status(self._source)
        if mode == "device":
            # Keep the exact device bound for native hotplug recovery. Never substitute the default.
            try:
                if not any(item["id"] == device for item in _devices(self._runtime, self._kind)):
                    return _UNAVAILABLE
            except Exception:  # noqa: BLE001 - a failed property query does not imply device loss
                logging.warning("Cannot verify selected audio device", exc_info=True)
        return ""

    def poll(self) -> None:
        if self._kind == _MAC_OUTPUT:
            try:
                self.warning = _mac_status(self._source)
            except Exception:  # noqa: BLE001 - recover on the next native status update
                self.warning = _UNAVAILABLE


def captures(runtime: Runtime) -> dict[str, Capture]:
    return {"microphone": Capture(runtime, 1, _INPUTS), "system_audio": Capture(runtime, 2, _OUTPUTS)}
