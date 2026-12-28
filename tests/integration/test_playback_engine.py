"""Exercise the real process boundary independently of OBS and graphics hardware."""

import sys
import tempfile
import unittest
from hashlib import md5
from io import BytesIO
from pathlib import Path

from PySide6.QtGui import QGuiApplication

from solin.core.media import protocol
from solin.core.media.cache import delete_cached_media, list_cached_media
from solin.core.media.catalog import MediaCatalog
from solin.core.media.downloads import DownloadService
from solin.core.media.engine import PlaybackEngine
from solin.diagnostics import desktop_log
from tests.support.media_http import Resource, origin
from tests.support.qt import owned
from tests.support.signals import wait_for_signal, wait_until
from tests.support.storage import create_database

_SIDECAR = """
import sys
from solin.core.media.protocol import VERSION, read_message, write_message
def send(**payload):
    write_message(sys.stdout.buffer, payload)
send(type="hello", version=VERSION, available=True)
lease = None
background = None
while message := read_message(sys.stdin.buffer):
    if message["type"] == "shutdown":
        break
    if message["type"] == "ping":
        send(type="pong")
        continue
    epoch = message["epoch"]
    if "private-media" in message.get("path", ""):
        print(message["path"], file=sys.stderr, flush=True)
        for generation in (epoch - 1, epoch):
            if message["type"] == "background_open":
                send(type="background_state", serial=message["serial"], state="error")
                break
            send(type="trim_state" if message["type"] == "trim" else "state",
                 state="error", epoch=generation, error=message["path"], audioSilent=False,
                 videoWidth=0, videoHeight=0, duration=0, position=0)
        continue
    if message["type"] == "trim":
        if message.get("path") == "crash":
            sys.exit(7)
        if message["operation"] == "seek":
            send(type="trim_state", state="paused", epoch=epoch, videoWidth=0, videoHeight=0,
                 position=message["position"], duration=5000, error="", audioSilent=False)
        elif message["operation"] == "preview":
            for token in (message["binding"]-1, message["binding"]):
                send(type="trim_surface_error", epoch=epoch, binding=token, error="surface")
        continue
    if message["type"] == "background_open":
        if background:
            send(type="background_state", serial=background, state="stopped")
        if message["path"] == "crash":
            sys.exit(7)
        background = message["serial"]
        if message["path"] == "check" and (message["volume"] != 0.5 or not message["muted"]):
            send(type="background_state", serial=background, state="error")
        else:
            send(type="background_state", serial=background, state="playing")
        continue
    if message["type"] == "background_update":
        if message.get("fadeMs") == 0 and background == message["serial"]:
            send(type="background_state", serial=background, state="stopped")
            background = None
        continue
    if message["type"] == "open":
        if message["path"] == "diagnostics":
            for errors in ({"a": "camera_no_frames", "b": "rtsp://private-url"},) * 2 + ({},):
                send(type="scene_status", errors=errors)
        if lease is not None:
            send(type="released", epoch=lease)
        lease = epoch if message.get("leased") else None
        if message["path"] == "crash":
            sys.exit(7)
        if message["path"] == "bad":
            send(type="state", epoch=epoch, position=-1)
            continue
        if message["path"] == "trim":
            assert (message["startTrimTicks"], message["endTrimTicks"]) == (3_000_000_001, 1_234_567)
        for generation in (epoch - 1, epoch):
            send(type="state", state="paused" if message["startPaused"] else "playing", epoch=generation,
                 videoWidth=320, videoHeight=240, position=0, duration=5000, error="",
                 audioSilent=1 if message["path"] == "invalid_audio" else message["monitorAudio"])
    elif message["type"] == "monitor_audio":
        send(type="state", state="playing", epoch=epoch, videoWidth=320, videoHeight=240,
             position=100, duration=5000, error="", audioSilent=message["enabled"])
    elif message["type"] == "output":
        send(type="surface_error", epoch=epoch, target=message["target"],
             binding=message["binding"], error=message["endpoint"])
    elif message["type"] == "preview":
        token = message.get("binding", 0)
        send(type="surface_error", target="", epoch=epoch, binding=token - 1, error="retired")
        send(type="surface_error", target="", epoch=epoch, binding=token, error="surface")
"""


class SupervisorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        self.engine = owned(self, PlaybackEngine(launch=(sys.executable, "-c", _SIDECAR)))
        self.addCleanup(self.engine.wait_for_shutdown)
        self.events = []
        self.engine.stateChanged.connect(self.events.append)

    def test_diagnostics_follow_runtime_and_capture_changes_without_logging_source_data(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with desktop_log(folder):
            self.engine.open(1, "diagnostics", 0, 1)
            wait_for_signal(self.engine.stateChanged)
            self.engine.open(2, "crash", 0, 1)
            wait_for_signal(self.engine.stateChanged)
            self.engine.open(3, "retry", 0, 1)
            wait_for_signal(self.engine.stateChanged)
            self.engine.wait_for_shutdown()
        text = (folder / "logs/solin.log").read_text(encoding="utf-8")
        self.assertEqual(text.count("libobs.ready"), 2)
        self.assertEqual(text.count("camera_no_frames"), 1)
        self.assertIn("camera_unavailable", text)
        self.assertNotIn("private-url", text)
        self.assertIn("camera.issues_cleared", text)
        self.assertIn("exit_code=7", text)
        self.assertIn("libobs.stopped", text)

    def test_failed_media_is_reported_without_the_source_or_native_message(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with desktop_log(folder):
            for epoch, path in enumerate(
                (
                    "C:/Users/private-person/Desktop/private-media.MP4",
                    "https://private-host/private-media%2Emp3?auth=private-token.mp4",
                    "/home/private-person/private-media.private-suffix",
                ),
                start=1,
            ):
                self.engine.open(epoch, path, 0, 1)
                wait_for_signal(self.engine.stateChanged)
            self.engine.wait_for_shutdown()
        self.assertEqual(self.events[-1]["state"], "error")
        text = (folder / "logs/solin.log").read_text(encoding="utf-8")
        failures = [line for line in text.splitlines() if "playback.failed" in line]
        self.assertEqual(len(failures), 3)
        for line, source, kind, ext in zip(
            failures,
            ("local", "remote", "local"),
            ("video", "audio", "unknown"),
            ("mp4", "mp3", "unknown"),
            strict=True,
        ):
            self.assertIn(f"source={source}", line)
            self.assertIn(f"kind={kind}", line)
            self.assertIn(f"extension={ext}", line)
        self.assertNotIn("private-", text)
        self.assertNotIn("Users", text)

    def test_failure_uses_resolved_input_and_keeps_channels_independent(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="private-media-")))
        database = create_database(folder)
        host = self.enterContext(origin({"/video.mp4": Resource(b"video")}))
        url = host + "/video.mp4"
        catalog = MediaCatalog(database)
        engine = owned(self, PlaybackEngine(launch=(sys.executable, "-c", _SIDECAR), downloads=catalog))
        self.addCleanup(engine.wait_for_shutdown)
        downloads = DownloadService(database, engine)
        self.addCleanup(downloads.shutdown)
        downloads.request(url)
        wait_for_signal(downloads.idle)
        self.assertTrue(catalog.cached_path(url))
        with desktop_log(folder):
            engine.open(1, url, 0, 1)
            wait_for_signal(engine.stateChanged)
            engine.trim.open(1, "private-media.3gp", start_trim_ticks=0, end_trim_ticks=0)
            wait_for_signal(engine.trim.stateChanged)
            engine.background_open(1, "https://private-host/private-media.flac", 0, True)
            wait_for_signal(engine.backgroundChanged)
            engine.wait_for_shutdown()
        text = (folder / "logs/solin.log").read_text(encoding="utf-8")
        for event, source, ext in (
            ("playback.failed", "cache", "mp4"),
            ("trim.failed", "local", "3gp"),
            ("background.failed", "remote", "flac"),
        ):
            (entry,) = [line for line in text.splitlines() if event in line]
            self.assertIn(f"source={source}", entry)
            self.assertIn(f"extension={ext}", entry)
        self.assertNotIn("private-", text)
        self.assertNotIn(host, text)

    def test_runtime_failure_does_not_persist_native_error_text(self):
        script = """
import sys
from solin.core.media.protocol import VERSION, write_message
write_message(sys.stdout.buffer, dict(type="hello", version=VERSION, available=False, error="private-path"))
"""
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with desktop_log(folder):
            engine = owned(self, PlaybackEngine(launch=(sys.executable, "-c", script)))
            states = []
            engine.surfaces.stateChanged.connect(lambda: states.append(engine.surfaces.state))
            try:
                for epoch in (1, 2):
                    engine.open(epoch, "file", 0, 1)
                    wait_for_signal(engine.stateChanged)
                self.assertEqual(states, ["starting", "failed"] * 2)
            finally:
                engine.wait_for_shutdown()
        text = (folder / "logs/solin.log").read_text(encoding="utf-8")
        self.assertIn("libobs.failed.runtime", text)
        self.assertNotIn("libobs.ready", text)
        self.assertNotIn("private-path", text)

    def test_crash_requires_explicit_retry_and_ignores_previous_epochs(self):
        changes = []
        self.engine.surfaces.stateChanged.connect(lambda: changes.append(self.engine.surfaces.state))
        self.engine.open(1, "crash", 0, 1)
        wait_for_signal(self.engine.stateChanged)
        self.assertEqual(self.events[-1]["state"], "error")
        self.assertEqual(changes, ["starting", "ready", "failed"])
        self.engine.open(2, "retry", 0, 1)
        wait_for_signal(self.engine.stateChanged)
        self.assertEqual([(e["epoch"], e["state"]) for e in self.events], [(1, "error"), (2, "playing")])
        self.assertEqual(changes[-2:], ["starting", "ready"])
        failures = []
        self.engine.previewFailed.connect(lambda _, error: failures.append(error))
        self.engine.command(2, "preview", endpoint="test", width=100, height=100)
        wait_for_signal(self.engine.previewFailed)
        self.assertEqual(failures, ["surface"])
        self.assertEqual(self.events[-1]["state"], "playing")
        self.engine.shutdown()
        wait_for_signal(self.engine.finished)
        self.assertFalse(self.engine.running)

    def test_each_open_resolves_the_current_download_without_replacing_live_playback(self):
        database = create_database(Path(self.enterContext(tempfile.TemporaryDirectory())))
        catalog = MediaCatalog(database)
        host = self.enterContext(origin({"/video.mp4": Resource(b"video")}))
        url = host + "/video.mp4"
        echo = _SIDECAR.replace('error=""', 'error="", path=message["path"]')
        engine = owned(self, PlaybackEngine(launch=(sys.executable, "-c", echo), downloads=catalog))
        self.addCleanup(engine.wait_for_shutdown)
        events = []
        engine.stateChanged.connect(events.append)
        engine.open(1, url, 0, 1)
        wait_for_signal(engine.stateChanged)
        self.assertEqual(events[-1]["path"], url)

        downloads = DownloadService(database, engine)
        self.addCleanup(downloads.shutdown)
        downloads.request(url)
        wait_for_signal(downloads.idle)
        self.assertEqual(len(events), 1)
        local = catalog.cached_path(url)
        self.assertTrue(local)
        engine.open(2, url, 0, 1)
        wait_for_signal(engine.stateChanged)
        self.assertEqual(events[-1]["path"], local)
        (item,) = list_cached_media(database, lambda: False)
        self.assertFalse(delete_cached_media(database, item))
        alias = url + "?rotated"
        downloads.request(alias, checksum=md5(b"video", usedforsecurity=False).hexdigest())
        wait_for_signal(downloads.idle)
        engine.open(3, alias, 0, 1)
        wait_for_signal(engine.stateChanged)
        self.assertEqual(events[-1]["path"], local)
        self.assertFalse(delete_cached_media(database, item))
        engine.open(4, url + "?other", 0, 1)
        wait_for_signal(engine.stateChanged)
        self.assertTrue(delete_cached_media(database, item))
        engine.open(5, alias, 0, 1)
        wait_for_signal(engine.stateChanged)
        self.assertEqual(events[-1]["path"], alias)

    def test_pending_outputs_coalesce_per_window_and_ignore_retired_bindings(self):
        errors = []
        self.engine.outputFailed.connect(lambda _, target, error: errors.append((target, error)))
        self.engine.open(1, "video", 0, 1)
        for target, endpoint in (
            ("display1", "old"),
            ("windowed", "float"),
            ("display1", "new"),
            ("display2", "other"),
            ("display2", ""),
        ):
            self.engine.command(1, "output", target=target, endpoint=endpoint, width=100, height=100)
        self.engine.command(1, "preview", endpoint="operator", width=100, height=100)
        wait_for_signal(self.engine.previewFailed)
        self.assertEqual(errors, [("windowed", "float"), ("display1", "new")])
        self.assertEqual(self.events[-1]["state"], "playing")

    def test_pending_trim_does_not_steal_foreground_or_replay_cancelled_opens(self):
        trim = self.engine.trim
        states, errors = [], []
        trim.stateChanged.connect(states.append)
        trim.previewFailed.connect(lambda *error: errors.append(error))
        trim.open(1, "crash", start_trim_ticks=0, end_trim_ticks=0)
        trim.command(1, "stop")
        trim.open(2, "edit", start_trim_ticks=0, end_trim_ticks=0)
        for i in range(200):
            trim.command(2, "seek", position=i)
        self.engine.open(2, "live", 0, 1)
        trim.command(2, "preview", endpoint="test", width=100, height=100)
        wait_for_signal(trim.previewFailed)
        self.assertEqual(errors, [(2, "surface")])
        self.assertEqual(states[-1]["position"], 199)
        self.assertEqual([s["state"] for s in self.events], ["playing"])

    def test_process_loss_retires_both_channels_and_allows_explicit_trim_retry(self):
        trim = self.engine.trim
        states = []
        trim.stateChanged.connect(states.append)
        self.engine.open(1, "live", 0, 1)
        wait_for_signal(self.engine.stateChanged)
        trim.open(1, "crash", start_trim_ticks=0, end_trim_ticks=0)
        self.assertTrue(wait_until(self.engine.stateChanged, lambda: self.events[-1]["state"] == "error"))
        self.assertEqual(states[-1]["state"], "error")
        trim.open(2, "new", start_trim_ticks=0, end_trim_ticks=0)
        trim.command(2, "seek", position=150)
        wait_for_signal(trim.stateChanged)
        self.assertEqual(states[-1]["position"], 150)
        self.assertEqual([s["state"] for s in self.events], ["playing", "error"])

    def test_boot_coalesces_music_independently_of_foreground_stops(self):
        events = []
        self.engine.backgroundChanged.connect(lambda *event: events.append(event))
        self.engine.background_open(1, "obsolete", 0, False)
        self.engine.background_open(2, "check", 0, False)
        self.engine.open(2, "video", 0, 1)
        self.engine.command(2, "stop")
        for value in range(201):
            self.engine.background_volume(2, value / 400)
        self.engine.background_mute(2, True)
        self.engine.background_stop(1, 0)
        self.engine.background_open(1, "crash", 0, False)
        wait_for_signal(self.engine.backgroundChanged)
        self.assertEqual(events, [(2, "playing")])
        self.engine.background_stop(2, 0)
        wait_for_signal(self.engine.backgroundChanged)
        self.assertEqual(events[-1], (2, "stopped"))
        self.assertEqual(self.events, [])

    def test_cancelling_music_during_startup_does_not_open_the_input(self):
        events = []
        self.engine.backgroundChanged.connect(lambda *event: events.append(event))
        self.engine.background_open(1, "crash", 0, False)
        self.engine.background_stop(1, 0)
        self.engine.open(1, "track", 0, 1)
        wait_for_signal(self.engine.stateChanged)
        self.assertEqual(self.events[-1]["state"], "playing")
        self.assertEqual(events, [(1, "stopped")])

    def test_background_failure_needs_a_new_request_after_supervisor_restart(self):
        events = []
        self.engine.backgroundChanged.connect(lambda *event: events.append(event))
        self.engine.background_open(1, "crash", 0, True)
        wait_for_signal(self.engine.backgroundChanged)
        self.engine.background_mute(1, False)
        self.engine.open(1, "track", 0, 1)
        wait_for_signal(self.engine.stateChanged)
        self.assertEqual(events, [(1, "offline")])
        self.assertEqual(self.events[-1]["state"], "playing")
        self.engine.background_open(2, "music", 0, True)
        wait_for_signal(self.engine.backgroundChanged)
        self.assertEqual(events[-1], (2, "playing"))

    def test_shared_file_is_pinned_until_both_channels_release_it(self):
        database = create_database(Path(self.enterContext(tempfile.TemporaryDirectory())))
        host = self.enterContext(origin({"/song.mp3": Resource(b"song")}))
        url = host + "/song.mp3"
        engine = owned(
            self, PlaybackEngine(launch=(sys.executable, "-c", _SIDECAR), downloads=MediaCatalog(database))
        )
        self.addCleanup(engine.wait_for_shutdown)
        downloads = DownloadService(database, engine)
        self.addCleanup(downloads.shutdown)
        downloads.request(url)
        wait_for_signal(downloads.idle)
        (item,) = list_cached_media(database, lambda: False)
        events = []
        engine.backgroundChanged.connect(lambda *event: events.append(event))
        engine.open(1, url, 0, 1)
        engine.background_open(1, url, 0, True)
        wait_for_signal(engine.backgroundChanged)
        engine.open(2, "video", 0, 1)
        wait_for_signal(engine.stateChanged)
        self.assertFalse(delete_cached_media(database, item))
        engine.background_open(2, url, 0, True)
        self.assertTrue(wait_until(engine.backgroundChanged, lambda: (2, "playing") in events))
        self.assertFalse(delete_cached_media(database, item))
        engine.background_stop(2, 0)
        wait_for_signal(engine.backgroundChanged)
        self.assertEqual(events, [(1, "playing"), (2, "playing"), (2, "stopped")])
        self.assertTrue(delete_cached_media(database, item))

    def test_start_paused_is_part_of_open_and_scoped_to_one_epoch(self):
        self.engine.open(1, "track", 0.75, 1, start_paused=True)
        wait_for_signal(self.engine.stateChanged)
        self.assertEqual(self.events[-1]["state"], "paused")
        self.engine.open(2, "other", 0.75, 1)
        wait_for_signal(self.engine.stateChanged)
        self.assertEqual(self.events[-1]["state"], "playing")

    def test_trim_offsets_cross_the_process_boundary_without_losing_ticks(self):
        self.engine.open(1, "trim", 0, 1, start_trim_ticks=3_000_000_001, end_trim_ticks=1_234_567)
        wait_for_signal(self.engine.stateChanged)
        self.assertEqual(self.events[-1]["state"], "playing")

    def test_monitoring_is_opt_in_and_scoped_to_the_current_epoch(self):
        self.engine.open(1, "track", 0, 1, monitor_audio=True)
        wait_for_signal(self.engine.stateChanged)
        self.assertIs(self.events[-1]["audioSilent"], True)
        self.engine.command(1, "monitor_audio", enabled=False)
        wait_for_signal(self.engine.stateChanged)
        self.assertIs(self.events[-1]["audioSilent"], False)
        self.engine.open(2, "other", 0, 1)
        self.engine.command(1, "monitor_audio", enabled=True)
        wait_for_signal(self.engine.stateChanged)
        self.assertIs(self.events[-1]["audioSilent"], False)

    def test_invalid_audio_flag_fails_closed_without_claiming_silence(self):
        self.engine.open(1, "invalid_audio", 0, 1)
        wait_for_signal(self.engine.stateChanged)
        self.assertEqual(self.events[-1]["error"], "protocol")
        self.assertIs(self.events[-1]["audioSilent"], False)

    def test_invalid_state_fails_closed(self):
        self.engine.open(1, "bad", 0, 1)
        wait_for_signal(self.engine.stateChanged)
        self.assertEqual(self.events[-1]["error"], "protocol")

    def test_length_limit_and_partial_frames(self):
        self.assertIsNone(protocol.read_message(BytesIO()))
        for packet in (b"\xff" * 4, b"\0", protocol.encode({"type": "ping"})[:-1]):
            with self.assertRaises((EOFError, ValueError)):
                protocol.read_message(BytesIO(packet))
