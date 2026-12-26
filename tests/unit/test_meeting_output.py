"""Local publisher contracts independent of native capture drivers."""

import sys
from concurrent.futures import Future
from contextlib import ExitStack, nullcontext
from dataclasses import asdict, replace
from io import BytesIO
from pathlib import Path
from queue import Queue
from threading import Event
from time import monotonic
from typing import Any
from unittest.mock import Mock, patch

import pytest

from solin.core.media import protocol
from solin.core.media.extraction.protocol import SilenceWindow, TerminalSilence
from solin.core.media.extraction.silence import SilenceJob
from solin.core.media.sidecar.__main__ import Control
from solin.core.media.sidecar.background_audio import _Decoder
from solin.core.media.sidecar.hall_leveler import HallLeveler
from solin.core.media.sidecar.meeting_bridge import Bridge, publish_command
from solin.core.media.sidecar.meeting_mix import MIX_INDEX, HallFeedGate, MediaLane
from solin.core.media.sidecar.meeting_output import MeetingCommands, MeetingReply, _Hall
from solin.core.media.sidecar.player import Player
from solin.core.media.sidecar.scene_commands import SceneReply
from solin.core.media.sidecar.source import State

_SETTINGS = protocol.MeetingOutputSettings("bridge", "http://127.0.0.1:8123/group/test/.whip", "private-key")
_OPEN = dict(path=str(Path(__file__)), volume=0.8)


def test_echo_reference_uses_hall_sync_and_never_runs_without_capture() -> None:
    request = replace(_SETTINGS, echo_ref_port=1234, hall_feed_delay_ms=450, fec=False)
    args = publish_command(request)
    assert args[args.index("--echo-ref-port") + 1] == "1234"
    assert args[args.index("--echo-delay-ms") + 1] == "450"
    assert "--no-fec" in args
    assert "--echo-ref-port" not in publish_command(replace(request, hall_feed_mode="none"))
    assert request.token not in repr(request)
    assert protocol.has_composition({"roomId": "private"})


