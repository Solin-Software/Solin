"""Playback contracts at the presenter and transport boundary."""

import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, get_ident
from unittest.mock import patch

from PySide6.QtCore import QObject
from PySide6.QtGui import QGuiApplication, QImage
from PySide6.QtTest import QSignalSpy

from solin.core.media.assets.service import MediaAssetService
from solin.core.media.framing import ImageTransform
from solin.core.media.protocol import MAX_OUTPUTS
from solin.features.automations.events import AutomationEvents
from solin.features.media_tree.details import MediaDetails
from solin.features.media_tree.domain import Node
from solin.features.playback.presenter import Playback
from solin.features.playback.queue import Order, Queue
from solin.features.playback.service import PlaybackService
from solin.features.playback.tree import tree_tracks
from solin.features.profiles.model import ProfileData
from solin.features.profiles.preferences import Preferences
from tests.support.playback import Transport, simulate_playback, start_playback, tracks
from tests.support.qml import require_type
from tests.support.qt import owned
from tests.support.signals import wait_for_signal


class QueueTests(unittest.TestCase):
    def test_off_and_single_track_never_advance_without_repeat(self):
        for order, count in ((Order.OFF, 3), (Order.NEXT, 1), (Order.RANDOM, 1)):
            queue = Queue(tracks(count), count - 1, order)
            self.assertFalse(queue.advance(False))
            self.assertTrue(queue.advance(True))
            self.assertEqual(queue.index, count - 1)

    def test_random_cycles_cover_the_queue_without_adjacent_repeats(self):
        queue = Queue(tracks(5), 2, Order.RANDOM)
        played = [queue.index]
        for _ in range(4):
            self.assertTrue(queue.advance(False))
            played.append(queue.index)
        self.assertEqual(set(played), set(range(5)))
        self.assertFalse(queue.advance(False))
        for _ in range(5):
            self.assertTrue(queue.advance(True))
            played.append(queue.index)
        self.assertNotEqual(played[4], played[5])
        self.assertEqual(set(played[5:]), set(range(5)))


class PlaybackServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def test_command_observer_sees_confirmed_state_without_a_presenter(self):
        simulate_playback(self)
        owner = owned(self, QObject())
        settings = Preferences(ProfileData(), owner)
        service = PlaybackService(settings, owner)
        self.addCleanup(service.wait_for_shutdown)
        engine = require_type(service.engine, Transport)
        items = tracks(2)
        service.request(items, items[0].key, order=Order.NEXT)
        wait_for_signal(service.trackChanged)
        epoch = service.epoch

        def advance_on_progress():
            if service.position:
                service.skip(1)

        service.timelineChanged.connect(advance_on_progress)
        engine.report("playing", position=300)
        self.assertEqual(service.current, items[0])
        self.assertEqual(service.epoch, epoch)
        engine.report("ended")
        self.assertEqual(service.current, items[1])
        engine.report("playing", epoch=epoch)
        self.assertFalse(service.locked)
        service.shutdown()
        service.request(items, items[0].key)
        self.assertFalse(service.selecting)
        self.assertFalse(service.has_session)


class PlaybackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self) -> None:
        simulate_playback(self)
        self.owner = owned(self, QObject())
        self.settings = Preferences(ProfileData(), self.owner)
        self.assets = MediaAssetService(None)
        self.addCleanup(self.assets.close)
        self.player = Playback(self.settings, self.owner, self.assets)
        self.addCleanup(self.player.wait_for_shutdown)
        self.transport = require_type(self.player.findChild(Transport), Transport)

    def test_direct_play_ends_after_the_selected_track_by_default(self):
        start_playback(self.player, 3, 1)
        self.assertEqual(self.player.order, Order.OFF)
        self.transport.report("ended")
        self.assertFalse(self.player.hasSession)

    def test_protected_transport_keeps_the_current_epoch_until_pause_or_end(self):
        player, engine = self.player, self.transport
        blocked = QSignalSpy(player.manualChangeBlocked)
        self.settings.setOrder(Order.NEXT.value)
        start_playback(player, 2)
        engine.report("playing")
        epoch = engine.epoch
        before = engine.commands.copy()
        player.seek(5500)
        player.skip(-1)
        player.toggle(1)
        player.request(tracks(3), "2")
        self.assertFalse(player.selecting)
        self.assertEqual(
            player.present("Page", QImage(4, 4, QImage.Format.Format_RGB32), source="browser"), 0
        )
        self.assertEqual(blocked.count(), 4)
        self.assertEqual(engine.commands, before)
        self.assertEqual(player.epoch, epoch)
        player.toggle(0)
        self.assertEqual(engine.commands[-1]["action"], "pause")
        engine.report("paused")
        player.seek(5500)
        self.assertEqual(engine.commands[-1]["position"], 5500)
        engine.report("playing")
        engine.report("ended")
        self.assertEqual(player.index, 1)
        self.assertGreater(engine.epoch, epoch)
        engine.report("playing")
        engine.report("paused", epoch=epoch)
        self.assertTrue(player.locked)
        engine.report("ended")
        self.assertFalse(player.locked)
        self.assertFalse(player.hasSession)

    def test_queued_selection_rechecks_protection_at_delivery(self):
        start_playback(self.player, 2)
        self.transport.report("paused")
        epoch = self.player.epoch
        blocked = QSignalSpy(self.player.manualChangeBlocked)
        self.player.request(tracks(3), "2", order=Order.NEXT)
        self.transport.report("playing")
        wait_for_signal(self.player.selectionChanged)
        self.assertEqual(blocked.count(), 1)
        self.assertEqual(self.player.epoch, epoch)
        self.assertEqual(self.player.order, Order.OFF)
        self.assertEqual(self.player.count, 2)

    def test_trim_is_per_occurrence_and_does_not_change_the_source_or_engine_timeline(self):
        first = tracks(1)[0]
        cut = replace(first, key="cut", start_trim_ticks=12_490_001, end_trim_ticks=7_490_001)
        self.player.request((cut, first), cut.key, order=Order.NEXT)
        wait_for_signal(self.player.trackChanged)
        rows = self.player.property("rows")
        role = next(role for role, name in rows.roleNames().items() if name == b"track")
        self.assertEqual(rows.data(rows.index(0), role)["duration"], 8000)
        self.assertEqual(rows.data(rows.index(1), role)["duration"], first.duration)
        self.assertEqual(self.player.property("current")["duration"], 8000)
        self.assertEqual(cut.duration, first.duration)
        command = self.transport.commands[-1]
        self.assertEqual(command["startTrimTicks"], cut.start_trim_ticks)
        self.assertEqual(command["endTrimTicks"], cut.end_trim_ticks)
        self.transport.report("paused", position=100)
        self.assertEqual(self.player.position, 100)
        self.assertEqual(self.player.duration, 10000)
        self.transport.report("ended")
        command = self.transport.commands[-1]
        self.assertEqual((command["startTrimTicks"], command["endTrimTicks"]), (0, 0))

    def test_tree_cut_uses_the_saved_base_in_the_queue_and_transport(self):
        details = MediaDetails().cut(2_500_000, 22_500_123, 40_000_123)
        node = Node(
            "cut", "media", "Clip", path="clip.wav", media_type="audio", duration=4500, details=details
        )
        self.player.request(tree_tracks((node,), frozenset(), "playlist", {}), node.id)
        wait_for_signal(self.player.trackChanged)
        self.assertEqual(self.player.property("current")["duration"], 1500)
        self.assertEqual(self.transport.commands[-1]["baseDurationTicks"], details.base_duration_ticks)

    def test_still_holds_a_mixed_queue_until_manual_navigation(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "still.png"
        image = QImage(320, 192, QImage.Format.Format_RGB32)
        image.fill(0xFF334455)
        self.assertTrue(image.save(str(path)))
        video, still, audio, duplicate = tracks(4)
        still = replace(still, path=str(path), media_type="image", duration=0)
        queue = (replace(video, media_type="video"), still, audio, replace(still, key=duplicate.key))
        frames = QSignalSpy(self.transport.frameSubmitted)
        self.player.request(queue, video.key, order=Order.NEXT)
        wait_for_signal(self.player.trackChanged)
        self.transport.report("ended")
        self.assertEqual(self.player.index, 1)
        self.assertEqual(self.transport.commands[-1]["action"], "open_content")
        wait_for_signal(self.transport.frameSubmitted)
        self.assertEqual(frames.at(0)[1].size(), image.size())
        self.transport.report("playing", video=True)
        self.assertTrue(self.player.isImage)
        self.assertFalse(self.player.timed)
        self.assertEqual(self.player.duration, 0)
        before = len(self.transport.commands)
        self.player.toggle(1)
        self.player.seek(100)
        self.transport.report("ended")
        self.assertEqual(len(self.transport.commands), before)
        self.assertEqual(self.player.index, 1)
        self.player.skip(1)
        self.assertTrue(self.player.timed)
        self.assertEqual(self.transport.commands[-1]["path"], audio.path)
        self.player.toggle(3)
        self.assertEqual(self.player.index, 3)
        self.player.present("Slide", image, source="slides")
        self.assertEqual(self.player.property("current")["mediaType"], "slides")
        self.assertEqual(self.player.count, 0)
        self.assertFalse(self.player.isImage)
        self.assertFalse(self.player.timed)

    def test_only_a_changed_frame_on_the_same_active_occurrence_reuses_the_image(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        path = root / "slide.png"
        image = QImage(320, 180, QImage.Format.Format_RGB32)
        image.fill(0xFF334455)
        self.assertTrue(image.save(str(path)))
        first, other = tracks(2)
        slide = replace(
            first, path=str(path), media_type="image", context="a", framing=ImageTransform(2, 0.25)
        )
        frames = QSignalSpy(self.transport.frameSubmitted)

        def play(track):
            self.player.request((other, track), track.key)
            wait_for_signal(self.player.trackChanged)

        def opened(track):
            play(track)
            wait_for_signal(self.transport.frameSubmitted)
            self.transport.report("playing", video=True)
            self.assertEqual(self.transport.commands[-1]["action"], "open_content")
            self.assertEqual(self.transport.commands[-1]["framing"], track.framing)
            self.assertEqual(self.player.editor.zoom, track.framing.zoom)

        opened(slide)
        epoch = self.player.epoch
        self.player.editor.pan(0.1, 0.0)
        play(replace(slide, framing=ImageTransform(3, -0.2), title="Detail"))
        self.assertEqual(self.player.property("current")["title"], "Detail")
        self.assertFalse(self.player.editor.dirty)
        self.assertEqual(self.player.editor.zoom, 3)
        self.assertEqual(self.transport.commands[-1]["action"], "framing")
        self.assertEqual(self.transport.commands[-1]["x"], -0.2)
        play(replace(slide, framing=ImageTransform()))
        self.assertEqual(self.transport.commands[-1]["zoom"], 1)
        self.assertEqual(frames.count(), 1)
        self.assertEqual(self.player.epoch, epoch)
        opened(replace(slide, framing=ImageTransform()))
        opened(replace(slide, context="b"))
        opened(replace(slide, key="duplicate", context="b", framing=ImageTransform(3)))
        image.fill(0xFF112233)
        self.assertTrue(image.save(str(path)))
        opened(replace(slide, key="duplicate", context="b"))
        self.assertEqual(frames.count(), 5)

    def test_unreadable_still_can_be_skipped_and_does_not_accept_late_events(self):
        first, second = tracks(2)
        self.player.request((replace(first, media_type="image", path=""), second), first.key)
        wait_for_signal(self.player.trackChanged)
        while not self.player.failed:
            wait_for_signal(self.player.stateChanged)
        self.transport.report("playing", video=True)
        self.assertTrue(self.player.failed)
        self.player.skip(1)
        self.assertFalse(self.player.failed)
        self.assertEqual(self.transport.commands[-1]["path"], second.path)

    def test_worker_coalesces_overlapping_requests_and_only_opens_the_latest(self):
        started, release = Event(), Event()
        self.addCleanup(release.set)
        threads = []

        def blocked():
            threads.append(get_ident())
            started.set()
            release.wait(5)
            yield from tracks(1)

        self.player.request(blocked(), "0", order=Order.RANDOM)
        self.assertTrue(started.wait(5))
        self.assertNotIn(get_ident(), threads)
        self.player.request(tracks(2), "1", order=Order.NEXT)
        self.player.request(tracks(3), "2")
        release.set()
        wait_for_signal(self.player.trackChanged)
        self.assertEqual([item["path"] for item in self.transport.commands], ["2.wav"])
        self.assertEqual(self.player.index, 2)
        self.assertEqual(self.player.order, Order.OFF)

    def test_random_start_preserves_display_order_and_plays_each_occurrence_once(self):
        with patch("solin.features.playback.preparation.randrange", return_value=2):
            self.player.request(tracks(4), "", order=Order.RANDOM)
            wait_for_signal(self.player.trackChanged)
        self.assertEqual(self.player.index, 2)
        self.assertEqual(self.player.order, Order.RANDOM)
        self.assertFalse(self.settings.pending)
        rows = self.player.property("rows")
        self.assertEqual([rows.data(rows.index(i)) for i in range(4)], [t.title for t in tracks(4)])
        played = [self.player.index]
        for _ in range(3):
            self.transport.report("ended")
            played.append(self.player.index)
        self.assertCountEqual(played, range(4))
        self.transport.report("ended")
        self.assertFalse(self.player.hasSession)
        self.assertEqual(self.player.order, Order.OFF)

    def test_override_survives_stop_but_direct_play_uses_the_saved_order(self):
        self.player.request(tracks(3), "1", order=Order.NEXT)
        wait_for_signal(self.player.trackChanged)
        self.player.stop()
        self.player.toggle(1)
        self.transport.report("ended")
        self.assertEqual(self.player.index, 2)
        start_playback(self.player, 3)
        self.assertEqual(self.player.order, Order.OFF)
        self.transport.report("ended")
        self.assertFalse(self.player.hasSession)

    def test_manual_choice_supersedes_pending_override_even_when_already_saved(self):
        self.player.request(tracks(2), "0", order=Order.NEXT)
        wait_for_signal(self.player.trackChanged)
        self.player.request(tracks(3), "1", order=Order.RANDOM)
        self.assertEqual(self.player.order, Order.NEXT)
        self.player.setOrder(Order.OFF.value)
        self.assertEqual(self.player.order, Order.OFF)
        wait_for_signal(self.player.trackChanged)
        self.assertEqual(self.player.index, 1)
        self.assertEqual(self.player.order, Order.OFF)
        self.assertFalse(self.settings.pending)
        self.transport.report("ended")
        self.assertFalse(self.player.hasSession)

    def test_order_observer_can_close_the_new_session(self):
        self.player.orderChanged.connect(self.player.closeSession)
        self.player.request(tracks(2), "0", order=Order.NEXT)
        wait_for_signal(self.player.trackChanged)
        self.assertFalse(self.player.hasSession)
        self.assertFalse(self.player.playing)
        self.assertEqual(self.player.order, Order.OFF)

    def test_invalid_selections_leave_the_active_order_untouched(self):
        self.player.request(tracks(2), "1", order=Order.NEXT)
        wait_for_signal(self.player.trackChanged)
        epoch = self.player.epoch
        for items, key in (((), ""), (tracks(2), "absent")):
            self.player.request(items, key, order=Order.RANDOM)
            wait_for_signal(self.player.selectionChanged)
            self.assertEqual(self.player.epoch, epoch)
            self.assertEqual(self.player.order, Order.NEXT)

    def test_close_cancels_unpublished_selection_and_its_successor(self):
        self.player.request(tracks(1), "0")
        self.player.request(tracks(2), "1")
        self.player.closeSession()
        while self.player.running:
            wait_for_signal(self.player.activityChanged)
        self.assertFalse(self.transport.commands)
        self.assertFalse(self.player.hasSession)

    def test_automatic_order_and_manual_skips_use_occurrence_indexes(self):
        self.settings.setOrder(Order.NEXT.value)
        start_playback(self.player, 3, 1)
        self.player.skip(-1)
        self.assertEqual(self.player.index, 0)
        self.player.skip(-1)
        self.assertEqual(self.player.index, 2)
        self.settings.setLoop(True)
        self.transport.report("ended")
        self.assertEqual(self.player.index, 0)
        self.settings.setOrder(Order.RANDOM.value)
        self.player.skip(1)
        self.transport.report("ended")
        self.assertEqual(self.player.index, 2)
        self.settings.setLoop(False)
        self.transport.report("ended")
        self.assertFalse(self.player.hasSession)

    def test_stop_and_retry_ignore_late_results_and_reapply_settings(self):
        start_playback(self.player, 2, 0)
        self.transport.report("playing")
        self.player.stop()
        self.transport.report("ended")
        self.assertEqual(self.player.index, 0)
        self.assertFalse(self.player.playing)
        self.settings.setVolume(0.2)
        self.settings.setRate(1.5)
        previous = self.transport.epoch
        self.player.toggle(0)
        self.assertGreater(self.transport.epoch, previous)
        self.assertEqual(self.transport.commands[-1]["volume"], 0.2)
        self.assertEqual(self.transport.commands[-1]["rate"], 1.5)
        self.transport.report("error")
        self.assertTrue(self.player.failed)
        self.player.toggle(0)
        self.transport.report("playing")
        self.transport.report("ended", epoch=previous)
        self.assertTrue(self.player.playing)
        self.assertEqual(self.player.index, 0)
        self.player.closeSession()
        self.transport.report("playing")
        self.assertFalse(self.player.hasSession)
        self.assertFalse(self.player.playing)

    def test_audio_is_ignored_and_video_preview_is_not_an_audience_output(self):
        automation = AutomationEvents(self.owner, player=self.player.service, zoom=None)
        self.addCleanup(automation.shutdown)
        events = QSignalSpy(automation.event)
        active = QSignalSpy(automation.obsActiveChanged)
        automation.start()
        start_playback(self.player)
        for state in ("playing", "buffering", "playing", "paused", "paused", "playing", "ended"):
            self.transport.report(state)
        self.assertEqual(events.count(), 0)
        video = replace(tracks(1)[0], media_type="video", path="recording.mp4")
        self.player.request((video,), video.key)
        wait_for_signal(self.player.trackChanged)
        self.transport.report("playing", video=True)
        self.player.preview("operator", 160, 90)
        self.assertEqual(events.count(), 2)
        self.assertEqual(active.count(), 0)

    def test_outputs_remain_attached_across_tracks_and_stops(self):
        player, engine = self.player, self.transport
        failures = QSignalSpy(player.outputFailed)
        start_playback(player, 2)
        epoch = engine.epoch
        player.output("display1", "early", 320, 240)
        self.assertEqual(engine.commands[-1]["endpoint"], "early")
        engine.report("paused", video=True)
        player.preview("operator", 160, 90)
        player.output("display1", "first", 320, 240)
        player.output("windowed", "second", 640, 360)
        player.detachPreview()
        self.assertEqual(
            [cmd["endpoint"] for cmd in engine.commands[-4:]], ["operator", "first", "second", ""]
        )
        engine.outputFailed.emit(epoch, "display1", "lost")
        self.assertEqual(failures.at(0), ["display1", "lost"])
        self.assertFalse(player.previewFailed)
        player.output("display1", "retry", 320, 240)
        player.output("windowed", "", 0, 0)
        engine.outputFailed.emit(epoch, "windowed", "late")
        player.skip(1)
        engine.report("playing", video=True)
        player.output("display1", "next", 320, 240)
        engine.outputFailed.emit(epoch, "display1", "old")
        player.stop()
        self.assertEqual(failures.count(), 1)
        player.detachOutput("display1")
        self.assertEqual(engine.commands[-1]["endpoint"], "")

    def test_output_limit_reserves_preview_and_allows_replacement(self):
        start_playback(self.player)
        self.transport.report("playing", video=True)
        failures = QSignalSpy(self.player.outputFailed)
        for index in range(MAX_OUTPUTS):
            self.player.output(str(index), f"surface-{index}", 320, 240)
        self.player.output("overflow", "excess", 320, 240)
        self.player.output("0", "replacement", 320, 240)
        self.player.preview("operator", 320, 240)
        self.assertEqual(failures.count(), 1)
        self.assertEqual(failures.at(0)[0], "overflow")
        self.assertEqual(
            [cmd["endpoint"] for cmd in self.transport.commands[-2:]], ["replacement", "operator"]
        )

    def test_preview_failure_is_scoped_to_the_attached_epoch(self):
        self.settings.setPlaybackProtection(False)
        start_playback(self.player, 2, 0)
        self.transport.report("playing", video=True)
        self.player.preview("video", 800, 450)
        epoch = self.transport.epoch
        self.transport.previewFailed.emit(epoch, "stale")
        self.assertTrue(self.player.previewFailed)
        self.assertTrue(self.player.playing)
        self.player.detachPreview()
        self.assertEqual(self.transport.commands[-1]["endpoint"], "")
        self.transport.previewFailed.emit(epoch, "late")
        self.assertFalse(self.player.previewFailed)
        self.player.skip(1)
        self.transport.report("playing", video=True)
        self.player.preview("next", 800, 450)
        self.transport.previewFailed.emit(epoch, "late")
        self.assertFalse(self.player.previewFailed)
        self.player.seek(12000)
        self.assertEqual(self.transport.commands[-1]["position"], 10000)

    def test_remote_queue_resolves_only_requested_rows_and_repeats_with_signed_urls(self):
        items = tuple(
            replace(
                track,
                path=f"https://example.invalid/{track.key}.mp3?token=private.value",
                artwork=f"https://example.invalid/{track.key}.jpg",
            )
            for track in tracks(164)
        )
        first, last = items[0], items[-1]
        self.settings.setLoop(True)
        with patch.object(self.assets, "url", wraps=self.assets.url) as urls:
            self.player.request(items, last.key, order=Order.NEXT)
            wait_for_signal(self.player.trackChanged)
            rows = self.player.property("rows")
            self.assertEqual(rows.rowCount(), len(items))
            urls.assert_not_called()
            role = next(role for role, name in rows.roleNames().items() if name == b"track")
            row = rows.data(rows.index(0), role)
            self.assertEqual(urls.call_count, 1)
        self.assertEqual(row["title"], first.title)
        self.assertEqual(row["duration"], first.duration)
        self.assertEqual(row["format"], "MP3")
        self.assertEqual(row["thumbnail"], self.assets.url(first.artwork, "image"))
        self.transport.report("ended")
        self.assertEqual([cmd["path"] for cmd in self.transport.commands], [last.path, first.path])
        current = self.player.property("current")
        self.assertEqual(current["key"], first.key)
        self.assertEqual(current["thumbnail"], self.assets.url(first.artwork, "image", current=True))

    def test_rapid_skips_select_the_current_thumbnail_without_probing_for_artwork(self):
        start_playback(self.player, 3, 0)
        first = self.player.property("current")["thumbnail"]
        self.player.skip(1)
        self.player.skip(1)
        self.assertNotEqual(self.player.property("current")["thumbnail"], first)
        self.assertEqual(
            self.player.property("current")["thumbnail"], self.assets.url("2.wav", "audio", current=True)
        )
        self.player.closeSession()
        self.assertTrue(self.player.property("current")["thumbnail"].isEmpty())
