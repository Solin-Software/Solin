"""Borrowed source lifetime, frame confirmation and topology changes."""

import sys
from dataclasses import asdict
from threading import Event
from unittest.mock import MagicMock

import pytest

from solin.core.cameras import frames, settings
from solin.core.cameras.modes import RAW, Mode
from solin.core.media.sidecar import cameras, runtime

NETWORK = dict(
    kind="rtsp",
    id="c",
    profileId="p",
    uri="rtsp://[::1]:554/live",
    transport="udp",
    latency=120,
    credentialRef="a",
)
LOCAL = dict(kind="local", id="c", deviceId="A:Device", mode={})


@pytest.fixture
def backend(monkeypatch):
    native = MagicMock()
    native.ob.enum_source_types.return_value = [
        "solin_media_source",
        "dshow_input",
        "v4l2_input",
        "macos-avcapture",
    ]
    native.ob.get_source_defaults.return_value.get_default_bool.return_value = True
    native.ffi.callback.side_effect = lambda signature, callback: callback
    source = native.ob.Source.create_private.return_value
    source.showing = True
    manager = cameras.Captures(native)
    try:
        yield manager, native, source
    finally:
        manager.close()


def test_shared_connection_encodes_credentials_only_at_decoder_boundary(backend, monkeypatch):
    manager, native, source = backend
    login = MagicMock(return_value=("test@host", "p:?#/"))
    monkeypatch.setattr(settings, "resolve", login)
    assert manager.get(NETWORK) is manager.get(dict(NETWORK, name="renamed"))
    login.assert_called_once_with("p", "a")
    kind, _, options = native.ob.Source.create_private.call_args.args
    assert kind == runtime.MEDIA_SOURCE_ID
    assert options["input"] == "rtsp://test%40host:p%3A%3F%23%2F@[::1]:554/live"
    assert options["ffmpeg_options"] == "rtsp_transport=udp max_delay=120000 allowed_media_types=video"
    assert options["live_video_only"] and not options["log_changes"] and not options["restart_on_activate"]
    assert source.muted
    native.monitor.assert_called_once_with(source, enabled=False)
    manager.get(dict(NETWORK, transport="tcp", credentialRef="changed"))
    source.update.assert_called_once()
    assert "rtsp_transport=tcp" in source.update.call_args.args[0]["ffmpeg_options"]
    manager.get(dict(NETWORK, profileId="second"))
    assert native.ob.Source.create_private.call_count == 2


def test_unsafe_decoder_missing_login_and_inline_login_fail_closed(backend, monkeypatch):
    manager, native, _ = backend
    lookup = MagicMock(return_value=None)
    monkeypatch.setattr(settings, "resolve", lookup)
    native.ob.get_source_defaults.return_value.get_default_bool.return_value = False
    with pytest.raises(RuntimeError):
        manager.get(NETWORK)
    lookup.assert_not_called()
    native.ob.get_source_defaults.return_value.get_default_bool.return_value = True
    for camera in (NETWORK, dict(NETWORK, credentialRef="", uri="rtsp://a:b@camera/s")):
        with pytest.raises(RuntimeError):
            manager.get(camera)
    native.ob.Source.create_private.assert_not_called()


def test_capture_failures_distinguish_missing_login_and_observer_without_native_details(backend, monkeypatch):
    manager, native, source = backend
    monkeypatch.setattr(settings, "resolve", lambda *_: None)
    with pytest.raises(RuntimeError, match="^camera_credentials_unavailable$"):
        manager.get(NETWORK)
    native.ob.Source.create_private.assert_not_called()
    native.camera_observers.observe.side_effect = RuntimeError("private")
    with pytest.raises(RuntimeError, match="^camera_observation_failed$"):
        manager.get(LOCAL)
    source.release.assert_called_once()


def test_configuration_failure_releases_candidate_and_sanitizes_native_exception(backend, monkeypatch):
    manager, native, source = backend
    native.monitor.side_effect = OSError("secret")
    with pytest.raises(RuntimeError) as failure:
        manager.get(dict(NETWORK, credentialRef=""))
    assert "secret" not in str(failure.value) and failure.value.__suppress_context__
    source.release.assert_called_once()
    native.monitor.side_effect = None
    assert manager.get(LOCAL) is source


def test_failed_update_can_be_retried_and_close_is_idempotent(backend):
    manager, native, source = backend
    first = dict(NETWORK, credentialRef="")
    changed = dict(first, latency=0)
    manager.get(first)
    source.update.side_effect = [RuntimeError(), None]
    with pytest.raises(RuntimeError):
        manager.get(changed)
    assert manager.issue(changed) == "camera_update_failed"
    assert manager.get(changed) is source
    assert source.update.call_count == 2
    manager.close()
    manager.close()
    source.release.assert_called_once()
    native.camera_observers.observe.return_value.assert_called_once()
    with pytest.raises(RuntimeError):
        manager.get(changed)


