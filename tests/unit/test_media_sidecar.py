"""Exercise deferred OBS actions without loading native libraries or Qt."""

from contextlib import contextmanager, nullcontext
from io import BytesIO
from pathlib import Path
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, call, patch

from solin.core.media import protocol
from solin.core.media.framing import ImageTransform
from solin.core.media.sidecar.__main__ import Control
from solin.core.media.sidecar.graph import Graph
from solin.core.media.sidecar.player import Player
from solin.core.media.sidecar.source import Source, State

_OPEN = dict(type="open", epoch=1, path=str(Path(__file__)), volume=0.75, rate=1.0)


class TransportTests(TestCase):
    def setUp(self) -> None:
        self.source = Mock(has_video=False)
        self.native = self.source.native
        self.native.media_state = State.PLAYING
        self.native.media_time = 0
        self.native.media_duration = 6000
        self.native.volume = _OPEN["volume"]
        self.source.ready.return_value = False
        self.create = self.enterContext(
            patch("solin.core.media.sidecar.player.Source", return_value=self.source)
        )
        self.player = Player(Mock())
        self.addCleanup(self.player.close)
        self.player.command(_OPEN)

    def test_trim_applies_at_decode_and_seek_and_replays_after_a_late_end_sample(self):
        self.player.command(_OPEN | {"startTrimTicks": 9_990_001, "endTrimTicks": 19_990_001})
        self.assertEqual(self.create.call_args.kwargs["offset"], 1000)
        self.source.ready.return_value = True
        self.native.media_time = 1200
        self.player.sample()
        state = self.player.snapshot(1)
        self.assertEqual((state["position"], state["duration"]), (200, 3000))
        self.player.command(dict(type="seek", position=500))
        self.source.seek.assert_called_once_with(1500)
        self.native.media_time = 4100
        self.source.procedures.presented.return_value = False
        self.player.sample()
        self.assertEqual(self.player.snapshot(1)["position"], 500)
        self.source.procedures.presented.return_value = True
        self.native.media_time = 1500
        self.player.sample()
        self.assertEqual(self.player.snapshot(1)["state"], "playing")
        self.source.close.reset_mock()
        self.native.media_time = 4200
        self.player.sample()
        self.player.sample()
        state = self.player.snapshot(1)
        self.assertEqual((state["state"], state["position"]), ("ended", 3000))
        self.source.close.assert_called_once()
        self.assertIsNone(self.player.interval)
        self.player.command(dict(type="play"))
        self.assertEqual(self.create.call_args.kwargs["offset"], 1000)
        self.assertEqual(self.player.snapshot(1)["position"], 0)

    def test_fixed_end_survives_shorter_media_and_free_end_tracks_eof(self):
        message = _OPEN | {"baseDurationTicks": 80_000_123, "startTrimTicks": 10_000_001}
        self.source.ready.return_value = True
        self.native.media_time = 1001
        self.player.command(message | {"endTrimTicks": 40_000_123})
        self.player.sample()
        self.assertEqual(self.player.snapshot(1)["duration"], 2999)
        self.native.media_time = 4000
        self.player.sample()
        self.assertEqual(self.player.snapshot(1)["state"], "ended")
        self.player.command(message)
        self.player.sample()
        self.assertEqual(self.player.snapshot(2)["duration"], 4999)

    def test_fixed_end_past_decoded_eof_rejects_the_cut(self):
        self.player.command(_OPEN | {"baseDurationTicks": 80_000_000, "endTrimTicks": 10_000_000})
        self.source.ready.return_value = True
        self.player.sample()
        self.assertEqual(self.player.snapshot(1)["state"], "error")

    def test_fixed_cutoff_is_enforced_even_before_the_duration_arrives(self):
        self.native.media_duration = 0
        self.native.media_time = 1500
        self.player.command(_OPEN | {"baseDurationTicks": 40_000_000, "endTrimTicks": 25_000_000})
        self.player.sample()
        self.assertEqual(self.player.snapshot(1)["state"], "ended")

    def test_trim_waits_for_duration_and_ignores_a_tail_overlapping_the_start(self):
        self.player.command(_OPEN | {"startTrimTicks": 10_000_000, "endTrimTicks": 50_000_000})
        self.source.ready.return_value = True
        self.native.media_duration = 0
        self.native.media_time = 1100
        self.player.sample()
        self.assertEqual(self.player.snapshot(1)["position"], 100)
        self.native.media_duration = 6000
        self.player.sample()
        self.assertEqual(self.player.snapshot(1)["duration"], 5000)
        self.native.media_state = State.ENDED
        self.player.sample()
        self.assertEqual(self.player.snapshot(1)["position"], 5000)
        self.player.command(_OPEN)
        self.native.media_state = State.PLAYING
        self.player.sample()
        self.assertEqual(self.player.snapshot(2)["duration"], 6000)

    def test_invalid_start_paused_never_reaches_the_decoder(self):
        self.create.reset_mock()
        for value in (1, None, "false"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.player.command(_OPEN | {"startPaused": value})
        self.player.fail()
        self.player.command(dict(type="play"))
        self.create.assert_not_called()

    def test_invalid_trim_never_reaches_the_decoder(self):
        self.create.reset_mock()
        for value in (-1, True, 1.5, 2**63):
            for field in ("endTrimTicks", "baseDurationTicks"):
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    self.player.command(_OPEN | {field: value})
        with self.assertRaises(ValueError):
            self.player.command(
                _OPEN
                | {"startTrimTicks": 10_000_000, "baseDurationTicks": 30_000_000, "endTrimTicks": 20_000_000}
            )
        self.create.assert_not_called()

    def test_play_during_a_paused_seek_to_the_cutoff_never_resumes_the_removed_tail(self):
        self.player.command(_OPEN | {"startTrimTicks": 10_000_000, "endTrimTicks": 20_000_000})
        self.source.ready.return_value = True
        self.native.media_time = 1200
        self.player.sample()
        self.player.command(dict(type="pause"))
        self.native.media_state = State.PAUSED
        self.player.sample()
        self.player.command(dict(type="seek", position=9000))
        self.assertEqual(self.player.snapshot(1)["position"], 3000)
        self.source.seek.assert_called_once_with(3999)
        self.player.command(dict(type="play"))
        self.native.media_play_pause.assert_called_once_with(True)
        self.assertEqual(self.player.snapshot(1)["state"], "ended")

    def test_paused_seek_to_end_holds_the_last_in_range_frame_until_rewound(self):
        self.player.command(_OPEN | {"startTrimTicks": 10_000_000, "endTrimTicks": 20_000_000})
        self.source.ready.return_value = True
        self.player.command(dict(type="pause"))
        self.player.command(dict(type="seek", position=3000))
        self.source.procedures.presented.return_value = False
        self.player.sample()
        self.native.media_state = State.PAUSED
        self.native.media_time = 3999
        self.source.procedures.presented.return_value = True
        self.player.sample()
        self.assertEqual(self.player.snapshot(1)["position"], 3000)
        self.player.command(dict(type="seek", position=0))
        self.player.command(dict(type="play"))
        self.native.media_state = State.PLAYING
        self.native.media_time = 1000
        self.player.sample()
        state = self.player.snapshot(1)
        self.assertEqual((state["state"], state["position"]), ("playing", 0))

    def test_decoding_cannot_run_into_the_removed_tail_while_waiting_for_video(self):
        self.player.command(_OPEN | {"endTrimTicks": 50_000_000})
        self.native.media_time = 1100
        self.player.sample()
        self.assertEqual(self.player.snapshot(1)["state"], "ended")

    def test_pause_at_open_survives_eof_while_preparing_the_last_frame(self):
        self.player.command(_OPEN | {"startTrimTicks": 59_000_000})
        self.player.command(dict(type="pause"))
        self.native.media_state = State.ENDED
        self.native.media_time = 6000
        self.source.ready.return_value = True
        self.source.procedures.presented.return_value = False
        self.player.sample()
        self.source.seek.assert_called_once_with(5900)
        self.native.media_state = State.PAUSED
        self.native.media_time = 5900
        self.source.procedures.presented.return_value = True
        self.player.sample()
        state = self.player.snapshot(1)
        self.assertEqual((state["state"], state["position"], state["duration"]), ("paused", 0, 100))

    def test_zero_hold_disables_meter_and_local_analysis_even_when_requested(self):
        with patch("solin.core.media.sidecar.player.playback_silence_hold_ms", return_value=0):
            player = Player(Mock())
        self.addCleanup(player.shutdown)
        self.source.ready.return_value = True
        with patch("solin.core.media.sidecar.player.SilenceAnalyzer") as analyzer:
            player.command(_OPEN | {"monitorAudio": True})
            player.sample()
            player.command(dict(type="monitor_audio", enabled=True))
            self.assertIs(player.snapshot(1)["audioSilent"], False)
            player.runtime.ob.VolumeMeter.create.assert_not_called()
            analyzer.assert_not_called()

    def test_monitor_retirement_defers_cache_release_until_the_last_file_read(self):
        released = []
        with patch("solin.core.media.sidecar.player.playback_silence_hold_ms", return_value=700):
            player = Player(Mock(), on_release=released.append)
        self.addCleanup(player.shutdown)
        player.command(_OPEN | {"leased": True})
        self.source.ready.return_value = True
        create = player.runtime.ob.VolumeMeter.create
        player.sample()
        create.assert_not_called()
        self.assertIs(player.snapshot(1)["audioSilent"], False)

        started = Event()
        resume = Event()

        def pending(*args, **kwargs):
            started.set()
            assert resume.wait(5)

        with patch("solin.core.media.extraction.silence.extract", side_effect=pending):
            try:
                player.command(dict(type="monitor_audio", enabled=True))
                player.command(dict(type="monitor_audio", enabled=True))
                player.sample()
                self.assertTrue(started.wait(5))
                create.assert_called_once()
                player.command(dict(type="monitor_audio", enabled=False))
                create.return_value.release.assert_called_once()
                player.command(_OPEN | {"epoch": 2})
                self.assertEqual(released, [])
                self.assertIs(player.snapshot(2)["audioSilent"], False)
            finally:
                resume.set()
        player.shutdown()
        self.assertEqual(released, [1])

    def test_startup_pause_and_latest_seek_wait_for_presentation_and_transport(self) -> None:
        self.player.command(dict(type="pause"))
        self.player.command(dict(type="seek", position=700))
        self.player.command(dict(type="volume", volume=0.3))
        self.player.command(dict(type="seek", position=1200))
        self.player.command(dict(type="rate", rate=1.5))
        self.native.media_time = 80
        self.player.sample()
        self.assertEqual(self.native.volume, 0)
        self.native.media_play_pause.assert_not_called()
        self.source.seek.assert_not_called()
        self.source.set_speed.assert_called_with(150)
        self.assertEqual(self.player.snapshot(1)["state"], "opening")

        self.source.ready.return_value = True
        self.source.procedures.presented.return_value = False
        self.player.sample()
        self.native.media_play_pause.assert_called_once_with(True)
        self.source.seek.assert_called_once_with(1200)
        self.native.media_state = State.PAUSED
        self.player.sample()
        self.assertEqual(self.player.snapshot(1)["state"], "opening")
        self.native.media_time = 1200
        self.source.procedures.presented.return_value = True
        self.player.sample()
        self.assertEqual(self.player.snapshot(1)["state"], "paused")
        self.assertIsNone(self.player.interval)
        self.player.command(dict(type="play"))
        self.assertEqual(self.native.volume, 0.3)
        self.assertIsNotNone(self.player.interval)

    def test_seek_holds_target_across_old_samples_then_accepts_a_backward_jump(self) -> None:
        self.native.media_time = 4500
        self.source.ready.return_value = True
        self.player.sample()
        self.player.command(dict(type="seek", position=300))
        self.source.procedures.presented.return_value = False
        self.player.sample()
        self.assertEqual(self.player.snapshot(1)["position"], 300)
        self.native.media_time = 320
        self.source.procedures.presented.return_value = True
        self.player.sample()
        self.assertEqual(self.player.snapshot(1)["position"], 320)
        self.assertEqual(self.native.volume, 0.75)

    def test_terminal_causes_release_the_decoder_and_stop_scheduling(self) -> None:
        for state in (State.ERROR, State.ENDED):
            with self.subTest(state=state):
                self.source.close.reset_mock()
                self.native.media_state = state
                self.player.sample()
                self.assertEqual(self.player.snapshot(1)["state"], state.name.lower())
                self.assertIsNone(self.player.interval)
                self.player.close()
                self.source.close.assert_called_once()
                self.player.command(_OPEN)

    def test_stop_during_startup_cancels_pending_pause_and_seek(self) -> None:
        self.player.command(dict(type="pause"))
        self.player.command(dict(type="seek", position=100))
        self.player.command(dict(type="stop"))
        self.player.sample()
        self.assertEqual(self.player.snapshot(1)["position"], 0)
        self.assertEqual(self.player.snapshot(1)["state"], "stopped")
        self.assertIsNone(self.player.interval)
        self.source.seek.assert_not_called()
        self.source.close.assert_called_once()


class NativeBoundaryTests(TestCase):
    def test_first_render_and_subsequent_motion_use_the_open_content_framing(self) -> None:
        runtime = Mock()
        runtime.ob.Alignment.CENTER = 0
        runtime.ob.BoundsType.SCALE_INNER = 2
        player = Player(runtime)
        self.addCleanup(player.close)
        view = player.graph.add(320, 320, self.fail)
        positions = []

        @contextmanager
        def graphics():
            yield
            # A render callback can borrow the graph as soon as each graphics lock is released.
            if view.source is not None:
                positions.append(runtime.ob.TransformInfo.call_args.kwargs["pos"])

        runtime.graphics.side_effect = graphics
        with patch("solin.core.media.sidecar.player.ContentSource") as create:
            content = create.return_value
            content.upload.return_value = (32, 24)
            content.native.width, content.native.height = content.upload.return_value
            initial = protocol.encode_framing(ImageTransform(2, 1.5, -1))
            player.command(dict(type="open_content", framing=initial))
            player.command(dict(type="frame"))
            self.assertEqual(positions[0], (320, 80))
            self.assertIsNone(player.interval)
            # Animating to the already displayed crop must leave the scheduler idle.
            player.command(dict(type="framing", zoom=2, x=0.5, y=-0.25, animate=True))
            self.assertIsNone(player.interval)

            for framing, animated in ((ImageTransform(), True), (None, False)):
                player.command(dict(type="open_content", framing=protocol.encode_framing(framing)))
                player.command(dict(type="frame"))
                player.command(dict(type="framing", zoom=2, x=0, y=0, animate=True))
                self.assertEqual(player.interval is not None, animated)

    def test_start_paused_is_silent_before_decode_and_restores_latest_volume_on_play(self):
        runtime = Mock()
        native = runtime.ob.Source.borrow.return_value
        native.media_state = State.PLAYING
        native.media_time = 1100
        native.media_duration = 6000
        volumes = []
        native.update.side_effect = lambda settings: volumes.append(native.volume)
        player = Player(runtime)
        self.addCleanup(player.shutdown)
        with patch("solin.core.media.sidecar.source._MediaProcedures") as procedures:
            procedures.return_value.audio_only.return_value = True
            procedures.return_value.presented.return_value = False
            player.command(_OPEN | {"startPaused": True, "startTrimTicks": 10_000_000})
        self.assertEqual(volumes, [0.0])
        player.command(dict(type="volume", volume=0.4))
        player.sample()
        native.media_play_pause.assert_called_once_with(True)
        self.assertEqual((native.volume, native.media_time), (0.0, 1000))
        self.assertEqual(player.snapshot(1)["state"], "opening")
        native.media_state = State.PAUSED
        player.sample()
        self.assertEqual(player.snapshot(1)["state"], "opening")
        procedures.return_value.presented.return_value = True
        player.sample()
        self.assertEqual(player.snapshot(1)["state"], "paused")
        self.assertIsNone(player.interval)
        self.assertEqual(native.volume, 0.0)
        player.command(dict(type="play"))
        native.media_play_pause.assert_called_with(False)
        self.assertEqual(native.volume, 0.4)

    def test_hidden_playback_retains_only_the_latest_frame_until_pause(self) -> None:
        runtime = Mock()
        runtime.graphics.side_effect = nullcontext
        source = runtime.ob.Source.borrow.return_value
        source.media_state = State.PLAYING
        source.width, source.height = 640, 360
        source.media_duration = 5000
        source.media_time = 100
        player = Player(runtime)
        self.addCleanup(player.close)
        with patch("solin.core.media.sidecar.source._MediaProcedures"):
            player.command(_OPEN)
        render = runtime.ob.add_main_render_callback.call_args.args[0]
        frames = [object(), object(), object()]
        runtime.lib.obs_source_get_frame.side_effect = frames
        render(640, 360)
        player.sample()
        render(640, 360)
        render(640, 360)
        player.command({"type": "pause"})
        source.media_state = State.PAUSED
        player.sample()
        player.set_rendering(True)
        runtime.lib.obs_source_set_video_frame.assert_called_with(source._ptr, frames[-1])
        self.assertEqual(
            runtime.lib.obs_source_release_frame.call_args_list,
            [call(source._ptr, frame) for frame in frames],
        )
        source.media_play_pause.assert_called_once_with(True)
        self.assertIsNone(player.interval)

    def test_rejected_input_releases_monitoring_showing_and_render_callback(self) -> None:
        runtime = Mock()
        source = runtime.ob.Source.borrow.return_value
        source.update.side_effect = RuntimeError
        with patch("solin.core.media.sidecar.source._MediaProcedures"), self.assertRaises(RuntimeError):
            Source(runtime, "track.wav", 0.5, 125)
        runtime.ob.remove_main_render_callback.assert_called_once_with(
            runtime.ob.add_main_render_callback.return_value
        )
        runtime.lib.obs_source_dec_active.assert_called_once_with(source._ptr)
        runtime.lib.obs_source_dec_showing.assert_called_once_with(source._ptr)
        runtime.lib.obs_source_release.assert_called_once_with(
            runtime.lib.obs_source_create_private.return_value
        )

    def test_views_keep_their_placement_and_follow_a_replaced_decoder(self) -> None:
        runtime = Mock()
        runtime.graphics.side_effect = nullcontext
        runtime.ob.BoundsType.SCALE_INNER = 2
        runtime.ob.Alignment.CENTER = 0
        scenes = [Mock(), Mock(), Mock()]
        runtime.ob.Scene.create_private.side_effect = scenes
        graph = Graph(runtime)
        wide = graph.add(160, 90, self.fail)
        self.assertIsNone(wide.source)
        graph.attach(Mock())
        first = wide.source
        tall = graph.add(90, 160, self.fail)
        self.assertIsNotNone(first)
        self.assertIsNot(tall.source, first)
        self.assertEqual(
            [c.kwargs["bounds"] for c in runtime.ob.TransformInfo.call_args_list], [(160, 90), (90, 160)]
        )
        graph.remove(tall)
        self.assertIs(wide.source, first)
        graph.close()
        self.assertIsNone(wide.source)
        graph.attach(Mock())
        self.assertIsNotNone(wide.source)
        self.assertIsNot(wide.source, first)
        graph.remove(wide)
        for scene in scenes:
            scene.release.assert_called_once()

    def test_scene_failure_during_source_replacement_is_local_to_the_view(self) -> None:
        runtime = Mock()
        runtime.graphics.side_effect = nullcontext
        runtime.ob.BoundsType.SCALE_INNER = 2
        runtime.ob.Alignment.CENTER = 0
        graph = Graph(runtime)
        self.addCleanup(graph.close)
        errors = []
        broken = graph.add(320, 180, errors.append)
        healthy = graph.add(320, 240, self.fail)
        graph.attach(Mock())
        graph.close()
        runtime.ob.Scene.create_private.side_effect = [RuntimeError("allocation"), Mock()]
        graph.attach(Mock())
        self.assertIsNone(broken.source)
        self.assertIsNotNone(healthy.source)
        self.assertEqual(len(errors), 1)

    def test_initial_crop_and_motion_start_are_local_to_each_view(self) -> None:
        runtime = Mock()
        runtime.graphics.side_effect = nullcontext
        runtime.ob.Alignment.CENTER = 0
        graph = Graph(runtime)
        self.addCleanup(graph.close)
        graph.attach(Mock(width=32, height=24), framing=ImageTransform(2, 1.5, 0))
        square = graph.add(320, 320, self.fail)
        wide = graph.add(640, 240, self.fail)
        self.assertEqual(square.motion.current.norm_x, 0.5)
        self.assertEqual(wide.motion.current.norm_x, 0)
        graph.frame_still(ImageTransform(2, 0.5, 0), animate=True)
        self.assertFalse(square.motion.is_active)
        self.assertTrue(wide.motion.is_active)
        graph.remove(square)
        self.assertTrue(graph.animating)
        graph.frame_still(ImageTransform(), animate=False)
        self.assertFalse(graph.animating)
        self.assertEqual(wide.motion.current, ImageTransform())

    def test_stale_epochs_cannot_replace_or_stop_current_media(self) -> None:
        commands = [
            _OPEN | {"epoch": 2},
            _OPEN,
            {"type": "stop", "epoch": 1},
            {"type": "preview", "epoch": 2, "endpoint": "", "width": 0, "height": 0},
            {"type": "ping"},
        ]
        incoming = BytesIO(b"".join(map(protocol.encode, commands)))
        output = BytesIO()
        with patch("solin.core.media.sidecar.player.Source") as create:
            create.return_value.native.media_state = State.PLAYING
            create.return_value.native.media_time = create.return_value.native.media_duration = 0
            create.return_value.ready.return_value = False
            runtime = Mock()
            runtime.graphics.side_effect = nullcontext
            Control(runtime, output).run(incoming)
        create.assert_called_once()
        create.return_value.close.assert_called_once()
        output.seek(0)
        messages = list(iter(lambda: protocol.read_message(output), None))
        self.assertEqual([m["epoch"] for m in messages if m["type"] == "state"], [2])
        self.assertEqual(messages[-1]["type"], "pong")
