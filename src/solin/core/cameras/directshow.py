"""DirectShow metadata, without constructing or activating capture sources.

Property lists are rebuilt by native modified callbacks. Never use pylibobs's
cached property snapshots for dependent modes. Native values are persisted
independently of translated labels and OBS's pixel enum.

The helper initializes COM and loads only the DirectShow plugin.
"""

from __future__ import annotations

import logging
import sys
from contextlib import contextmanager
from fractions import Fraction
from functools import partial
from importlib import import_module
from time import perf_counter
from typing import Any

from .identity import device_key
from .modes import H264, JPEG, MAX_DEVICES, MAX_MODES, RATES, RAW, Mode, device, valid_size

log = logging.getLogger(__name__)
_CALLBACK_LIMIT = 65536
# Native dshowcapture::VideoFormat values differ from obs_video_format.
_DSHOW_RAW = frozenset({100, 101, 200, 201, 202, 203, 204, 300, 301, 302, 303})
# The plugin's integer 100 ns intervals deliberately use truncation. Recover
# their intended rational values without parsing translated FPS display names.
_DSHOW_RATES = {10_000_000 * fps.denominator // fps.numerator: fps for fps in RATES}
_DSHOW_RATES[10_000_000 * 1001 // 48000] = Fraction(48000, 1001)
_DSHOW_RATES[10_000_000 // 40] = Fraction(40)
for _fps in (4, 3, 2):
    _DSHOW_RATES[10_000_000 // _fps] = Fraction(_fps)


class _NativeProperties:
    """Own raw properties and temporary settings with deterministic release."""

    def __init__(self, source_id: str) -> None:
        binding = import_module("pylibobs._ffi")

        self.ffi: Any = binding.ffi
        self.lib: Any = binding.get_lib()
        self.properties: Any = self.ffi.NULL
        self.settings: Any = self.ffi.NULL
        self._source_id = source_id.encode()
        self._callbacks = 0
        try:
            started = perf_counter()
            log.info("OBS camera inventory query started (%s)", source_id)
            try:
                self.properties = self.lib.obs_get_source_properties(self._source_id)
            finally:
                log.info(
                    "OBS camera inventory query finished (%s, elapsed_ms=%.1f)",
                    source_id,
                    (perf_counter() - started) * 1000,
                )
            if self.properties == self.ffi.NULL:
                raise RuntimeError(f"Capture plugin properties unavailable: {source_id}")
            self.reset()
        except BaseException:  # noqa: BLE001 - native allocation cleanup before propagating
            self.close()
            raise

    def __enter__(self) -> _NativeProperties:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def close(self) -> None:
        if self.properties != self.ffi.NULL:
            self.lib.obs_properties_destroy(self.properties)
            self.properties = self.ffi.NULL
        if self.settings != self.ffi.NULL:
            self.lib.obs_data_release(self.settings)
            self.settings = self.ffi.NULL

    def reset(self) -> None:
        """Reset callback settings and budget for one device, keeping inventory.

        Fresh defaults discard native callback history and autoselected values,
        including DirectShow's last device and resolution.
        """
        if self.settings != self.ffi.NULL:
            self.lib.obs_data_release(self.settings)
            self.settings = self.ffi.NULL
        self._callbacks = 0
        self.settings = self.lib.obs_get_source_defaults(self._source_id)
        if self.settings == self.ffi.NULL:
            self.settings = self.lib.obs_data_create()
        if self.settings == self.ffi.NULL:
            raise RuntimeError("Unable to allocate camera metadata settings")
        self.lib.obs_properties_apply_settings(self.properties, self.settings)

    def _property(self, name: str):
        prop = self.lib.obs_properties_get(self.properties, name.encode())
        if prop == self.ffi.NULL:
            raise RuntimeError("capability_property_missing")
        return prop

    def choices(self, name: str) -> tuple[tuple[str, str | int], ...]:
        prop = self._property(name)
        if self.lib.obs_property_get_type(prop) != 6:
            raise RuntimeError("capability_property_type")
        count = self.lib.obs_property_list_item_count(prop)
        if count > MAX_MODES:
            raise RuntimeError("capability_overflow")
        kind = self.lib.obs_property_list_format(prop)
        if kind not in (1, 3):
            raise RuntimeError("capability_property_type")
        result: list[tuple[str, str | int]] = []
        for index in range(count):
            if self.lib.obs_property_list_item_disabled(prop, index):
                continue
            label = self.lib.obs_property_list_item_name(prop, index)
            text = self.ffi.string(label).decode("utf-8", "replace") if label != self.ffi.NULL else ""
            if kind == 3:
                raw = self.lib.obs_property_list_item_string(prop, index)
                value = self.ffi.string(raw).decode("utf-8", "replace") if raw != self.ffi.NULL else ""
            else:
                value = int(self.lib.obs_property_list_item_int(prop, index))
            result.append((text, value))
        return tuple(result)

    def set(self, name: str, value: str | int) -> None:
        prop = self._property(name)
        key = name.encode()
        if isinstance(value, int):
            self.lib.obs_data_set_int(self.settings, key, value)
        else:
            self.lib.obs_data_set_string(self.settings, key, value.encode())
        self._callbacks += 1
        if self._callbacks > _CALLBACK_LIMIT:
            raise RuntimeError("capability_overflow")
        self.lib.obs_property_modified(prop, self.settings)


def _dshow_media_type(value: int) -> str | None:
    if value == 400:
        return JPEG
    if value == 401:
        return H264
    return RAW if value in _DSHOW_RAW else None


def _dshow_modes(props: _NativeProperties, device_id: str):
    props.reset()
    props.set("video_device_id", device_id)
    props.set("res_type", 1)
    for _label, resolution in props.choices("resolution"):
        if not isinstance(resolution, str):
            continue
        parts = resolution.split("x")
        if len(parts) != 2:
            continue
        try:
            width, height = (int(part) for part in parts)
        except ValueError:
            continue
        if not valid_size(width, height):
            continue
        # Reset both dependent settings before each resolution. The callbacks
        # otherwise retain the preceding format/FPS and hide valid alternatives.
        props.set("video_format", 0)
        props.set("frame_interval", 0)
        props.set("resolution", resolution)
        intervals = props.choices("frame_interval")
        for _fps_label, interval in intervals:
            if not isinstance(interval, int) or interval <= 0:
                continue  # "match output" and "highest" are policies, not modes.
            fps = _DSHOW_RATES.get(interval, Fraction(10_000_000, interval))
            if fps > 60:
                continue
            props.set("video_format", 0)
            props.set("frame_interval", interval)
            for _format_label, native_format in props.choices("video_format"):
                if not isinstance(native_format, int):
                    continue
                media_type = _dshow_media_type(native_format)
                if media_type is None:
                    continue
                yield Mode(width, height, fps.numerator, fps.denominator, str(native_format), media_type, "")


def _devices(props: _NativeProperties) -> list[dict]:
    inventory: dict[str, tuple[str, str]] = {}
    for name, identifier in props.choices("video_device_id"):
        if isinstance(identifier, str) and device_key(identifier):
            inventory.setdefault(device_key(identifier), (identifier, name))
    if len(inventory) > MAX_DEVICES:
        raise RuntimeError("Camera inventory limit exceeded")
    return [
        device(identifier, name, partial(_dshow_modes, props, identifier))
        for identifier, name in inventory.values()
    ]


@contextmanager
def _com_apartment():
    if sys.platform != "win32":
        yield
        return
    import ctypes

    ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoUninitialize.argtypes = []
    ole32.CoUninitialize.restype = None
    # DirectShow property enumeration runs on this thread, outside capture's
    # own DShowThread. Match that thread's STA and release S_OK and S_FALSE.
    result = ole32.CoInitializeEx(None, 2)
    if result not in (0, 1):
        raise OSError(f"Camera metadata COM initialization failed: 0x{result & 0xFFFFFFFF:08x}")
    try:
        yield
    finally:
        ole32.CoUninitialize()


def inventory() -> list[dict]:
    from solin.core.media.sidecar.runtime import Runtime, load_modules

    with _com_apartment():
        runtime = Runtime()
        try:
            runtime.context.startup()
            load_modules(runtime.ffi, runtime.lib, {"win-dshow"}, set())
            with _NativeProperties("dshow_input") as props:
                return _devices(props)
        finally:
            runtime.context.shutdown()