def test_manual_to_automatic_resets_all_native_settings():
    for platform, pixel in (("win32", "301"), ("linux", "YUYV")):
        mode = Mode(1280, 720, 30000, 1001, pixel, RAW, "")
        _, chosen = settings.local("dev", mode, platform=platform)
        _, reset = settings.local("dev", None, platform=platform)
        assert chosen.keys() == reset.keys()
        if platform == "win32":
            assert chosen["frame_interval"] == 333667 and reset["res_type"] == 0
        else:
            assert chosen["framerate"] == (1001 << 32) | 30000 and reset["framerate"] == -1


def test_visible_frames_confirm_only_after_update_and_fresh_match(backend, monkeypatch):
    manager, native, source = backend
    clock = MagicMock(return_value=0.0)
    monkeypatch.setattr(frames, "monotonic", clock)
    manager.get(LOCAL)
    signals = {call.args[1]: call.args[2] for call in native.lib.signal_handler_connect.call_args_list}
    receive = native.camera_observers.observe.call_args.args[1]
    signals[b"hide"](None, None)
    clock.return_value = 20
    assert not manager.issue(LOCAL)
    signals[b"show"](None, None)
    clock.return_value += 6
    assert manager.issue(LOCAL) == "camera_no_frames"
    receive(640, 480, 10)
    assert not manager.issue(LOCAL)
    clock.return_value += 6
    receive(640, 480, 10)
    assert manager.issue(LOCAL) == "camera_no_frames"
    monkeypatch.setattr(settings, "local", lambda *args: ("dshow_input", {}))
    manager.get(dict(LOCAL, mode=asdict(Mode(1280, 720, 30, 1, "301", RAW, ""))))
    clock.return_value += 6
    receive(1280, 720, 11)
    signals[b"update"](None, None)
    receive(1280, 720, 12)
    receive(640, 480, 13)
    assert manager.issue(LOCAL) == "camera_mode_mismatch"
    receive(1280, 720, 14)
    assert not manager.issue(LOCAL)


def test_recovery_matches_physical_identity_and_leaves_fresh_capture_alone(backend, monkeypatch):
    manager, native, source = backend
    monkeypatch.setattr(sys, "platform", "win32")
    clock = MagicMock(return_value=0.0)
    monkeypatch.setattr(frames, "monotonic", clock)
    monkeypatch.setattr(cameras, "discover", lambda **_: [{"id": "Renamed:DEVICE"}])
    monkeypatch.setattr(cameras, "FRAME_TIMEOUT", 0)
    manager.get(LOCAL)
    assert manager.get(dict(LOCAL, id="second", deviceId="Name:DEVICE")) is source
    clock.return_value = 6
    updated = Event()
    source.update.side_effect = lambda _: updated.set()
    manager.reconcile()
    assert updated.wait(2)
    native.camera_observers.observe.call_args.args[1](1280, 720, 1)
    manager.close()
    source.update.assert_called_once()


def test_shutdown_cancels_discovery_before_releasing_source(backend, monkeypatch):
    manager, native, source = backend
    entered = Event()
    completed = Event()

    def slow(*, cancel, deadline):
        entered.set()
        if cancel.wait(2):
            completed.set()
        return []

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(cameras, "discover", slow)
    manager.get(LOCAL)
    manager.reconcile()
    assert entered.wait(2)
    manager.close()
    assert completed.is_set()
    source.update.assert_not_called()


def test_missing_or_broken_camera_plugin_does_not_disable_required_modules(monkeypatch):
    ffi = MagicMock()
    lib = MagicMock()
    plugin = MagicMock()
    plugin.get_bundled_modules.return_value = [
        ("win-dshow", "camera", ""),
        ("obs-transitions", "effects", ""),
    ]
    lib.obs_open_module.side_effect = [1, 0]
    monkeypatch.setattr(runtime, "import_module", lambda _: plugin)
    runtime.load_modules(ffi, lib, {"obs-transitions"}, {"win-dshow", "linux-v4l2"})
    lib.obs_post_load_modules.assert_called_once()
    plugin.get_bundled_modules.return_value = []
    with pytest.raises(RuntimeError):
        runtime.load_modules(ffi, lib, {"obs-transitions"}, {"win-dshow"})


def test_automatic_uses_cached_preference_only_when_configuring_a_source(backend, monkeypatch):
    manager, native, source = backend
    configure = MagicMock(return_value=("dshow_input", {}))
    monkeypatch.setattr(settings, "local", configure)
    cached = asdict(Mode(1920, 1080, 30000, 1001, "301", RAW, ""))
    manager.get(LOCAL)
    configure.assert_called_once_with(LOCAL["deviceId"], None)
    manager.get(dict(LOCAL, automaticMode=cached))
    source.update.assert_not_called()
    manager.get(dict(LOCAL, mode=cached | {"width": 1280}, automaticMode=cached))
    assert configure.call_args.args[1].width == 1280
    manager.get(dict(LOCAL, automaticMode=cached))
    assert asdict(configure.call_args.args[1]) == cached
    assert source.update.call_count == 2


def test_retirement_releases_only_unreferenced_inputs_and_permits_reopening(backend):
    manager, native, source = backend
    camera = dict(NETWORK, credentialRef="")
    manager.get(camera)
    manager.retain({id(source)})
    source.release.assert_not_called()
    manager.retain(set())
    source.release.assert_called_once()
    manager.get(camera)
    assert native.ob.Source.create_private.call_count == 2
