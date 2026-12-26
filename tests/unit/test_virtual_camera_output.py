"""Output control, native adapter contracts and recovery without real devices."""

import plistlib
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from solin.core.media.sidecar import virtual_camera as camera
from solin.core.media.sidecar.virtual_camera import health, native


@pytest.fixture
def sink(monkeypatch):
    clock = Mock(return_value=0.0)
    for module in (camera, health):
        monkeypatch.setattr(module, "monotonic", clock)
    monkeypatch.setattr(camera, "sys", SimpleNamespace(platform="linux"))
    runtime = Mock()
    runtime.ob.enum_output_types.return_value = ["virtualcam_output"]
    create = runtime.ob.Output.create
    output = create.return_value
    output.total_frames = 0
    output.active = True
    device = camera.VirtualCamera(runtime)
    try:
        yield SimpleNamespace(device=device, clock=clock, runtime=runtime, create=create, output=output)
    finally:
        device.close()


def test_v4l2_requires_progress_and_releases_before_retry(sink):
    device, output = sink.device, sink.output
    assert device.poll() == "off"
    device.start()
    device.start()
    assert sink.create.call_count == 1
    output.set_media.assert_called_once_with(
        sink.runtime.context.get_video.return_value, sink.runtime.context.get_audio.return_value
    )
    assert device.poll() == "starting"
    output.total_frames = 1
    assert device.poll() == "ready"
    sink.clock.return_value = 2.0
    assert device.poll() == "recovering"
    assert device.error == "output_no_frames"
    output.stop.assert_called_once_with(wait=False)
    output.release.assert_called_once()
    sink.clock.return_value = 2.5
    assert device.poll() == "starting"
    assert not device.error and sink.create.call_count == 2


def test_missing_v4l2_module_never_constructs_an_output(sink):
    sink.runtime.ob.enum_output_types.return_value = []
    sink.device.start()
    assert sink.device.poll() == "recovering"
    assert sink.device.error == "virtual_camera_unavailable"
    sink.create.assert_not_called()


def test_unavailable_output_has_bounded_backoff_until_explicit_disable(sink):
    device = sink.device
    sink.output.start.return_value = False
    device.start()
    for index, deadline in enumerate((0.5, 1.5, 3.5), 1):
        device.start()
        sink.clock.return_value = deadline - 0.01
        assert device.poll() == "recovering"
        assert sink.create.call_count == index
        sink.clock.return_value = deadline
        device.poll()
    sink.clock.return_value = 100.0
    device.start()
    assert device.poll() == "failed"
    assert device.error == "virtual_camera_unavailable"
    assert sink.output.release.call_count == 4
    device.stop()
    assert not device.error
    sink.output.start.return_value = True
    device.start()
    assert device.poll() == "starting"


@pytest.mark.parametrize("seconds", [1, 10])
def test_only_sustained_delivery_restores_retry_budget(sink, seconds):
    device = sink.device
    device.start()
    for delay in (0.5, 1, 2):
        sink.output.active = False
        assert device.poll() == "recovering"
        assert device.error == "output_stopped"
        sink.clock.return_value += delay
        sink.output.active = True
        assert device.poll() == "starting"
        sink.output.total_frames += 1
        assert device.poll() == "ready"
    for _ in range(seconds):
        sink.clock.return_value += 1
        sink.output.total_frames += 1
        assert device.poll() == "ready"
    sink.output.active = False
    assert device.poll() == ("failed" if seconds < 10 else "recovering")


def test_observation_and_cleanup_errors_are_isolated_and_stop_cancels_retries(sink):
    sink.output.stop.side_effect = OSError
    sink.output.total_frames = None
    sink.device.start()
    assert sink.device.poll() == "recovering"
    assert sink.device.error == "output_observation_failed"
    sink.device.close()
    sink.clock.return_value = 100.0
    assert sink.device.poll() == "off"
    assert not sink.device.error
    sink.output.release.assert_called_once()
    sink.create.assert_called_once()


@pytest.fixture
def extension(sink, monkeypatch, tmp_path):
    monkeypatch.setattr(camera, "sys", SimpleNamespace(platform="darwin"))
    workspace = Mock()
    workspace.URLForApplicationWithBundleIdentifier_.return_value.path.return_value = str(tmp_path)
    bindings = Mock()
    bindings.NSWorkspace.sharedWorkspace.return_value = workspace
    monkeypatch.setattr(native, "import_module", lambda _: bindings)
    path = tmp_path / "Contents/PlugIns/mac-virtualcam.plugin/Contents/Info.plist"
    path.parent.mkdir(parents=True)
    uid = str(uuid4()).upper()
    path.write_bytes(
        plistlib.dumps({"CFBundleIdentifier": "com.obsproject.mac-virtualcam", "OBSCameraDeviceUUID": uid})
    )
    return SimpleNamespace(factory=bindings.CameraOutput, uid=uid, path=path)


def test_cmio_tracks_service_consumption_instead_of_submission(sink, extension):
    output = extension.factory.return_value
    output.frames_published = 10
    output.frames_consumed = 0
    output.last_error = ""
    sink.device.start()
    extension.factory.assert_called_once_with(extension.uid)
    sink.create.assert_not_called()
    assert sink.device.poll() == "starting"
    output.frames_consumed = 1
    assert sink.device.poll() == "ready"
    output.frames_published += 80
    sink.clock.return_value = 2.0
    assert sink.device.poll() == "recovering"
    assert sink.device.error == "output_no_frames"
    output.close.assert_called_once()


def test_unavailable_cmio_service_recovers_then_reports_a_native_stop(sink, extension):
    extension.factory.side_effect = OSError
    sink.device.start()
    assert sink.device.poll() == "recovering"
    extension.factory.side_effect = None
    output = extension.factory.return_value
    output.active = False
    sink.clock.return_value = 0.5
    assert sink.device.poll() == "starting"
    assert sink.device.poll() == "recovering"
    assert sink.device.error == "output_stopped"
    output.close.assert_called_once()


@pytest.mark.parametrize(
    "metadata",
    [
        None,
        b"malformed",
        plistlib.dumps({"CFBundleIdentifier": "unknown", "OBSCameraDeviceUUID": str(uuid4())}),
        plistlib.dumps(
            {"CFBundleIdentifier": "com.obsproject.mac-virtualcam", "OBSCameraDeviceUUID": "invalid"}
        ),
    ],
)
def test_missing_or_untrusted_obs_metadata_cannot_open_another_device(sink, extension, metadata):
    if metadata is None:
        extension.path.unlink()
    else:
        extension.path.write_bytes(metadata)
    sink.device.start()
    assert sink.device.poll() == "recovering"
    extension.factory.assert_not_called()
    sink.create.assert_not_called()
