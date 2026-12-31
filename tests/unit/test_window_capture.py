"""Window capture adapter contracts without loading a native module."""

import sys
from unittest.mock import MagicMock, Mock

import pytest

from solin.core.media import protocol
from solin.core.media.sidecar import runtime, window_capture
from solin.core.media.sidecar.scene_commands import SceneCommands

_WINDOW: dict = dict(
    platform="windows",
    target="Notes #3A #22 1:Editor:notes.exe",
    label="[notes.exe]: Notes : # 1",
    priority="title",
    method="auto",
    cursor=False,
    clientArea=True,
)
_X11: dict = dict(_WINDOW, platform="x11", target="42\r\nRésumé\r\nEditor", label="Résumé")


@pytest.fixture
def native(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    backend = MagicMock()
    backend.ffi.NULL = None
    backend.ffi.string.side_effect = lambda value: value
    backend.lib.obs_get_module.return_value = None
    backend.ob.enum_source_types.return_value = []
    backend.ob.PropertyType.LIST = 6
    backend.ob.ComboFormat.STRING = 3
    backend.ob.ComboFormat.INT = 1
    backend.lib.obs_property_get_type.return_value = 6
    backend.lib.obs_property_list_format.return_value = 3
    backend.lib.obs_property_list_item_count.return_value = 0
    backend.lib.obs_property_list_item_disabled.return_value = False

    def load(ffi, lib, required, optional):
        backend.lib.obs_get_module.return_value = object()
        backend.ob.enum_source_types.return_value = [
            "window_capture" if required == {"solin-window-capture"} else "xcomposite_input"
        ]

    backend.load_modules = Mock(side_effect=load)
    monkeypatch.setattr(runtime, "load_modules", backend.load_modules)
    return backend


@pytest.fixture
def x11(native, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("DISPLAY", ":1")
    return native


def _inventory(native, rows, disabled=()):
    lib = native.lib
    lib.obs_properties_get.side_effect = lambda props, key: None if key == b"screen_permission" else key
    lib.obs_property_list_format.side_effect = lambda prop: 1 if prop == b"method" else 3
    lib.obs_property_list_item_count.side_effect = lambda prop: 1 if prop == b"method" else len(rows)
    lib.obs_property_list_item_int.return_value = 2
    lib.obs_property_list_item_name.side_effect = lambda prop, i: rows[i][0]
    lib.obs_property_list_item_string.side_effect = lambda prop, i: rows[i][1]
    lib.obs_property_list_item_disabled.side_effect = lambda prop, i: i in disabled


@pytest.mark.parametrize("platform", ["linux", "freebsd"])
def test_unsupported_or_headless_host_never_loads_capture(native, monkeypatch, platform):
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.delenv("DISPLAY", raising=False)
    assert window_capture.platform_name() == ""
    assert window_capture.discover(native)[0] == []
    with pytest.raises(RuntimeError):
        window_capture.create_source(native, dict(_WINDOW, platform="macos", target="123"))
    native.load_modules.assert_not_called()
    native.ob.Source.create_private.assert_not_called()


@pytest.fixture
def macos(native, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    native.lib.obs_get_module.side_effect = lambda name: (
        object() if name == b"solin-window-capture.dylib" else None
    )
    native.ob.enum_source_types.return_value = ["solin_window_capture"]
    return native


def test_macos_uses_app_and_title_and_never_opens_a_screen_or_audio_source(macos):
    assert window_capture.platform_name() == "macos"
    target = '["org.example.Editor","Notes"]'
    _inventory(macos, [(b"Notes", target.encode()), (b"Recycled", b"123")])
    rows, wgc = window_capture.discover(macos)
    assert not wgc and len(rows) == 1
    source = window_capture.create_source(macos, _WINDOW | rows[0] | dict(platform="macos", cursor=True))
    kind, _, options = macos.ob.Source.create_private.call_args.args
    assert kind == "solin_window_capture"
    assert options == dict(application="org.example.Editor", title="Notes", show_cursor=True)
    assert source.muted
    with pytest.raises(RuntimeError):
        window_capture.create_source(macos, dict(_WINDOW, platform="macos", target="123"))
    macos.ob.Source.create_private.assert_called_once()


def test_macos_permission_is_distinct_from_an_empty_inventory_and_does_not_change_routes(macos):
    from concurrent.futures import Future

    macos.lib.obs_properties_get.side_effect = lambda _, key: None if key == b"window" else key
    graph = Mock()
    response = Future()
    worker = SceneCommands(graph, response.set_result, windows=lambda: window_capture.discover(macos))
    try:
        worker.submit(dict(type="window_choices", serial=15))
        result = response.result(timeout=2).message
        assert result["error"] == "screen_permission"
        assert "choices" not in result
        macos.lib.obs_properties_destroy.assert_called_once()
        macos.ob.Source.create_private.assert_not_called()
        graph.configure.assert_not_called()
    finally:
        worker.close()


def test_discovery_preserves_opaque_windows_target_and_loads_only_private_module_once(native):
    assert window_capture.platform_name() == "windows"
    native.load_modules.assert_not_called()
    _inventory(
        native,
        [
            (b"Choose", b""),
            (b"Disabled", b"A:B:C"),
            (None, b"A:B:C"),
            (b"Missing", None),
            (b"Invalid", b"A:\xff:C"),
            (b"Bad\nlabel", b"A:B:C"),
            (b"Bad target", "A:\x85:C".encode()),
            (_WINDOW["label"].encode(), _WINDOW["target"].encode()),
        ],
        disabled={1},
    )
    rows, wgc = window_capture.discover(native)
    assert rows == [dict(label=_WINDOW["label"], target=_WINDOW["target"])]
    assert wgc

    native.lib.obs_properties_destroy.assert_called_once()
    native.ob.Source.create_private.assert_not_called()
    window_capture.create_source(native, _WINDOW)
    native.load_modules.assert_called_once_with(native.ffi, native.lib, {"solin-window-capture"}, set())


def test_discovery_bounds_worst_case_utf8_reply_and_skips_oversize_entries(native):
    label = "🎞" * 4096
    target = "🎞" * 8186 + ":B:C"
    rows = [((label + "x").encode(), b"A:B:C"), (b"label", (target + "xxx").encode())]
    rows += [(label.encode(), f"{i:02x}{target}".encode()) for i in range(150)]
    _inventory(native, rows)
    result = window_capture.discover(native)[0]
    assert len(result) == 128
    assert all(len(item["label"]) == 4096 and len(item["target"]) == 8192 for item in result)
    assert len(protocol.encode(dict(type="scene_result", choices=result))) < protocol.MAX_FRAME_BYTES


@pytest.mark.parametrize(
    ("method", "priority", "expected_method", "expected_priority"),
    [("auto", "title", 0, 1), ("bitblt", "exe", 1, 2), ("wgc", "class", 2, 0)],
)
def test_windows_private_video_settings(native, method, priority, expected_method, expected_priority):
    native.lib.obs_property_list_format.return_value = 1
    native.lib.obs_property_list_item_count.return_value = 3
    native.lib.obs_property_list_item_int.side_effect = lambda prop, i: [0, 2, 1][i]
    source = window_capture.create_source(native, dict(_WINDOW, method=method, priority=priority))
    assert source is native.ob.Source.create_private.return_value
    assert source.muted is True
    native.monitor.assert_called_once_with(source, enabled=False)
    source.release.assert_not_called()
    kind, _, options = native.ob.Source.create_private.call_args.args
    assert kind == "window_capture"
    assert options == dict(
        window=_WINDOW["target"],
        priority=expected_priority,
        method=expected_method,
        cursor=False,
        client_area=True,
        capture_audio=False,
    )


def test_unavailable_wgc_does_not_silently_switch_method(native):
    native.lib.obs_property_list_format.return_value = 1
    native.lib.obs_property_list_item_count.return_value = 1
    native.lib.obs_property_list_item_int.return_value = 2
    native.lib.obs_property_list_item_disabled.return_value = True
    with pytest.raises(RuntimeError):
        window_capture.create_source(native, dict(_WINDOW, method="wgc"))
    native.lib.obs_properties_destroy.assert_called_once()
    native.ob.Source.create_private.assert_not_called()


def test_x11_keeps_real_first_row_and_never_reconnects_by_recycled_id(x11):
    _inventory(x11, [(_X11["label"].encode(), _X11["target"].encode())], disabled={0})
    assert window_capture.discover(x11)[0] == [dict(label=_X11["label"], target="0\r\nRésumé\r\nEditor")]
    x11.lib.obs_properties_get.assert_called_once_with(
        x11.lib.obs_get_source_properties.return_value, b"capture_window"
    )
    _inventory(x11, [(b"Other", b"42\r\nOther\r\nEditor")])
    source = window_capture.create_source(x11, _X11)
    kind, _, options = x11.ob.Source.create_private.call_args.args
    assert kind == "xcomposite_input"
    assert options == dict(capture_window="0\r\nRésumé\r\nEditor", show_cursor=False)
    assert source.muted is True
    x11.load_modules.assert_called_once_with(x11.ffi, x11.lib, {"linux-capture"}, set())


def test_ambiguous_x11_identity_cannot_be_selected_or_reopened(x11):
    rows = [(b"Notes", f"{i}\r\nNotes\r\nEditor".encode()) for i in (42, 99)]
    _inventory(x11, rows)
    assert not window_capture.discover(x11)[0]
    with pytest.raises(RuntimeError):
        window_capture.create_source(x11, dict(_X11, target=rows[0][1].decode()))
    x11.ob.Source.create_private.assert_not_called()


@pytest.mark.parametrize(
    "target",
    ["42", "42\r\npartial", "42\r\n\r\nA", "42\r\nNotes\r\nunknown", "42\r\nN\r\nA\r\nB", "42\r\nN\x00\r\nA"],
)
def test_malformed_x11_selector_never_reaches_native_parser(x11, target):
    with pytest.raises(RuntimeError):
        window_capture.create_source(x11, dict(_X11, target=target))
    x11.load_modules.assert_not_called()


def test_foreign_settings_or_registered_source_cannot_activate_a_fallback(native):
    with pytest.raises(RuntimeError):
        window_capture.create_source(native, _X11)
    native.ob.enum_source_types.return_value = ["window_capture"]
    with pytest.raises(RuntimeError):
        window_capture.create_source(native, _WINDOW)
    native.load_modules.assert_not_called()
    native.ob.Source.create_private.assert_not_called()


def test_missing_private_library_is_recoverable_without_loading_other_modules(native):
    native.load_modules.side_effect = OSError("library unavailable")
    with pytest.raises(RuntimeError):
        window_capture.create_source(native, _WINDOW)
    native.load_modules.assert_called_once_with(native.ffi, native.lib, {"solin-window-capture"}, set())
    native.ob.Source.create_private.assert_not_called()


@pytest.mark.parametrize("missing", ["module", "source", "properties", "property", "type", "format"])
def test_missing_plugin_or_incompatible_properties_fail_safely(native, missing):
    lib = native.lib
    if missing == "module":
        native.load_modules.side_effect = RuntimeError("missing")
    elif missing == "source":
        lib.obs_get_module.return_value = object()
    elif missing == "properties":
        lib.obs_get_source_properties.return_value = None
    elif missing == "property":
        lib.obs_properties_get.return_value = None
    elif missing == "type":
        lib.obs_property_get_type.return_value = 1
    else:
        lib.obs_property_list_format.return_value = 1
    with pytest.raises(RuntimeError):
        window_capture.discover(native)[0]
    lib.obs_property_list_item_count.assert_not_called()
    if missing in {"property", "type", "format"}:
        lib.obs_properties_destroy.assert_called_once_with(lib.obs_get_source_properties.return_value)
    else:
        lib.obs_properties_destroy.assert_not_called()


def test_missing_private_source_does_not_reach_monitoring(native):
    native.ob.Source.create_private.return_value = None
    with pytest.raises(RuntimeError):
        window_capture.create_source(native, _WINDOW)
    native.monitor.assert_not_called()


def test_source_released_if_audio_isolation_fails(native):
    native.monitor.side_effect = RuntimeError("shutdown")
    with pytest.raises(RuntimeError):
        window_capture.create_source(native, _WINDOW)
    native.ob.Source.create_private.return_value.release.assert_called_once()
