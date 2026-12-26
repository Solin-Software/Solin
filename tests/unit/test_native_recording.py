"""Native boundary contracts using synthetic OBS sources and terminal signals."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from solin.core.media.sidecar.recording import Recorder, RecordingError, audio

_NONE = {"mode": "none", "device_id": ""}
_DEFAULT = {"mode": "system_default", "device_id": ""}
_DEVICE = {"mode": "device", "device_id": "usb"}


def _box(kind: bytes, payload: bytes = b"") -> bytes:
    return (len(payload) + 8).to_bytes(4, "big") + kind + payload


_MP4 = (
    _box(b"ftyp", b"isom")
    + _box(b"mdat", b"data")
    + _box(b"moov", _box(b"mvhd", b"metadata") + _box(b"trak", b"video"))
)


@pytest.fixture
def runtime(monkeypatch):
    monkeypatch.setenv("SOLIN_RECORD_HW_ENCODE", "1")
    runtime = MagicMock()
    ob, lib, ffi = runtime.ob, runtime.lib, runtime.ffi
    ob.enum_source_types.return_value = ["wasapi_input_capture", "wasapi_output_capture"]
    ob.enum_encoder_types.return_value = ["obs_x264", "ffmpeg_aac"]
    ob.enum_output_types.return_value = ["mp4_output"]
    lib.obs_encoder_get_width.return_value = 1280
    lib.obs_encoder_get_height.return_value = 720
    ffi.callback.side_effect = lambda signature: lambda callback: callback
    ffi.new.side_effect = lambda _: [0]

    def read_code(params, key, value, size):
        value[0] = params
        return params is not None

    lib.calldata_get_data.side_effect = read_code

    def connect(handler, signal, callback, data):
        runtime.finish = lambda code: callback(None, code)

    lib.signal_handler_connect.side_effect = connect
    output = ob.Output.create.return_value
    output.start.return_value = True
    output.active = True
    output.stop.side_effect = lambda **kwargs: runtime.finish(0)
    return runtime


def test_discovery_filters_synthetic_ids_and_isolates_property_failures(runtime):
    props = Mock()
    entries = [
        ("default", "default"),
        ("__custom__", "custom"),
        ("usb", "USB\nMic"),
        ("usb", "duplicate"),
        ("bad\x00id", "invalid"),
    ]
    props.get.return_value.items = [SimpleNamespace(value=v, name=n, disabled=False) for v, n in entries]
    runtime.ob.Properties.from_source_id.side_effect = [props, RuntimeError()]
    recorder = Recorder(runtime)
    assert recorder.devices() == {"microphone": [{"id": "usb", "name": "USBMic"}], "system_audio": []}
    props.release.assert_called_once()
    recorder.set_audio(_DEFAULT, _DEFAULT)
    runtime.ob.Source.create_private.assert_not_called()


def test_disabled_and_invalid_selections_never_open_default(runtime, tmp_path):
    recorder = Recorder(runtime)
    path = tmp_path / "silent.mp4"
    recorder.start(str(path), 720, _NONE, _NONE)
    assert not any(recorder.warnings.values())
    for invalid in (
        {"mode": "device"},
        {"mode": "device", "device_id": "default"},
        {"mode": "device", "device_id": "Default"},
        {"mode": "other"},
    ):
        assert recorder.set_audio(invalid, _NONE)["microphone"] == "device_unavailable"
    runtime.ob.Source.create_private.assert_not_called()
    runtime.ob.Properties.from_source_id.assert_not_called()
    path.write_bytes(_MP4)
    recorder.close()
    recorder.close()
    runtime.ob.Output.create.return_value.release.assert_called_once()


def test_live_capture_is_independent_and_only_routes_to_recording_mix(runtime, tmp_path):
    path = tmp_path / "live.mp4"
    mic, system, replacement = Mock(), Mock(), Mock()
    create = runtime.ob.Source.create_private
    create.side_effect = [mic, system, replacement]
    runtime.ob.Properties.from_source_id.return_value.get.return_value.items = []
    channels = {0: "program"}
    runtime.lib.obs_set_output_source.side_effect = channels.__setitem__
    recorder = Recorder(runtime)
    recorder.start(str(path), 720, _DEFAULT, _DEFAULT)
    assert mic.audio_mixers == system.audio_mixers == 1
    assert runtime.ob.AudioEncoder.create.call_args.kwargs["mixer_idx"] == 0
    assert channels == {0: "program", 1: mic._ptr, 2: system._ptr}
    with pytest.raises(RecordingError, match="recording_busy"):
        recorder.start(str(path), 720, _NONE, _NONE)
    assert not any(recorder.set_audio(_DEFAULT, _DEFAULT).values())
    assert create.call_count == 2
    assert recorder.set_audio(_DEVICE, _DEFAULT) == {"microphone": "device_unavailable", "system_audio": ""}
    assert create.call_args.args[2]["device_id"] == "usb"
    mic.release.assert_called_once()
    system.release.assert_not_called()
    recorder.set_audio(_NONE, _DEFAULT)
    replacement.release.assert_called_once()
    assert channels[1] == runtime.ffi.NULL
    path.write_bytes(_MP4)
    recorder.stop()
    system.release.assert_called_once()
    assert channels == {0: "program", 1: runtime.ffi.NULL, 2: runtime.ffi.NULL}


def test_mac_authorization_recovery_and_shutdown(runtime, tmp_path, monkeypatch):
    monkeypatch.setattr(audio, "_microphone_allowed", lambda: False)
    runtime.ob.enum_source_types.return_value = ["coreaudio_input_capture", "solin_macos_output_capture"]
    source = runtime.ob.Source.create_private.return_value
    status = source.get_properties.return_value.get.return_value
    status.description = "capture_pending"
    recorder = Recorder(runtime)
    path = tmp_path / "mac.mp4"
    recorder.start(str(path), 720, _DEFAULT, _DEFAULT)
    assert recorder.warnings == {"microphone": "permission_denied", "system_audio": "capture_pending"}
    runtime.ob.Source.create_private.assert_called_once()
    assert not recorder.poll()
    status.description = "device_recovering"
    assert recorder.poll()["system_audio"] == "device_unavailable"
    status.description = ""
    assert recorder.poll()["system_audio"] == ""
    assert not recorder.poll()
    path.write_bytes(_MP4)
    recorder.close()
    runtime.lib.proc_handler_call.assert_called_once()
    source.release.assert_called_once()


def test_start_failure_releases_sources_and_encoders_then_allows_retry(runtime, tmp_path):
    recorder = Recorder(runtime)
    path = tmp_path / "failed.mp4"
    output = runtime.ob.Output.create.return_value
    output.start.return_value = False
    with pytest.raises(RecordingError, match="recording_start_failed"):
        recorder.start(str(path), 720, _DEFAULT, _NONE)
    assert not recorder.active
    for factory in (runtime.ob.Output, runtime.ob.AudioEncoder, runtime.ob.VideoEncoder):
        factory.create.return_value.release.assert_called_once()
    runtime.ob.Source.create_private.return_value.release.assert_called_once()
    output.start.return_value = True
    recorder.start(str(path), 720, _NONE, _NONE)
    path.write_bytes(_MP4)
    recorder.close()


def test_reject_bad_format_and_existing_file_before_capture(runtime, tmp_path):
    recorder = Recorder(runtime)
    path = tmp_path / "taken.mp4"
    path.write_bytes(b"existing")
    with pytest.raises(RecordingError, match="recording_video_format_unsupported"):
        recorder.start(str(path), 480, _DEFAULT, _DEFAULT)
    with pytest.raises(RecordingError, match="recording_start_failed"):
        recorder.start(str(path), 720, _DEFAULT, _DEFAULT)
    assert path.read_bytes() == b"existing"
    runtime.ob.Source.create_private.assert_not_called()


@pytest.mark.parametrize("enabled", [True, False])
def test_gpu_scaling_failure_falls_back_to_software(runtime, tmp_path, monkeypatch, enabled):
    monkeypatch.setenv("SOLIN_RECORD_HW_ENCODE", "1" if enabled else "0")
    runtime.ob.enum_encoder_types.return_value.append("obs_nvenc_h264_tex")
    create = runtime.ob.VideoEncoder.create
    failed, software = Mock(), Mock()
    if enabled:
        runtime.lib.obs_encoder_get_width.side_effect = [0, 1280]
        create.side_effect = [failed, software]
    path = tmp_path / "scaled.mp4"
    recorder = Recorder(runtime)
    recorder.start(str(path), 720, _NONE, _NONE)
    assert create.call_count == (2 if enabled else 1)
    assert create.call_args.args[0] == "obs_x264"
    if enabled:
        failed.release.assert_called_once()
    path.write_bytes(_MP4)
    recorder.stop()


@pytest.mark.parametrize("failure", ["code", "missing", "no_signal", "stop", "release"])
def test_stop_requires_positive_confirmation_and_cleanup(runtime, tmp_path, failure):
    recorder = Recorder(runtime)
    path = tmp_path / "staged.mp4"
    recorder.start(str(path), 720, _DEFAULT, _NONE)
    path.write_bytes(_MP4)
    output = runtime.ob.Output.create.return_value
    if failure == "code":
        output.stop.side_effect = lambda **kwargs: (runtime.finish(-4), runtime.finish(0))
    elif failure == "missing":
        output.stop.side_effect = lambda **kwargs: runtime.finish(None)
    elif failure == "no_signal":
        output.stop.side_effect = None
    elif failure == "stop":
        output.stop.side_effect = OSError()
    else:
        output.release.side_effect = OSError()
    with pytest.raises(RecordingError, match="recording_stop_failed"):
        recorder.stop()
    assert not recorder.active and path.read_bytes() == _MP4
    runtime.ob.Source.create_private.return_value.release.assert_called_once()
    runtime.ob.VideoEncoder.create.return_value.release.assert_called_once()


@pytest.mark.parametrize("payload", [b"", _MP4[:-1], _MP4 + _box(b"moof"), _MP4 + b"\0\0\0\1mdat"])
def test_partial_files_survive_successful_native_stop(runtime, tmp_path: Path, payload):
    recorder = Recorder(runtime)
    path = tmp_path / "partial.mp4"
    recorder.start(str(path), 720, _NONE, _NONE)
    path.write_bytes(payload)
    with pytest.raises(RecordingError, match="recording_stop_failed"):
        recorder.stop()
    assert path.read_bytes() == payload


def test_result_and_file_can_arrive_during_native_release(runtime, tmp_path):
    recorder = Recorder(runtime)
    path = tmp_path / "delayed.mp4"
    recorder.start(str(path), 720, _NONE, _NONE)
    output = runtime.ob.Output.create.return_value
    output.stop.side_effect = None
    output.release.side_effect = lambda: (runtime.finish(0), path.write_bytes(_MP4))
    recorder.stop()
    assert not recorder.active and path.exists()


@pytest.mark.parametrize("signal", [True, False])
def test_unexpected_termination_retires_capture_without_stop_request(runtime, tmp_path, signal):
    recorder = Recorder(runtime)
    recorder.start(str(tmp_path / "stopped.mp4"), 720, _DEFAULT, _NONE)
    if signal:
        runtime.finish(-4)
    else:
        runtime.ob.Output.create.return_value.active = False
    with pytest.raises(RecordingError, match="recording_stop_failed"):
        recorder.poll()
    assert not recorder.active
    recorder.close()
    runtime.ob.Output.create.return_value.release.assert_called_once()
    runtime.ob.Source.create_private.return_value.release.assert_called_once()
