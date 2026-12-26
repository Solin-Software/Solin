"""Incoming actions use the real feature admission paths with isolated transports."""

import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast
from unittest.mock import patch

from PySide6.QtCore import QObject
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QSignalSpy

from solin.core.media.assets.service import MediaAssetService
from solin.features.automations.actions import (
    PROJECTION_SCREENS_TOGGLE,
    SCENE_NEXT,
    SCENE_PREVIOUS,
    TIMER_START_NEXT,
    TIMER_STOP,
    scene_step_action,
    scene_take_action,
)
from solin.features.automations.commands import MediaCommands
from solin.features.automations.targets import ControlTargets
from solin.features.meetings.weeks import MeetingWeeks
from solin.features.monitors.displays import Display, DisplayTopology
from solin.features.monitors.presenter import Monitors
from solin.features.playback.presenter import Playback
from solin.features.profiles.model import ProfileData
from solin.features.profiles.preferences import Preferences
from solin.features.profiles.repository import ProfileRepository
from solin.features.profiles.worker import StorageWorker
from solin.features.scenes.presenter import Scenes
from solin.features.timer.commands import Run
from solin.features.timer.models import PartState
from solin.features.timer.service import Timers
from tests.support.playback import Transport, simulate_playback, start_playback
from tests.support.qt import owned
from tests.support.signals import wait_until


class Displays(DisplayTopology):
    def __init__(self, parent: QObject):
        QObject.__init__(self, parent)

    def secondary(self) -> tuple[Display, ...]:
        return (Display("projector", "A", "Projector", 1920, 1200), Display("clock", "B", "Clock", 1024, 768))


class ControlTargetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        simulate_playback(self)
        root = owned(self, QObject())
        database = Path(self.enterContext(TemporaryDirectory())) / "profiles.sqlite"
        with closing(ProfileRepository(database)) as profiles:
            profile = profiles.create("Test")
        worker = StorageWorker(database, root)
        worker.start()
        self.addCleanup(worker.finish)
        self.settings = Preferences(ProfileData(monitor_allocations=(("B", "timer"),)), root)
        self.player = Playback(self.settings, root, MediaAssetService(None))
        self.addCleanup(self.player.wait_for_shutdown)
        self.addCleanup(self.player.shutdown)
        self.media = MediaCommands(self.player, root)
        self.timer = Timers(profile, self.settings, MeetingWeeks(root), worker.submit_timer, root)
        self.addCleanup(self.timer.shutdown)
        worker.timerCompleted.connect(self.timer.completed)
        self.scenes = Scenes(database, profile, self.player, root)
        self.addCleanup(self.scenes.shutdown)
        self.monitors = Monitors(self.settings, root, Displays(root))
        self.controls = ControlTargets(
            root,
            media=self.media,
            timer=self.timer,
            scenes=self.scenes,
            monitors=self.monitors,
        )

    def test_media_reuses_transport_protection_and_audio_commands(self):
        self.assertTrue(self.controls.available("media.next"))
        self.assertFalse(self.controls.execute("media.next"))
        start_playback(self.player, 2)
        transport = cast(Transport, self.player.engine)
        transport.report("playing")
        self.assertFalse(self.controls.execute("media.next"))
        self.assertEqual(self.player.index, 0)
        self.assertTrue(self.controls.execute("media.toggle"))
        self.assertEqual(transport.commands[-1]["action"], "pause")
        self.settings.setPlaybackProtection(False)
        self.assertTrue(self.controls.execute("media.next"))
        self.assertEqual(self.player.index, 1)
        self.assertTrue(self.controls.execute("media.previous"))
        self.assertEqual(self.player.index, 0)
        self.assertTrue(self.media.adjustVolume(0.5))
        self.assertTrue(self.controls.execute("media.mute"))
        self.assertEqual(transport.commands[-1]["volume"], 0)
        volume = self.player.volume
        self.assertTrue(self.controls.execute("media.up"))
        self.assertAlmostEqual(transport.commands[-1]["volume"], volume + 0.05)
        self.assertTrue(self.controls.execute("media.down"))
        self.assertAlmostEqual(transport.commands[-1]["volume"], volume)
        self.assertTrue(self.controls.execute("media.stop"))

    def test_frozen_and_failing_controls_reject_without_losing_configuration(self):
        self.controls.freeze(True)
        self.assertTrue(self.controls.available(PROJECTION_SCREENS_TOGGLE))
        self.assertFalse(self.controls.execute(PROJECTION_SCREENS_TOGGLE))
        self.assertEqual(self.monitors.active_handles(), ["projector"])
        self.controls.freeze(False)
        with (
            patch.object(self.media, "execute", side_effect=RuntimeError("target failed")),
            self.assertLogs("solin.features.automations.targets", level="ERROR"),
        ):
            self.assertFalse(self.controls.execute("media.mute"))
        self.assertTrue(self.controls.execute("media.mute"))

    def test_projection_toggle_leaves_windowed_output_and_timer_reservation_in_place(self):
        self.monitors.setWindowed(True)
        self.assertTrue(self.controls.execute(PROJECTION_SCREENS_TOGGLE))
        self.assertEqual(self.monitors.active_handles(), ["windowed"])
        self.assertTrue(self.controls.execute(PROJECTION_SCREENS_TOGGLE))
        self.assertEqual(self.monitors.active_handles(), ["projector", "windowed"])
        self.assertEqual(self.monitors.handles_for("timer"), ["clock"])
        self.assertTrue(self.monitors.assign("projector", "timer", replace="media"))
        self.assertFalse(self.controls.execute(PROJECTION_SCREENS_TOGGLE))
        self.assertEqual(self.monitors.active_handles(), ["windowed"])

    def wait_timer(self):
        self.assertTrue(wait_until(self.timer.saved, lambda: not self.timer.busy))
        self.assertFalse(self.timer.error)

    def test_timer_uses_committed_order_and_honors_the_start_context(self):
        self.assertFalse(self.controls.execute(TIMER_START_NEXT))
        self.assertFalse(self.controls.execute(TIMER_STOP))
        self.assertTrue(self.timer.load())
        self.wait_timer()
        plan = self.timer.plan
        assert plan is not None
        first, second, third, *_ = plan.parts()
        self.assertTrue(self.timer.execute(Run("start", second.id)))
        self.wait_timer()
        guarded = ControlTargets(
            self.controls,
            media=self.media,
            timer=self.timer,
            scenes=self.scenes,
            monitors=self.monitors,
            timer_start_allowed=lambda: False,
        )
        self.assertFalse(guarded.execute(TIMER_START_NEXT))
        self.assertFalse(self.timer.busy)
        self.assertTrue(guarded.execute(TIMER_STOP))
        self.assertFalse(self.controls.execute(TIMER_START_NEXT))
        self.wait_timer()
        self.assertFalse(self.controls.execute(TIMER_STOP))
        self.assertTrue(self.controls.execute(TIMER_START_NEXT))
        self.assertFalse(self.controls.execute(TIMER_START_NEXT))
        self.wait_timer()
        plan = self.timer.plan
        assert plan is not None
        states = {part.id: part.state for part in plan.parts()}
        self.assertIs(states[first.id], PartState.IDLE)
        self.assertIs(states[second.id], PartState.STOPPED)
        self.assertIs(states[third.id], PartState.RUNNING)

    def wait_scenes(self):
        self.assertTrue(wait_until(self.scenes.saved, lambda: not self.scenes.busy))
        self.assertFalse(self.scenes.error)

    def test_scoped_scene_options_follow_commits_and_takes_follow_the_output(self):
        self.assertEqual(self.controls.scenes(), [])
        self.assertFalse(self.controls.execute(scene_step_action(SCENE_NEXT, "program")))
        changes = QSignalSpy(self.controls.changed)
        self.scenes.start("Default", "Media", "Camera")
        self.scenes.ensureLoaded()
        self.wait_scenes()
        document = cast(dict, self.scenes.document)
        collection = document["collectionId"]
        first, *_, last = (scene["id"] for scene in document["scenes"])
        first_projection = scene_take_action("projection", collection, first)
        last_projection = scene_take_action("projection", collection, last)
        program = scene_take_action("program", collection, first)
        rows = self.controls.scenes()
        self.assertIn(first_projection, [row["id"] for row in rows if row["output"] == "projection"])
        self.assertIn(program, [row["id"] for row in rows if row["output"] == "program"])
        self.assertEqual(changes.count(), 1)
        self.assertFalse(self.controls.available(f"scene.take:program:{first}"))
        self.assertFalse(self.controls.execute(scene_take_action("program", "other", first)))

        original_program = self.scenes.desiredProgram
        self.assertTrue(self.controls.execute(first_projection))
        self.wait_scenes()
        self.assertTrue(self.controls.execute(scene_step_action(SCENE_PREVIOUS, "projection")))
        self.assertFalse(self.controls.execute(first_projection))
        self.wait_scenes()
        self.assertEqual(self.scenes.desiredProjection, last)
        self.assertEqual(self.scenes.desiredProgram, original_program)
        self.assertTrue(self.controls.execute(program))
        self.wait_scenes()
        self.assertEqual(self.scenes.desiredProgram, first)
        self.assertTrue(self.controls.execute(scene_step_action(SCENE_NEXT, "projection")))
        self.wait_scenes()
        self.assertEqual(self.scenes.desiredProjection, first)
        self.assertEqual(changes.count(), 1)

        self.scenes.freeze(True)
        self.assertTrue(self.controls.available(last_projection))
        self.assertFalse(self.controls.execute(last_projection))
        self.scenes.freeze(False)
        self.scenes.execute("renameScene", {"id": last, "name": "Renamed"})
        self.wait_scenes()
        self.assertEqual(changes.count(), 2)
        renamed = next(row for row in self.controls.scenes() if row["id"] == last_projection)
        self.assertEqual(renamed["title"], "Renamed")
        self.scenes.execute("createCollection", {"name": "Other"})
        self.wait_scenes()
        catalog = cast(dict, self.scenes.document)["collections"]
        other = next(row["id"] for row in catalog if row["id"] != collection)
        self.scenes.execute("activateCollection", {"id": other})
        self.wait_scenes()
        self.assertEqual(changes.count(), 3)
        self.assertFalse(self.controls.available(last_projection))
        self.assertFalse(self.controls.execute(last_projection))