@pytest.mark.parametrize(
    "changes",
    [
        dict(whip_url="https://example.invalid"),
        dict(hall_feed_mode="device"),
        dict(echo_ref_port=65536),
        dict(hall_feed_delay_ms=-1),
        dict(hall_feed_mode="unknown"),
        dict(width=321),
        dict(hall_level="nan"),
    ],
)
def test_invalid_settings_never_launch_a_bridge(changes: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        publish_command(replace(_SETTINGS, **changes))


def test_gate_releases_after_delay_and_return_margin_and_rearms() -> None:
    gate = HallFeedGate(500)
    assert not gate.update(False, 0)
    assert gate.update(True, 1)
    assert gate.update(False, 2)
    assert gate.update(False, 2.99)
    assert gate.update(True, 3)
    assert gate.update(False, 4)
    assert gate.update(False, 4.99)
    assert not gate.update(False, 5)


def test_lane_reports_expire_independently_and_capture_only_attached_sources() -> None:
    event = Event()
    a, b = MediaLane(event), MediaLane(event)
    first, second = Mock(audio_mixers=0), Mock(audio_mixers=0)
    with patch("solin.core.media.sidecar.meeting_mix.monotonic", return_value=0.0) as clock:
        a.report(first, True)
        assert first.audio_mixers == 0
        a.connect(Mock(), True)
        b.connect(Mock(), True)
        assert first.audio_mixers == 1 << MIX_INDEX
        clock.return_value = 1.0
        b.report(second, True)
        assert event.is_set()
        assert b.playing(1.6) and not a.playing(1.6)
        assert not b.playing(3)
        a.report(None, False)
        b.connect(None, False)
        assert first.audio_mixers == second.audio_mixers == 0


def test_routing_failure_retires_only_the_output() -> None:
    lane = MediaLane(Event())
    scene = Mock()
    scene.add.side_effect = RuntimeError
    lane.connect(scene, True)
    source = Mock(audio_mixers=0)
    lane.report(source, True)
    assert lane.failed and source.audio_mixers == 0
    lane.connect(None, False)
    lane.connect(Mock(), True)
    assert not lane.failed and source.audio_mixers == 1 << MIX_INDEX
    lane.report(None, False)


def _job() -> SilenceJob:
    return SilenceJob(SilenceWindow(0, 5000, True, -60), Future(), Event())


def test_foreground_gate_uses_confirmed_tail_and_resets_on_seek_pause_and_mute() -> None:
    lane = MediaLane(Event())
    lane.connect(Mock(), True)
    job = _job()
    with (
        patch("solin.core.media.sidecar.player.Source") as create,
        patch("solin.core.media.sidecar.player.SilenceAnalyzer") as analyzer,
    ):
        analyzer.return_value.submit.return_value = job
        source = create.return_value
        source.has_video = False
        source.native.media_state = State.PLAYING
        source.native.media_duration = 5000
        player = Player(Mock(), meeting=lane)
        try:
            player.command(dict(type="open", epoch=1, rate=1.0, **_OPEN))

            def playing(ms: int) -> bool:
                source.native.media_time = ms
                source.procedures.presentation_us.return_value = ms * 1000
                player.sample()
                player.report_meeting()
                return lane.playing(0)

            assert playing(100)
            job.future.set_result(TerminalSilence(3_500_001))
            assert playing(3500)
            assert not playing(3501)
            assert not player.snapshot(1)["audioSilent"]  # no GUI meter requested
            player.command(dict(type="seek", position=400))
            assert playing(400)
            player.command(dict(type="pause"))
            player.report_meeting()
            assert not lane.playing(0)
            player.command(dict(type="play"))
            assert playing(500)
            player.command(dict(type="volume", volume=0))
            assert not playing(600)
            player.command(dict(type="volume", volume=1))
            assert playing(700)
            player.command(dict(type="stop"))
            assert not lane.playing(0)
        finally:
            player.shutdown()


def test_unverified_live_gap_does_not_open_the_hall() -> None:
    lane = MediaLane(Event())
    lane.connect(Mock(), True)
    with (
        patch("solin.core.media.sidecar.player.Source") as create,
        patch("solin.core.media.sidecar.activity.MediaAudioActivity.sample", return_value=True),
    ):
        source = create.return_value
        source.has_video = False
        source.native.media_state = State.PLAYING
        source.native.media_duration = 5000
        source.native.media_time = 1200
        player = Player(Mock(), meeting=lane)
        try:
            player.command(
                dict(
                    type="open",
                    epoch=1,
                    rate=1.0,
                    volume=1.0,
                    monitorAudio=True,
                    path="https://example.invalid/song.wav",
                )
            )
            player.sample()
            player.report_meeting()
            assert player.snapshot(1)["audioSilent"]
            assert lane.playing(0)
        finally:
            player.shutdown()


def test_background_uses_effective_duck_gain_and_presentation_clock() -> None:
    lane = MediaLane(Event())
    lane.connect(Mock(), True)
    job = _job()
    job.future.set_result(TerminalSilence(3_000_000))
    with (
        patch("solin.core.media.sidecar.background_audio.Source") as create,
        patch("solin.core.media.sidecar.background_audio.SilenceAnalyzer") as analyzer,
        patch("solin.core.media.sidecar.background_audio.monotonic", return_value=1.0) as now,
    ):
        analyzer.return_value.submit.return_value = job
        source = create.return_value
        source.native.media_state = State.PLAYING
        source.native.media_duration = 5000
        source.native.media_time = 1000
        decoder = _Decoder(Mock(), Mock(), lane)
        try:
            decoder.step(dict(type="background_open", serial=1, muted=False, **_OPEN))
            decoder.step(None)
            assert lane.playing(0)
            decoder.step(dict(type="background_update", serial=1, muted=True))
            assert lane.playing(0)
            now.return_value = 1.3
            decoder.step(None)
            assert not lane.playing(0)
            decoder.step(dict(type="background_update", serial=1, muted=False))
            now.return_value = 1.6
            source.native.media_time = 3000
            source.procedures.presentation_us.return_value = 2_999_999
            decoder.step(None)
            assert lane.playing(0)
            source.procedures.presentation_us.return_value = 3_000_000
            decoder.step(None)
            assert not lane.playing(0)
        finally:
            decoder.close()


def test_hall_is_muted_before_activation_and_never_on_the_recording_track() -> None:
    runtime = Mock()
    runtime.ob.enum_source_types.return_value = ["pulse_input_capture"]
    source = runtime.ob.Source.create_private.return_value
    with ExitStack() as stack:
        hall = _Hall(runtime, stack, replace(_SETTINGS, hall_feed_delay_ms=300, hall_level="12"), True)
        assert source.audio_mixers == 1 << MIX_INDEX
        runtime.lib.obs_source_set_sync_offset.assert_called_once_with(source._ptr, 300_000_000)
        runtime.lib.obs_source_set_muted.assert_called_once_with(source._ptr, True)
        assert hall.leveler.gain_db == 12
        hall.update(False, 1)
        hall.update(False, 2)
        runtime.lib.obs_source_set_muted.assert_called_with(source._ptr, False)
    runtime.lib.obs_set_output_source.assert_called_with(3, runtime.ffi.NULL)
    source.release.assert_called_once()


def test_delay_edit_protects_the_previous_and_next_mixer_tail() -> None:
    gate = HallFeedGate(300)
    gate.update(True, 0)
    gate.update(False, 1)
    gate.set_delay(600)
    assert gate.update(False, 2)
    gate.set_delay(0)
    assert gate.update(False, 2)
    gate.set_delay(600)
    gate.set_delay(0)
    assert not gate.update(False, 2.11)
    gate.update(True, 3)
    gate.update(False, 4)
    assert not gate.update(False, 4.51)


def test_live_adjustments_reuse_capture_and_publisher_and_ignore_stale_controls() -> None:
    runtime = Mock()
    runtime.ob.enum_source_types.return_value = ["pulse_input_capture"]
    source = runtime.ob.Source.create_private.return_value
    filters = [Mock(), Mock(), Mock()]
    runtime.ob.Filter.create.side_effect = filters
    replies: Queue[dict] = Queue()
    published = Event()
    adjusted = Event()
    commands = MeetingCommands(runtime, lambda reply: replies.put(reply.message))
    with (
        patch("solin.core.media.sidecar.meeting_output.connect_media"),
        patch("solin.core.media.sidecar.meeting_output.Bridge") as publisher,
    ):
        bridge = publisher.return_value
        bridge.failed = False
        bridge.level.return_value = -20.0
        bridge.start.side_effect = lambda _: published.set()
        bridge.set_echo_delay.side_effect = lambda _: adjusted.set()
        try:
            request = replace(_SETTINGS, audio_only=True, hall_level="off", echo_ref_port=9000)
            commands.submit(dict(operation="start", serial=5, settings=asdict(request)))
            assert published.wait(3)
            assert not any(f.enabled for f in filters)
            update = dict(operation="audio", serial=5, audio=dict(device="mixer", delay_ms=400, level="12"))
            commands.submit(update | {"serial": 4})
            commands.submit(update | {"serial": 6})
            commands.submit(update | {"audio": dict(device="", delay_ms=5001, level="auto")})
            commands.submit(update)
            assert adjusted.wait(3)
            assert all(f.enabled for f in filters)
            source.update.assert_called_once_with({"device_id": "mixer"})
            runtime.lib.obs_source_set_sync_offset.assert_called_with(source._ptr, 400_000_000)
            bridge.set_echo_delay.assert_called_once_with(400)

            def wait_for_gain(expected: int) -> None:
                deadline = monotonic() + 3
                while monotonic() < deadline:
                    reply = replies.get(timeout=max(0, deadline - monotonic()))
                    assert reply["serial"] == 5 and reply.get("state") != "failed"
                    if reply.get("gain") == expected:
                        return
                pytest.fail(f"Publisher never reported gain {expected}")

            wait_for_gain(12)
            commands.submit(update | {"audio": dict(device="", delay_ms=400, level="off")})
            wait_for_gain(0)
            assert not any(f.enabled for f in filters)
            bridge.set_echo_delay.assert_called_once()
            bridge.close.assert_not_called()
            runtime.ob.Source.create_private.assert_called_once()
            runtime.ob.add_raw_audio_callback.assert_called_once()
        finally:
            commands.close()
        bridge.close.assert_called_once()
        source.release.assert_called_once()


def test_partial_filter_failure_releases_attached_filters() -> None:
    ob, source, gain = Mock(), Mock(), Mock()
    ob.Filter.create.side_effect = [gain, RuntimeError()]
    with pytest.raises(RuntimeError), ExitStack() as stack:
        HallLeveler(ob, source, "auto", stack)
    source.remove_filter.assert_called_once_with(gain)
    gain.release.assert_called_once()


def test_audio_only_exit_reports_failure_and_releases_callback_before_retry() -> None:
    replies: Queue[MeetingReply] = Queue()
    runtime = Mock()

    def collect_state(reply: MeetingReply) -> None:
        # Level samples can arrive while the short-lived publisher is starting.
        if reply.message["type"] == "meeting_state":
            replies.put(reply)

    commands = MeetingCommands(runtime, collect_state)
    request = asdict(replace(_SETTINGS, audio_only=True, video_kbps=0, hall_feed_mode="none"))
    with (
        patch("solin.core.media.sidecar.meeting_output.connect_media"),
        patch(
            "solin.core.media.sidecar.meeting_output.publish_command",
            return_value=[sys.executable, "-c", "pass"],
        ),
    ):
        try:
            commands.submit(dict(operation="start", serial=1, settings=request))
            assert replies.get(timeout=5).message["state"] == "starting"
            assert replies.get(timeout=5).message["state"] == "failed"
            runtime.ob.remove_raw_audio_callback.assert_called_once_with(
                runtime.ob.add_raw_audio_callback.return_value, MIX_INDEX
            )
            runtime.ob.VideoEncoder.create.assert_not_called()
            commands.submit(dict(operation="stop", serial=3))
            commands.submit(dict(operation="start", serial=2, settings=request))
            assert replies.get(timeout=5).message["state"] == "idle"
        finally:
            commands.close()
    runtime.ob.add_raw_audio_callback.assert_called_once()


def test_backpressure_never_requires_a_free_queue_slot_to_stop() -> None:
    changed = Event()
    bridge = Bridge(changed, Mock())
    bridge.start([sys.executable, "-c", "from threading import Event; Event().wait(10)"])
    try:
        chunk = bytes(65536)
        for i in range(500):
            bridge.video(i, chunk)
        assert changed.is_set() and bridge.failed
    finally:
        bridge.close()


def test_room_program_never_enables_the_camera_or_recorder() -> None:
    runtime = Mock()
    runtime.graphics.side_effect = nullcontext
    output = BytesIO()
    control = Control(runtime, output)
    control._inbox.put(SceneReply(dict(type="scene_result", programId="local", virtualCamera=False)))
    with patch.object(control, "_camera") as camera, patch.object(control, "_recording") as recording:
        recording.due = None
        control.run(BytesIO(protocol.encode(dict(type="recording", operation="start"))))
        output.seek(0)
        reply = protocol.read_message(output)
        assert reply and reply["programId"] == "local"
        camera.start.assert_not_called()
        assert not recording.submit.call_args.args[1]
