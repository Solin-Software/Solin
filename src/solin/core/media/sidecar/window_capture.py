"""Window discovery and private video inputs on the scene preparation worker."""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from typing import TYPE_CHECKING, Any

from solin.core.scenes.windows import (
    METHODS,
    PRIORITIES,
    parse_mac_target,
    valid_window_label,
    window_selector,
)

if TYPE_CHECKING:
    from .runtime import Runtime

_PLUGINS = {
    "windows": ("solin-window-capture", "window_capture", b"window"),
    "macos": ("solin-window-capture", "solin_window_capture", b"window"),
    "x11": ("linux-capture", "xcomposite_input", b"capture_window"),
}
# Even at four UTF-8 bytes per character, the strings fit in 6 MiB of the 8 MiB frame.
_MAX_CHOICES = 128


def platform_name() -> str:
    """Report the candidate backend without importing OBS or opening a display."""
    if sys.platform == "win32":
        return "windows"
    if sys.platform.startswith("linux") and os.getenv("DISPLAY"):
        return "x11"
    if sys.platform == "darwin":
        return "macos"
    return ""


def _load(runtime: Runtime, platform: str) -> str:
    from .runtime import load_modules

    module, kind, _ = _PLUGINS[platform]
    # Cocoa keeps the entire binary filename as the registry key. Discovery
    # still uses the extensionless module name on every platform.
    key = f"{module}.dylib" if platform == "macos" else module
    if runtime.lib.obs_get_module(key.encode()) == runtime.ffi.NULL:
        # An unrelated plugin may register the same source ID.
        if kind in runtime.ob.enum_source_types():
            raise RuntimeError("Conflicting window capture module")
        try:
            load_modules(runtime.ffi, runtime.lib, {module}, set())
        except OSError as error:
            raise RuntimeError("Cannot load window capture module") from error
    if kind not in runtime.ob.enum_source_types():
        raise RuntimeError("Window capture unavailable")
    return kind


@contextmanager
def _properties(runtime: Runtime, kind: str) -> Iterator[Any]:
    lib, null = runtime.lib, runtime.ffi.NULL
    props = lib.obs_get_source_properties(kind.encode())
    if props == null:
        raise RuntimeError("Window capture properties unavailable")
    try:
        yield props
    finally:
        lib.obs_properties_destroy(props)


def _list_property(runtime: Runtime, props: Any, key: bytes, form: int) -> Any:
    lib = runtime.lib
    prop = lib.obs_properties_get(props, key)
    if (
        prop == runtime.ffi.NULL
        or lib.obs_property_get_type(prop) != runtime.ob.PropertyType.LIST
        or lib.obs_property_list_format(prop) != form
    ):
        raise RuntimeError("Window capture list unavailable")
    return prop


def _supports_wgc(runtime: Runtime, props: Any) -> bool:
    lib = runtime.lib
    prop = _list_property(runtime, props, b"method", runtime.ob.ComboFormat.INT)
    return any(
        lib.obs_property_list_item_int(prop, i) == METHODS["wgc"]
        and not lib.obs_property_list_item_disabled(prop, i)
        for i in range(lib.obs_property_list_item_count(prop))
    )


def _inventory(runtime: Runtime, platform: str, props: Any) -> Iterator[tuple[str, str]]:
    lib, ffi = runtime.lib, runtime.ffi
    prop = _list_property(runtime, props, _PLUGINS[platform][2], runtime.ob.ComboFormat.STRING)
    for index in range(lib.obs_property_list_item_count(prop)):
        # Without an instance, xcompcap_props omits the placeholder but
        # still disables row zero. Keep it only if it has a full selector.
        if not (platform == "x11" and index == 0) and lib.obs_property_list_item_disabled(prop, index):
            continue
        raw = lib.obs_property_list_item_string(prop, index)
        name = lib.obs_property_list_item_name(prop, index)
        if raw == ffi.NULL or name == ffi.NULL:
            continue
        try:
            target = ffi.string(raw).decode()
            label = ffi.string(name).decode()
        except UnicodeDecodeError:
            continue
        selector = window_selector(platform, target)
        if selector and valid_window_label(label):
            yield selector, label


def discover(runtime: Runtime) -> tuple[list[dict], bool]:
    """Read the inventory and method capability from the same native snapshot."""
    platform = platform_name()
    if not platform:
        return [], False
    kind = _load(runtime, platform)
    entries: dict[str, dict | None] = {}
    with _properties(runtime, kind) as props:
        if (
            platform == "macos"
            and runtime.lib.obs_properties_get(props, b"screen_permission") != runtime.ffi.NULL
        ):
            raise PermissionError("Screen recording permission required")
        for selector, label in _inventory(runtime, platform, props):
            if selector in entries:
                entries[selector] = None
            elif len(entries) < _MAX_CHOICES:
                entries[selector] = {"target": selector, "label": label}
        wgc = platform == "windows" and _supports_wgc(runtime, props)
    return [entry for entry in entries.values() if entry is not None], wgc


def _windows_options(runtime: Runtime, kind: str, selector: str, settings: dict) -> dict:
    method = METHODS[settings["method"]]
    # OBS silently substitutes BitBlt when WGC is disabled. Respect explicit requests.
    if method == METHODS["wgc"]:
        with _properties(runtime, kind) as props:
            if not _supports_wgc(runtime, props):
                raise RuntimeError("Windows Graphics Capture unavailable")
    return dict(
        window=selector,
        priority=PRIORITIES[settings["priority"]],
        method=method,
        cursor=settings["cursor"],
        client_area=settings["clientArea"],
        capture_audio=False,
    )


def _source_options(runtime: Runtime, platform: str, settings: dict) -> tuple[str, dict]:
    target = settings.get("target", "")
    if platform == "macos":
        identity = parse_mac_target(target)
        if not identity:
            raise RuntimeError("Invalid macOS window selector")
        application, title = identity
        return _load(runtime, platform), dict(
            application=application, title=title, show_cursor=settings["cursor"]
        )
    selector = window_selector(platform, target)
    if not selector:
        raise RuntimeError("Invalid window selector")
    kind = _load(runtime, platform)
    if platform == "x11":
        with _properties(runtime, kind) as props:
            if sum(key == selector for key, _ in _inventory(runtime, platform, props)) > 1:
                raise RuntimeError("Ambiguous X11 window")
        return kind, dict(capture_window=selector, show_cursor=settings["cursor"])
    return kind, _windows_options(runtime, kind, selector, settings)


def create_source(runtime: Runtime, settings: dict) -> Any:
    """Return an owned source. A temporarily absent window can reconnect in OBS."""
    platform = platform_name()
    if not platform or settings.get("platform") != platform:
        raise RuntimeError("Window capture platform unavailable")
    kind, options = _source_options(runtime, platform, settings)
    with ExitStack() as stack:
        source = runtime.ob.Source.create_private(kind, "solin-window", options)
        if source is None:
            raise RuntimeError("Window capture source unavailable")
        stack.callback(source.release)
        source.muted = True
        runtime.monitor(source, enabled=False)
        stack.pop_all()
        return source
