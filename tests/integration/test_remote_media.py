"""Exercise HTTP callbacks against an actual disposable profile and simulated transport."""

import asyncio
import json
import unittest
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QGuiApplication, QImage

from solin.core.jw.language_catalog import LanguageCatalog
from solin.core.media.framing import ImageTransform
from solin.core.remote_control.media.contracts import (
    CommandError,
    CommandErrorCode,
    NextCommand,
    PauseCommand,
    PlaybackState,
    PlayCommand,
    ProjectionOrigin,
    ProjectionSource,
    RemoteCommand,
    RemoteMediaKind,
    ResumeCommand,
    SeekCommand,
    SetVolumeCommand,
    StopCommand,
)
from solin.core.remote_control.paths import WEB_ROOT
from solin.core.remote_control.security import (
    InMemorySessionStore,
    LoginRateLimiter,
    RemoteControlCredentialsStore,
)
from solin.features.media_tree.details import MediaDetails
from solin.features.media_tree.domain import Node, Tree
from solin.features.media_tree.operations import Change, Request
from solin.features.playlists.presenter import Playlists
from solin.features.playlists.repository import CatalogCommand
from solin.features.profiles.model import ProfileData
from solin.features.profiles.repository import ProfileRepository
from solin.features.profiles.session import ProfileSession
from solin.features.profiles.worker import StorageWorker
from solin.features.remote.media import RemoteMediaAdapter
from tests.support.playback import Transport, simulate_playback, start_playback
from tests.support.qml import require_type
from tests.support.qt import owned
from tests.support.signals import wait_for_signal, wait_until


class _Callbacks(QObject):
    done = Signal()


def command_id() -> str:
    return str(uuid4())


class RemoteMediaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        simulate_playback(self)
        root = Path(self.enterContext(TemporaryDirectory()))
        database = root / "profiles.db"
        self.image = root / "private.png"
        pixels = QImage(16, 16, QImage.Format.Format_RGB32)
        pixels.fill(0xFF11FF00)
        assert pixels.save(str(self.image))
        url = "https://example.invalid/private.mp4?secret=1"
        song = Node(
            url,
            "media",
            url,
            "sub",
            path=url,
            media_type="video",
            duration=10000,
            details=MediaDetails(10000000, 20000000),
        )
        self.nodes = (
            Node("group", "section", "Group", collapsed=True),
            Node("sub", "subsection", "Nested", "group", collapsed=True),
            Node("mark", "marker", "Marker", "sub"),
            Node(
                "still",
                "media",
                "Slide",
                "sub",
                path=str(self.image),
                media_type="image",
                framing=ImageTransform(1.5),
            ),
            replace(song, id="gone", path=str(root / "private-missing.mp4")),
            song,
            replace(song, id="again", title="Again", details=MediaDetails()),
            replace(song, id="pending", path="pending:song"),
        )
        with closing(ProfileRepository(database)) as store:
            profile = store.create("Operator")
            result = store.playlists(CatalogCommand(profile, "create", name="Set", nodes=self.nodes))
            self.entry = result.entries[0]
        self.owner = owned(self, _Callbacks())
        self.pool = self.enterContext(ThreadPoolExecutor(max_workers=1))
        self.worker = StorageWorker(database, self.owner)
        self.worker.start()
        self.addCleanup(self.worker.finish)
        languages = LanguageCatalog(self.worker.database.parent / "cache", self.owner)
        self.addCleanup(languages.tasks.shutdown)
        self.session = ProfileSession(
            profile, ProfileData(), self.worker, self.owner, languages, profile_name="Operator"
        )
        self.addCleanup(self.session.shutdown)
        self.playlists = require_type(self.session.playlists, Playlists)
        self.playlists.start()
        self.assertTrue(wait_until(self.playlists.changed, lambda: bool(self.playlists.items)))
        self.playlists.search("not visible")
        self.transport = require_type(self.session.player.service.engine, Transport)
        self.adapter = RemoteMediaAdapter(self.session, RemoteControlCredentialsStore(), self.owner)
        self.addCleanup(self.adapter.shutdown)
        self.adapter.set_active(True)
        self.assertTrue(wait_until(self.adapter.catalog_became_ready, lambda: self.adapter.is_ready))
        self.state = self.adapter.state
        self.wire = self.module()
        self.collection = self.state.catalog.collections[0]
        self.group = self.collection.nodes[0]
        self.items = self.group.children[0].children

    def module(self):
        return self.adapter.build_http_module(
            sessions=InMemorySessionStore(),
            rate_limiter=LoginRateLimiter(),
            assets_directory=WEB_ROOT / "media",
            shared_assets_directory=WEB_ROOT / "shared",
            localization_provider=lambda: {},
            enabled_predicate=lambda: True,
            theme_provider=lambda: "light",
        )._dependencies

    def send(self, command: RemoteCommand) -> CommandError | None:
        async def submit():
            return await self.wire.command_handler(command)

        future = self.pool.submit(asyncio.run, submit())
        future.add_done_callback(lambda _: self.owner.done.emit())
        self.assertTrue(wait_until(self.owner.done, future.done))
        return future.result()

    def play(self, index: int) -> PlayCommand:
        return PlayCommand(
            command_id(),
            ProjectionOrigin(ProjectionSource.PLAYLIST, self.collection.id, self.items[index].id),
            self.state.catalog_revision,
            True,
        )

    def test_folded_occurrences_keep_identity_trim_framing_and_protection(self):
        self.assertIsNone(self.playlists.current)
        self.assertTrue(self.group.collapsed)
        self.assertEqual([node.available for node in self.items[1:]], [True, False, True, True, False])
        self.assertEqual(self.items[3].duration_ms, 7000)
        error = self.send(self.play(2))
        assert error and error.code == CommandErrorCode.UNAVAILABLE
        play = self.play(3)
        self.assertIsNone(self.send(play))
        service = self.session.player.service
        self.assertTrue(wait_until(service.trackChanged, lambda: service.has_session))
        self.assertEqual(service.index, 1)
        self.assertEqual([track.key for track in service.tracks], ["still", self.nodes[5].id, "again"])
        self.assertEqual(service.tracks[0].framing, ImageTransform(1.5))
        opened = self.transport.commands[-1]
        self.assertTrue(opened["startPaused"])
        self.assertEqual((opened["startTrimTicks"], opened["endTrimTicks"]), (10000000, 20000000))
        self.transport.report("paused")
        self.assertTrue(
            wait_until(
                self.adapter.snapshot_updated, lambda: self.state.playback.state == PlaybackState.PAUSED
            )
        )
        self.assertEqual(self.state.playback.origin, play.origin)
        self.assertNotIn("private", json.dumps(self.state.snapshot().to_dict()))
        epoch = self.state.playback.playback_session_id
        assert epoch
        self.assertIsNone(self.send(SeekCommand(command_id(), epoch, 2000)))
        self.assertIsNone(self.send(ResumeCommand(command_id(), epoch)))
        self.transport.report("playing")
        for command in (
            self.play(1),
            NextCommand(command_id(), epoch),
            SeekCommand(command_id(), epoch, 1000),
        ):
            error = self.send(command)
            assert error and error.code == CommandErrorCode.BLOCKED
        self.assertIsNone(self.send(SetVolumeCommand(command_id(), epoch, 35)))
        self.assertEqual(service.volume, 0.35)
        self.assertIsNone(self.send(PauseCommand(command_id(), epoch)))
        self.transport.report("paused")
        self.assertIsNone(self.send(NextCommand(command_id(), epoch)))
        self.assertEqual(service.index, 2)
        stale = self.send(ResumeCommand(command_id(), epoch))
        assert stale and stale.code == CommandErrorCode.PLAYBACK_STALE
        self.assertIsNone(self.send(StopCommand(command_id())))
        self.assertEqual(self.state.playback.state, PlaybackState.IDLE)
        self.assertFalse(self.session.player.hasSession)

    def test_stop_closes_desktop_audio_even_with_protection_enabled(self):
        player = self.session.player
        start_playback(player, 2)
        self.transport.report("playing", position=2000)
        self.assertTrue(player.locked)
        self.assertIsNone(self.send(StopCommand(command_id())))
        self.assertEqual(self.transport.commands[-1]["action"], "stop")
        self.assertFalse(player.hasSession)
        self.assertEqual(self.state.playback.state, PlaybackState.IDLE)
        self.assertIsNone(self.send(StopCommand(command_id())))

    def test_image_in_mixed_queue_offers_navigation_and_stop_without_timed_controls(self):
        self.assertIsNone(self.send(self.play(1)))
        self.assertTrue(
            wait_until(
                self.adapter.snapshot_updated, lambda: self.state.playback.media_kind == RemoteMediaKind.IMAGE
            )
        )
        playback = self.state.playback
        self.assertGreater(len(playback.queue), 1)
        controls = playback.capabilities
        self.assertTrue(controls.can_stop)
        self.assertTrue(controls.can_next and controls.can_previous)
        self.assertFalse(controls.can_pause or controls.can_resume or controls.can_set_volume)
        self.assertIsNone(self.send(StopCommand(command_id())))
        self.assertFalse(self.session.player.hasSession)
        self.assertEqual(self.state.playback.state, PlaybackState.IDLE)

    def test_search_does_not_interrupt_play_admission(self):
        self.playlists.search("set")
        assert self.playlists.folders
        self.playlists.folders.search("linked")
        self.assertTrue(self.adapter.is_ready)
        self.assertIsNone(self.send(self.play(3)))

    def test_disabling_during_refresh_retires_unpublished_results(self):
        before = self.state.catalog_revision
        self.adapter.set_active(False)
        self.image.unlink()
        self.adapter.set_active(True)
        self.assertTrue(self.adapter.running)
        self.adapter.set_active(False)
        self.assertTrue(wait_until(self.adapter.idle, lambda: not self.adapter.running))
        self.assertFalse(self.adapter.is_ready)
        self.assertEqual(self.state.catalog_revision, before)
        self.adapter.set_active(True)
        self.assertTrue(wait_until(self.adapter.catalog_became_ready, lambda: self.adapter.is_ready))
        self.assertGreater(self.state.catalog_revision, before)
        error = self.send(self.play(1))
        assert error and error.code == CommandErrorCode.UNAVAILABLE

    def test_inflight_artwork_cannot_outlive_remote_cache_invalidation(self):
        ticket = Future[QImage]()
        handler = self.wire.thumbnail_handler
        assert handler

        async def read() -> bytes | None:
            def retire():
                self.adapter.clear_runtime_caches()
                ticket.set_result(QImage(str(self.image)))

            asyncio.get_running_loop().call_soon(retire)
            return await handler("playlist", self.collection.id, self.items[1].id)

        with patch.object(self.session.assets, "request", return_value=ticket):
            self.assertIsNone(asyncio.run(read()))

    def test_private_edit_invalidates_even_when_public_tree_is_unchanged(self):
        play = self.play(3)
        nodes = tuple(
            replace(n, path="https://example.invalid/other.mp4") if n.id == "again" else n for n in self.nodes
        )
        self.worker.submit_tree(
            Request(
                self.session.profile_id,
                self.entry.context,
                self.entry.revision,
                Tree(self.nodes),
                (),
                edit=lambda _: Change(nodes),
            )
        )
        wait_for_signal(self.worker.treeCompleted)
        error = self.send(play)
        assert error and error.code == CommandErrorCode.CATALOG_STALE
        self.assertTrue(wait_until(self.adapter.catalog_became_ready, lambda: self.adapter.is_ready))
        self.assertGreater(self.state.catalog_revision, play.catalog_revision)
        self.assertEqual(self.state.catalog.collections, (self.collection,))
        error = self.send(play)
        assert error and error.code == CommandErrorCode.CATALOG_STALE
        self.assertFalse(self.transport.commands)

    def test_replaced_host_and_disabled_profile_reject_commands_and_artwork(self):
        image = self.items[1]
        handler = self.wire.thumbnail_handler
        assert handler

        async def read(source: str) -> bytes | None:
            return await handler(source, self.collection.id, image.id)

        self.assertIsNone(asyncio.run(read("meeting")))
        self.assertTrue(asyncio.run(read("playlist")))
        replacement = self.module()
        self.assertIsNone(asyncio.run(read("playlist")))
        error = self.send(self.play(3))
        assert error and error.code == CommandErrorCode.BLOCKED
        self.wire = replacement
        self.session.freeze(True)
        error = self.send(self.play(3))
        assert error and error.code == CommandErrorCode.BLOCKED
        self.session.freeze(False)
        self.adapter.set_active(False)
        self.assertIsNone(asyncio.run(read("playlist")))
        error = self.send(self.play(3))
        assert error and error.code == CommandErrorCode.BLOCKED
        self.assertFalse(self.transport.commands)
