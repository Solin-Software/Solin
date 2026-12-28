"""Migration tests use disposable copies of both generations of profile storage."""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from datetime import date
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QObject

from solin.core.media.framing import IDENTITY_IMAGE_TRANSFORM, ImageTransform
from solin.features.distribution import storage as distribution
from solin.features.media_panel.storage import GroupCommand
from solin.features.media_tree.domain import Node
from solin.features.media_tree.repository import TreeCommand, TreeResult
from solin.features.meetings.model import Meeting, Schedule
from solin.features.meetings.records import Edition, MeetingKey
from solin.features.meetings.storage import MeetingCommand
from solin.features.playlists.repository import CatalogCommand
from solin.features.profiles import repository, schema
from solin.features.profiles.legacy import LegacyMeeting, LegacyProfile, LegacyRegistry, LegacySource
from solin.features.profiles.model import (
    BackgroundSongOptions,
    Changes,
    Options,
    ProfileData,
    WindowPlacement,
    ZoomOptions,
)
from solin.features.profiles.repository import ProfileRepository
from solin.features.profiles.worker import Command, StorageWorker
from solin.features.scenes.operator_store import OperatorStore


class MigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "solin.sqlite3"
        self.store = self.enterContext(closing(ProfileRepository(self.path)))

    def test_import_preserves_existing_profiles_and_later_user_changes(self) -> None:
        local = self.store.create("Center")
        schedule = Schedule(weekend=Meeting(0, "08:45"))
        sources = (
            LegacyProfile(
                "a",
                "CENTER",
                schedule,
                1.0,
                meetings_auto_download=True,
                media_language="T",
                browser_zoom=1.5,
                monitor_allocations=(("A", "timer"),),
                zoom=ZoomOptions(enabled=False, monitoring=True),
            ),
            LegacyProfile("b", "Center", None, 1.0),
        )
        self.store.import_profiles(sources)
        catalog = self.store.load_catalog()
        self.assertEqual(len(set(catalog.values())), 3)
        self.assertEqual(self.store.load(local), ProfileData())
        imported = next(key for key in catalog if self.store.load(key).schedule == schedule)
        other = next(key for key in catalog if key not in (local, imported))
        self.assertEqual(
            self.store.load(imported).options,
            Options(meetings_auto_download=True, media_language="T", browser_zoom=1.5),
        )
        self.assertEqual(self.store.load(other), ProfileData())
        self.assertEqual(self.store.load(imported).monitor_allocations, (("A", "timer"),))
        self.assertEqual(self.store.load(imported).zoom, sources[0].zoom)
        self.store.rename(imported, "New name")
        self.store.update(imported, Changes(self.store.load(imported), ProfileData()))
        self.store.remove(other)
        self.store.close()
        self.store.import_profiles(sources)
        self.assertEqual(self.store.load_catalog(), {local: "Center", imported: "New name"})
        self.assertEqual(self.store.load(imported), ProfileData())
        # The old app may reuse a slug for a genuinely new profile.
        self.store.import_profiles((LegacyProfile("b", "Another", None, 2.0),))
        self.assertIn("Another", self.store.load_catalog().values())

    def test_v26_upgrade_imports_sharing_and_playback_once_preserving_local_choices(self) -> None:
        original = ProfileData(Options(theme=2), zoom=ZoomOptions(enabled=False))
        key = self.store.create("Local", original)
        source = LegacyProfile(
            "old",
            "Old",
            None,
            auto_share=True,
            share_hotkey="Alt+S",
            share_x=0,
            share_y=40,
            announce_songs=True,
            start_videos_paused=True,
        )
        fresh = replace(source, key="fresh", name="Fresh")
        self.store.close()
        with closing(sqlite3.connect(self.path)) as db, db:
            for column in (
                "auto_share",
                "share_hotkey",
                "share_x",
                "share_y",
                "announce_songs",
                "start_videos_paused",
            ):
                db.execute(f"ALTER TABLE profiles DROP COLUMN {column}")
            db.execute("PRAGMA user_version = 26")
            db.execute("INSERT INTO legacy_profiles VALUES (?, ?, 13)", (source.source_id, key))
        self.assertEqual(self.store.load(key), original)
        edited = replace(original, options=replace(original.options, auto_share=True, share_hotkey="F1"))
        local = replace(original, options=replace(original.options, share_hotkey="F1"))
        self.store.update(key, Changes(original, edited))
        self.store.update(key, Changes(edited, local))
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("""CREATE TRIGGER reject BEFORE UPDATE ON legacy_profiles
                          BEGIN SELECT RAISE(ABORT, 'rejected'); END""")
            with self.assertRaises(sqlite3.IntegrityError):
                self.store.import_profiles((fresh, source))
            self.assertEqual(self.store.load(key), local)
            self.assertEqual(self.store.load_catalog(), {key: "Local"})
            db.execute("DROP TRIGGER reject")
        self.store.import_profiles((fresh, source))
        imported = next(k for k in self.store.load_catalog() if k != key)
        expected = Options(
            auto_share=True,
            share_hotkey="Alt+S",
            share_x=0,
            share_y=40,
            announce_songs=True,
            start_videos_paused=True,
        )
        self.assertEqual(self.store.load(imported), ProfileData(expected))
        merged = replace(original, options=replace(expected, theme=2, auto_share=False, share_hotkey="F1"))
        self.assertEqual(self.store.load(key), merged)
        self.store.update(key, Changes(merged, local))
        self.store.close()
        self.store.import_profiles((source,))
        self.assertEqual(self.store.load(key), local)

    def test_basic_preferences_reach_new_profiles_and_missing_ones_keep_the_defaults(self) -> None:
        window = WindowPlacement("A", 10, 20, 900, 600, "maximized")
        self.store.import_profiles(
            (
                LegacyProfile(
                    "a",
                    "Chosen",
                    None,
                    choices={"language": "pt_BR", "theme": 2, "volume": 0.0, "loop": True},
                    window=window,
                    scenes_docked=True,
                ),
                LegacyProfile("b", "Untouched", None),
            )
        )
        keys = {name: key for key, name in self.store.load_catalog().items()}
        chosen = self.store.load(keys["Chosen"])
        self.assertEqual(chosen.options, Options(language="pt_BR", theme=2, volume=0.0, loop=True))
        self.assertEqual(chosen.window, window)
        self.assertEqual(self.store.load(keys["Untouched"]), ProfileData())
        docks = {name: OperatorStore(self.path, key).load()["dock"] for name, key in keys.items()}
        self.assertEqual(docks, {"Chosen": 2, "Untouched": 0})

    def test_earlier_imports_receive_basic_preferences_once_without_replacing_local_choices(self) -> None:
        untouched = self.store.create("Untouched", ProfileData(Options(volume=0.45, play_order=1)))
        local = ProfileData(
            Options(language="en_US", theme=1, volume=0.3, rate=0.75, play_order=0),
            window=WindowPlacement("B", 0, 0, 800, 600, "normal"),
        )
        edited = self.store.create("Edited", local)
        OperatorStore(self.path, edited).set_dock(0)
        first = LegacyProfile(
            "a",
            "A",
            None,
            choices={"language": "pt_BR", "theme": 2, "volume": 0.6, "rate": 1.5, "play_order": 0},
            window=WindowPlacement("A", 10, 20, 900, 600, "maximized"),
            scenes_docked=True,
        )
        second = replace(first, key="b", choices={**first.choices, "play_order": 2})
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executemany(
                "INSERT INTO legacy_profiles VALUES (?, ?, 18)",
                ((first.source_id, untouched), (second.source_id, edited)),
            )
        self.store.import_profiles((first, second))
        imported = self.store.load(untouched)
        self.assertEqual(
            imported.options, Options(language="pt_BR", theme=2, volume=0.6, rate=1.5, play_order=0)
        )
        self.assertEqual(imported.window, first.window)
        self.assertEqual(OperatorStore(self.path, untouched).load()["dock"], 2)
        self.assertEqual(self.store.load(edited), local)
        self.assertEqual(OperatorStore(self.path, edited).load()["dock"], 0)
        # Returning to the system defaults is a later choice.
        reset = replace(imported, options=replace(imported.options, language="", theme=0), window=None)
        self.store.update(untouched, Changes(imported, reset))
        self.store.import_profiles((first, second))
        self.assertEqual(self.store.load(untouched), reset)

    def test_beta_updates_are_imported_once_and_a_stable_source_changes_nothing(self) -> None:
        north, south = (LegacyProfile(key, key, None) for key in ("north", "south"))
        self.store.load_catalog()
        distribution.settings(self.path, beta=True)
        self.store.import_profiles(LegacyRegistry((north,)))
        self.assertTrue(distribution.settings(self.path).beta)
        distribution.settings(self.path, beta=False)
        self.store.import_profiles(LegacyRegistry((north, south), receive_beta=True))
        self.assertFalse(distribution.settings(self.path).beta)

    def test_earlier_imports_receive_beta_updates_with_the_same_transaction(self) -> None:
        key = self.store.create("Local")
        source = LegacyProfile("old", "Old", None)
        before = distribution.settings(self.path, beta=False, history=True)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("INSERT INTO legacy_profiles VALUES (?, ?, 18)", (source.source_id, key))
            db.execute("""CREATE TRIGGER reject BEFORE UPDATE ON legacy_profiles
                          BEGIN SELECT RAISE(ABORT, 'rejected'); END""")
            db.commit()
            registry = LegacyRegistry((source,), receive_beta=True)
            with self.assertRaises(sqlite3.IntegrityError):
                self.store.import_profiles(registry)
            self.assertEqual(distribution.settings(self.path), before)
            db.execute("DROP TRIGGER reject")
            db.commit()
        self.store.import_profiles(registry)
        self.assertEqual(distribution.settings(self.path), replace(before, beta=True))

    def test_first_import_can_enable_beta_updates_before_the_settings_are_opened(self) -> None:
        self.store.import_profiles(LegacyRegistry((LegacyProfile("a", "A", None),), receive_beta=True))
        options = distribution.settings(self.path)
        self.assertTrue(options.beta)
        self.assertFalse(options.upgraded)

    def test_playlist_import_preserves_hierarchy_occurrences_and_source_files(self) -> None:
        registry = self.path.parent / "profiles.json"
        registry.write_text(
            '{"profiles":[{"id":"a","name":"East"},{"id":"b","name":"West"}]}', encoding="utf-8"
        )
        root = self.path.parent / "profiles" / "a"
        root.mkdir(parents=True)
        media = root / "clip.mp4"
        media.write_bytes(b"original")
        clip = dict(
            id="clip",
            title="First",
            type="video",
            url=str(media),
            section_id="sub",
            start_trim_ticks=100_001,
            end_trim_ticks=700_002,
            base_duration_ticks=30_000_001,
            duration_seconds=9,
        )
        playlist = dict(
            id="saved",
            name="Program",
            sections=[
                dict(id="group", name="Group", collapsed=True, position=0),
                dict(id="sub", name="Part", parent_id="group", position=0),
            ],
            markers=[dict(id="cue", text="Cue", subsection_id="sub", position=1)],
            items=[
                clip,
                dict(
                    id="repeat",
                    title="Again",
                    type="video",
                    url=str(media),
                    section_id="sub",
                    duration_seconds=3.125,
                ),
            ],
        )
        path = root / "playlists.json"
        original = json.dumps(
            dict(version=1, playlists=[playlist, dict(id="empty", name="Empty", items=[])])
        ).encode()
        path.write_bytes(original)
        source = LegacySource(lambda: registry, lambda *_: {})
        self.store.import_profiles(source.read())
        self.store.close()
        profiles = {name: key for key, name in self.store.load_catalog().items()}
        self.assertFalse(self.store.playlists(CatalogCommand(profiles["West"])).entries)
        key = profiles["East"]
        entries = self.store.playlists(CatalogCommand(key)).entries
        self.assertEqual([(e.name, e.count) for e in entries], [("Program", 2), ("Empty", 0)])
        tree = self.store.tree(TreeCommand(key, entries[0].context)).tree
        self.assertTrue(tree.by_id["group"].collapsed)
        self.assertEqual(tree.children["sub"], ["clip", "cue", "repeat"])
        first, repeated = tree.by_id["clip"], tree.by_id["repeat"]
        self.assertEqual(first.path, str(media))
        self.assertEqual(repeated.path, first.path)
        self.assertEqual((first.details.start_trim_ticks, first.details.end_trim_ticks), (100_001, 700_002))
        self.assertEqual(first.details.base_duration_ticks, 30_000_001)
        self.assertEqual(repeated.details.base_duration_ticks, 31_250_000)
        self.assertFalse(repeated.details.trimmed)
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(media.read_bytes(), b"original")

    def test_playlist_upgrade_rolls_back_with_revision_and_retries_without_replacing_local_edits(self):
        key = self.store.create("Local")
        local = self.store.playlists(CatalogCommand(key, "create", name="Music"))
        source = LegacyProfile("a", "East", None, profile_root=self.path.parent)
        path = self.path.parent / "playlists.json"
        path.write_text('{"playlists":[{"name":"MUSIC"},{"name":"Video"}]}', encoding="utf-8")
        with closing(sqlite3.connect(self.path, isolation_level=None)) as db:
            db.execute("INSERT INTO legacy_profiles VALUES (?, ?, 11)", (source.source_id, key))
            db.execute("""CREATE TRIGGER reject BEFORE INSERT ON playlists WHEN NEW.name='Video'
                          BEGIN SELECT RAISE(ABORT, 'rejected'); END""")
            with self.assertRaises(sqlite3.IntegrityError):
                self.store.import_profiles((source,))
            self.assertEqual(self.store.playlists(CatalogCommand(key)).entries, local.entries)
            self.assertEqual(db.execute("SELECT revision FROM legacy_profiles").fetchone(), (11,))
            db.execute("DROP TRIGGER reject")
        self.store.import_profiles((source,))
        entries = self.store.playlists(CatalogCommand(key)).entries
        self.assertEqual(entries[0], local.entries[0])
        self.assertEqual([e.name for e in entries], ["Music", "MUSIC (2)", "Video"])
        video = entries[-1]
        self.store.playlists(CatalogCommand(key, "remove", video.context, revision=video.revision))
        path.write_text("{broken", encoding="utf-8")
        self.store.close()
        self.store.import_profiles((source,))
        self.assertEqual(self.store.playlists(CatalogCommand(key)).entries, entries[:-1])

    def test_invalid_playlist_store_does_not_consume_the_import_revision(self):
        source = LegacyProfile("a", "East", None, profile_root=self.path.parent)
        path = self.path.parent / "playlists.json"
        for document in (
            {"version": True, "playlists": []},
            {"version": 2, "playlists": []},
            {"playlists": {}},
            {"playlists": [{"name": "Bad", "items": [None]}]},
            {"playlists": [{"name": "Bad", "items": [{"section_id": "absent"}]}]},
        ):
            with self.subTest(document=document):
                path.write_text(json.dumps(document), encoding="utf-8")
                with self.assertRaises(ValueError):
                    self.store.import_profiles((source,))
                self.assertEqual(self.store.load_catalog(), {})
        path.write_text('{"playlists":[{"name":"Recovered"}]}', encoding="utf-8")
        self.store.import_profiles((source,))
        (key,) = self.store.load_catalog()
        (entry,) = self.store.playlists(CatalogCommand(key)).entries
        self.assertEqual(entry.name, "Recovered")

    def test_second_import_revision_preserves_local_changes_and_tombstones(self) -> None:
        profile = self.seed_schema(2)
        key = MeetingKey("wt", date(2026, 4, 6), "ASL", True)
        record = {
            "nodes": [{"type": "section", "id": "part", "collapsed": True, "title": "Operator title"}],
            "deleted_source_keys": ["removed"],
        }
        source = LegacyProfile(
            "old",
            "Previous",
            Schedule(midweek=Meeting(1, "19:00")),
            meetings_auto_download=True,
            media_language="ASL",
            meetings=(LegacyMeeting(key, "20260100", record),),
        )
        deleted = LegacyProfile("deleted", "Gone", None)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executemany(
                "INSERT INTO legacy_profiles VALUES (?, ?, 1)",
                ((source.source_id, profile), (deleted.source_id, None)),
            )
        self.store.import_profiles((source, deleted))
        self.assertEqual(self.store.load_catalog(), {profile: "Local"})
        saved = self.store.load(profile)
        expected = Options(
            language="pt_BR", volume=0.45, play_order=1, media_language="ASL", meetings_auto_download=True
        )
        self.assertEqual(saved, ProfileData(expected))
        catalog = self.store.meeting(MeetingCommand("catalog", profile, "token"))
        self.assertEqual([s.key for s in catalog.snapshots], [key])
        tree = TreeCommand(profile, key.context)
        initial = self.store.tree(tree)
        (section,) = initial.nodes
        self.assertEqual(section.title, "Operator title")
        self.assertTrue(section.collapsed)
        self.store.tree(replace(tree, revision=initial.revision, nodes=()))
        local = ProfileData(Options(language="pt_BR"))
        self.store.update(profile, Changes(saved, local))
        self.store.close()
        self.store.import_profiles((source,))
        self.assertEqual(self.store.load(profile), local)
        self.assertEqual(self.store.tree(tree).nodes, ())
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(
                db.execute("SELECT source_key FROM meeting_exclusions").fetchall(), [("removed",)]
            )
            self.assertEqual(
                db.execute("SELECT revision FROM legacy_profiles WHERE profile_id=?", (profile,)).fetchone(),
                (repository._IMPORT_REVISION,),
            )

    def test_unsupported_items_survive_import_and_refresh_without_creating_media_sources(self):
        key = MeetingKey("wt", date(2026, 4, 6), "T", False)
        targets = ["solin-part:scene/abc", "solin-part:participants", "https://example.invalid/document"]
        items = [
            dict(
                id=str(i),
                type="media",
                title=f"Step {i}",
                media_type="part" if i < 2 else "document",
                media_ref=dict(
                    file_path=url, mime_type="application/x-solin-part" if i < 2 else "application/pdf"
                ),
            )
            for i, url in enumerate(targets)
        ]
        source = LegacyProfile(
            "old", "Previous", None, meetings=(LegacyMeeting(key, "202601", {"nodes": items}),)
        )
        self.store.import_profiles((source,))
        (profile,) = self.store.load_catalog()
        read = TreeCommand(profile, key.context)
        initial = self.store.tree(read)
        self.assertFalse(initial.tree.paths or initial.tree.remote_keys)
        edited = initial.tree.edit("1", "Operator title", "")
        self.store.tree(replace(read, revision=initial.revision, nodes=edited))
        published = MeetingCommand(
            "publish", profile, "token", key, Edition("Study", "202601", "", [], [], True)
        )
        (snapshot,) = self.store.meeting(published).snapshots
        self.assertFalse(snapshot.sources or snapshot.additional_media)
        self.store.close()
        self.store.import_profiles((source,))
        self.assertEqual(self.store.tree(read).nodes, edited)
        with closing(sqlite3.connect(self.path)) as db:
            records = [
                json.loads(row[0])
                for row in db.execute("SELECT payload FROM meeting_origins ORDER BY node_id")
            ]
        self.assertEqual([item["media_ref"]["file_path"] for item in records], targets)
        self.assertEqual([item["media_type"] for item in records], ["part", "part", "document"])

    def test_upgrade_repairs_misclassified_parts_without_reimport_or_losing_edits(self):
        key = MeetingKey("mwb", date(2026, 4, 6), "T", False)
        source = LegacyProfile(
            "old", "Previous", None, meetings=(LegacyMeeting(key, "202601", {"nodes": []}),)
        )
        self.store.import_profiles((source,))
        (profile,) = self.store.load_catalog()
        read = TreeCommand(profile, key.context)
        original = self.store.tree(read)
        group = Node("s", "section", "Local", collapsed=True)
        part = Node("p", "media", "Renamed", group.id, path="solin-part:scene/abc", media_type="video")
        video = Node("v", "media", "Clip", path="local.mp4", media_type="video")
        saved = self.store.tree(replace(read, revision=original.revision, nodes=(group, part, video)))
        self.store.close()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("PRAGMA user_version = 17")
        repaired = self.store.tree(read)
        self.assertEqual(repaired.tree.paths, (video.path,))
        self.assertEqual(repaired.nodes, (group, replace(part, path="", media_type=""), video))
        self.assertGreater(repaired.revision, saved.revision)
        self.store.close()
        self.assertEqual(self.store.tree(read).revision, repaired.revision)
        with closing(sqlite3.connect(self.path)) as db:
            payload = db.execute("SELECT payload FROM meeting_origins WHERE node_id='p'").fetchone()[0]
        self.assertEqual(json.loads(payload)["media_ref"]["file_path"], part.path)

    def test_import_preserves_manual_and_hidden_image_framing_without_replaying_a_reset(self) -> None:
        key = MeetingKey("wt", date(2026, 4, 6), "E", False)
        record = {"version": 1, "zoom": 2, "norm_x": 0.1, "norm_y": -0.3}
        ref = {"file_path": "local.png"}
        manual = {
            "id": "manual",
            "type": "media",
            "media_type": "image",
            "title": "Local",
            "media_ref": ref,
            "image_framing": record,
        }
        official = dict(manual, id="hidden", meeting_generated=True, meeting_source_key="media:1")
        source = LegacyProfile(
            "old",
            "Previous",
            None,
            meetings=(
                LegacyMeeting(
                    key,
                    "1",
                    {
                        "nodes": [
                            manual,
                            dict(manual, id="invalid", image_framing=dict(record, version=99)),
                            dict(manual, id="video", media_type="video"),
                        ],
                        "canonical_nodes": [official],
                        "hidden_canonical_media": {
                            "media:1": dict(official, image_framing=dict(record, zoom=3))
                        },
                        "deleted_source_keys": ["media:1"],
                    },
                ),
            ),
        )
        self.store.import_profiles((source,))
        (profile,) = self.store.load_catalog()
        read = TreeCommand(profile, key.context)
        saved = self.store.tree(read)
        first, invalid, video = saved.nodes
        self.assertEqual(first.framing, ImageTransform(2, 0.1, -0.3))
        self.assertEqual(invalid.framing, IDENTITY_IMAGE_TRANSFORM)
        self.assertEqual(video.framing, IDENTITY_IMAGE_TRANSFORM)
        reset = replace(first, framing=IDENTITY_IMAGE_TRANSFORM)
        edited = self.store.tree(replace(read, revision=saved.revision, nodes=(reset, invalid, video)))
        self.store.close()
        self.store.import_profiles((source,))
        restored = self.store.tree(replace(read, revision=edited.revision, restore=True))
        self.assertEqual(restored.tree.by_id["manual"], reset)
        self.assertEqual(restored.tree.by_id["hidden"].framing, ImageTransform(3, 0.1, -0.3))
        self.assertTrue(restored.tree.by_id["hidden"].pending)
        self.assertEqual(ref["file_path"], "local.png")

    def test_v23_upgrade_keeps_existing_schedules_opt_in_and_import_respects_explicit_defaults(self) -> None:
        original = ProfileData(schedule=Schedule(weekend=Meeting(0, "08:45")), zoom=ZoomOptions(dock=1))
        key = self.store.create("Local", original)
        source = LegacyProfile(
            "old",
            "Old",
            None,
            zoom=ZoomOptions(enabled=False, monitoring=True, background_song_link=True),
            background_song=BackgroundSongOptions(True, 90, 0, 120),
        )
        other = replace(source, key="other", name="Other")
        self.store.close()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DROP TABLE background_song_preferences")
            db.execute("PRAGMA user_version = 23")
            db.execute("INSERT INTO legacy_profiles VALUES (?, ?, 10)", (source.source_id, key))
        self.assertEqual(self.store.load(key), original)
        edited = replace(
            original,
            zoom=ZoomOptions(dock=1, background_song_link=True),
            background_song=BackgroundSongOptions(True, 40, 10),
        )
        local = replace(original, background_song=BackgroundSongOptions(fade_seconds=10))
        self.store.update(key, Changes(original, edited))
        self.store.update(key, Changes(edited, local))
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("""CREATE TRIGGER reject BEFORE UPDATE ON legacy_profiles
                          BEGIN SELECT RAISE(ABORT, 'rejected'); END""")
            with self.assertRaises(sqlite3.IntegrityError):
                self.store.import_profiles((other, source))
            self.assertEqual(self.store.load(key), local)
            self.assertEqual(self.store.load_catalog(), {key: "Local"})
            db.execute("DROP TRIGGER reject")
        self.store.import_profiles((other, source))
        merged = replace(
            local, background_song=BackgroundSongOptions(fade_seconds=10, stop_before_seconds=120)
        )
        self.assertEqual(self.store.load(key), merged)
        fresh = next(k for k in self.store.load_catalog() if k != key)
        self.assertEqual(
            self.store.load(fresh), ProfileData(zoom=other.zoom, background_song=other.background_song)
        )
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(
                db.execute("SELECT revision FROM legacy_profiles WHERE profile_id=?", (key,)).fetchone(),
                (repository._IMPORT_REVISION,),
            )
        self.store.update(key, Changes(merged, local))
        self.store.close()
        self.store.import_profiles((source,))
        self.assertEqual(self.store.load(key), local)

    def test_v19_upgrade_leaves_zoom_import_explicit_and_preserves_local_choices(self) -> None:
        original = ProfileData(Options(browser_zoom=1.5))
        key = self.store.create("Local", original)
        flags = ZoomOptions(enabled=False, mute_during_playback=True, monitoring=True, timer_integration=True)
        source = LegacyProfile("legacy", "Old", None, zoom=flags, browser_zoom=2.0)
        self.store.close()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DROP TABLE zoom_preferences")
            db.execute("PRAGMA user_version = 19")
            db.execute("INSERT INTO legacy_profiles VALUES (?, ?, 9)", (source.source_id, key))
        self.assertEqual(self.store.load(key), original)
        edited = replace(original, zoom=ZoomOptions(enabled=False, dock=1))
        local = replace(original, zoom=ZoomOptions(dock=1))
        self.store.update(key, Changes(original, edited))
        self.store.update(key, Changes(edited, local))
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (schema._VERSION,))
            db.execute("""CREATE TRIGGER reject BEFORE UPDATE ON legacy_profiles
                          BEGIN SELECT RAISE(ABORT, 'rejected'); END""")
            with self.assertRaises(sqlite3.IntegrityError):
                self.store.import_profiles((source,))
            self.assertEqual(self.store.load(key), local)
            self.assertEqual(db.execute("SELECT revision FROM legacy_profiles").fetchone(), (9,))
            db.execute("DROP TRIGGER reject")
            self.store.import_profiles((source,))
            self.assertEqual(
                db.execute("SELECT revision FROM legacy_profiles").fetchone(), (repository._IMPORT_REVISION,)
            )
        merged = replace(original, zoom=replace(flags, enabled=True, dock=1))
        self.assertEqual(self.store.load(key), merged)
        self.store.update(key, Changes(merged, original))
        self.store.close()
        self.store.import_profiles((source,))
        self.assertEqual(self.store.load(key), original)

    def test_v11_monitor_import_fills_only_missing_keys_once_without_replaying_framing(self) -> None:
        profile = self.store.create("Local", ProfileData(Options(language="pt_BR")))
        source = LegacyProfile(
            "legacy",
            "Old",
            None,
            match_projection_aspect=True,
            monitor_allocations=(("A", "off"), ("B", "timer")),
        )
        self.store.close()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DROP TABLE monitor_allocations")
            db.execute("PRAGMA user_version = 11")
            db.execute("INSERT INTO legacy_profiles VALUES (?, ?, 4)", (source.source_id, profile))
        upgraded = self.store.load(profile)
        self.assertEqual(upgraded, ProfileData(Options(language="pt_BR")))
        local = replace(upgraded, monitor_allocations=(("A", "timer"),))
        self.store.update(profile, Changes(upgraded, local))
        self.store.import_profiles((source,))
        merged = self.store.load(profile)
        self.assertEqual(merged, replace(local, monitor_allocations=(("A", "timer"), ("B", "timer"))))
        self.store.update(profile, Changes(merged, upgraded))
        self.store.close()
        self.store.import_profiles((source,))
        self.assertEqual(self.store.load(profile), upgraded)

    def test_v10_moves_only_valid_image_framing_from_origins_atomically(self) -> None:
        profile = self.store.create("Local")
        key = MeetingKey("wt", date(2026, 4, 6), "E", False)
        read = TreeCommand(profile, key.context)
        image = Node("photo", "media", "Photo", path="local.png", media_type="image")
        nodes = (image, replace(image, id="invalid"), replace(image, id="other", media_type="audio"))
        saved = self.store.tree(replace(read, nodes=nodes))
        self.store.tree(TreeCommand(profile, "other-tree", nodes=(image,)))
        self.store.close()
        record = {"version": 1, "zoom": 2, "norm_x": 0.25, "norm_y": -0.5}
        with closing(sqlite3.connect(self.path)) as db, db:
            for field in ("framing_zoom", "framing_x", "framing_y"):
                db.execute(f"ALTER TABLE media_nodes DROP COLUMN {field}")
            db.execute("PRAGMA user_version = 10")
            db.execute(
                "INSERT INTO meetings(profile_id,context,kind,day,language,sign,title,issue,cover,dependencies) "
                "VALUES (?, ?, 'wt', '2026-04-06', 'E', 0, 'Study', '1', '', '[]')",
                (profile, key.context),
            )
            original = {
                "type": "media",
                "id": image.id,
                "media_type": "image",
                "meeting_generated": True,
                "meeting_source_key": "media:photo",
                "media_ref": {"file_path": image.path, "image_framing": None},
                "image_framing": dict(record, zoom=4),
            }
            hidden = dict(original, id="hidden", meeting_source_key="media:hidden")
            db.execute("UPDATE meetings SET canonical=?", (json.dumps([original, hidden]),))
            for node in nodes:
                payload = {
                    "meeting_generated": True,
                    "meeting_source_key": f"media:{node.id}",
                    "media_ref": {"label": node.title, "image_framing": None},
                    "image_framing": "broken" if node.id == "invalid" else record,
                }
                db.execute(
                    "INSERT INTO meeting_origins VALUES (?, ?, ?, ?)",
                    (profile, key.context, node.id, json.dumps(payload)),
                )
            db.execute("""CREATE TRIGGER stop BEFORE UPDATE ON meeting_origins
                          BEGIN SELECT RAISE(ABORT, 'storage error'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.load_catalog()
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (10,))
            db.execute("DROP TRIGGER stop")
        expected = (replace(image, framing=ImageTransform(2, 0.25, -0.5)), *nodes[1:])
        self.assertEqual(self.store.tree(read), TreeResult(read, saved.revision, expected))
        self.assertEqual(self.store.tree(TreeCommand(profile, "other-tree")).nodes, (image,))
        with closing(sqlite3.connect(self.path)) as db:
            origins = db.execute("SELECT payload FROM meeting_origins").fetchall()
            self.assertEqual(len(origins), len(nodes))
            for (payload,) in origins:
                self.assertNotIn("image_framing", payload)
                self.assertEqual(json.loads(payload)["media_ref"], {"label": image.title})
            canonical = json.loads(db.execute("SELECT canonical FROM meetings").fetchone()[0])
            self.assertNotIn("image_framing", canonical[0])
        restored = self.store.tree(replace(read, revision=saved.revision, restore=True))
        self.assertEqual(restored.tree.by_id[image.id].framing, expected[0].framing)
        self.assertEqual(restored.tree.by_id["hidden"].framing, ImageTransform(4, 0.25, -0.5))

    def test_v9_framing_import_does_not_replay_other_settings(self) -> None:
        key = self.store.create("Local")
        source = LegacyProfile("legacy", "Old", None, browser_zoom=2.5, match_projection_aspect=True)
        self.store.close()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("ALTER TABLE profiles DROP COLUMN match_projection_aspect")
            db.execute("ALTER TABLE profiles DROP COLUMN constrain_to_frame")
            db.execute("PRAGMA user_version = 9")
            db.execute("INSERT INTO legacy_profiles VALUES (?, ?, 3)", (source.source_id, key))
        self.store.import_profiles((source,))
        saved = self.store.load(key)
        self.assertEqual(saved.options, Options(match_projection_aspect=True))
        self.store.update(key, Changes(saved, ProfileData()))
        self.store.import_profiles((source,))
        self.assertEqual(self.store.load(key), ProfileData())

    def test_v20_upgrade_preserves_media_settings_and_defaults_video_quality(self) -> None:
        profile = self.store.create("Local")
        saved = ProfileData(Options(media_language="ASL", meetings_auto_download=True))
        self.store.update(profile, Changes(ProfileData(), saved))
        self.store.close()
        with closing(sqlite3.connect(self.path)) as db, db:
            for table in ("music_variants", "music_tracks", "music_collections", "download_aliases"):
                db.execute(f"DROP TABLE {table}")
            db.execute("ALTER TABLE profiles DROP COLUMN video_quality")
            db.execute("PRAGMA user_version = 20")
        self.assertEqual(self.store.load(profile), saved)
        self.assertEqual(self.store.load(profile).options.video_quality, 720)

    def test_v8_profile_language_survives_and_new_catalogs_need_no_schema_change(self) -> None:
        profile = self.store.create("Local")
        saved = ProfileData(
            Options(language="pt_BR", media_language="ASL", browser_zoom=1.5),
            Schedule(Meeting(2, "19:00"), Meeting(0, "09:30")),
        )
        self.store.update(profile, Changes(ProfileData(), saved))
        self.store.close()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("ALTER TABLE profiles DROP COLUMN language")
            db.execute(
                "ALTER TABLE profiles ADD COLUMN language TEXT NOT NULL DEFAULT 'pt_BR' "
                "CHECK (language IN ('', 'en_US', 'pt_BR'))"
            )
            db.execute("PRAGMA user_version = 8")
        self.assertEqual(self.store.load(profile), saved)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("UPDATE profiles SET language = 'fr_FR' WHERE id = ?", (profile,))
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE profiles SET language = 'invalid!' WHERE id = ?", (profile,))
            db.rollback()

    def test_v7_upgrade_defaults_zoom_until_explicit_import_without_replaying_meetings(self) -> None:
        key = MeetingKey("wt", date(2026, 4, 6), "E", False)
        source = LegacyProfile(
            "old",
            "Previous",
            None,
            meetings_auto_download=True,
            media_language="ASL",
            meetings=(LegacyMeeting(key, "1", {"nodes": []}),),
            browser_zoom=1.5,
        )
        other = LegacyProfile("other", "Other", None, browser_zoom=2.0)
        profile = self.store.create("Local")
        edited = self.store.create("Edited")
        self.store.close()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("ALTER TABLE profiles DROP COLUMN browser_zoom")
            db.execute("PRAGMA user_version = 7")
            db.executemany(
                "INSERT INTO legacy_profiles VALUES (?, ?, 2)",
                ((source.source_id, profile), (other.source_id, edited)),
            )
        self.assertEqual(self.store.load(profile).options.browser_zoom, 1.0)
        local = ProfileData(Options(browser_zoom=1.25))
        self.store.update(edited, Changes(ProfileData(), local))
        self.store.import_profiles((source, other))
        self.assertEqual(self.store.load(edited), local)
        self.assertEqual(self.store.load(profile), ProfileData(Options(browser_zoom=1.5)))
        self.assertEqual(self.store.tree(TreeCommand(profile, key.context)).revision, 0)

    def test_tree_failure_rolls_back_preferences_and_revision_for_retry(self) -> None:
        profile = self.seed_schema(2)
        key = MeetingKey("mwb", date(2026, 4, 6), "T", False)
        source = LegacyProfile(
            "old",
            "Previous",
            None,
            media_language="T",
            meetings=(LegacyMeeting(key, "20260300", {"nodes": []}),),
            browser_zoom=1.75,
            monitor_allocations=(("A", "timer"),),
        )
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO legacy_profiles VALUES (?, ?, 1)", (source.source_id, profile))
        before = self.store.load(profile)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("""CREATE TRIGGER stop BEFORE INSERT ON meetings
                        BEGIN SELECT RAISE(FAIL, 'storage error'); END""")
            with self.assertRaises(sqlite3.IntegrityError):
                self.store.import_profiles((source,))
            self.assertEqual(self.store.load(profile), before)
            self.assertEqual(self.store.tree(TreeCommand(profile, key.context)).revision, 0)
            self.assertEqual(db.execute("SELECT revision FROM legacy_profiles").fetchone(), (1,))
            db.execute("DROP TRIGGER stop")
        self.store.import_profiles((source,))
        self.assertEqual(
            self.store.load(profile).options,
            Options(language="pt_BR", volume=0.45, play_order=1, media_language="T", browser_zoom=1.75),
        )
        self.assertEqual(self.store.load(profile).monitor_allocations, (("A", "timer"),))
        self.assertEqual(self.store.tree(TreeCommand(profile, key.context)).revision, 1)

    def test_startup_reads_source_once_even_after_removing_all_profiles(self) -> None:
        registry = self.path.with_name("profiles.json")
        registry.write_text('{"profiles":[{"id":"east","name":"East"}]}', encoding="utf-8")
        source = LegacySource(lambda: registry, lambda *_: {})
        owner = QObject()

        def start(source: LegacySource):
            worker = StorageWorker(self.path, owner, legacy=source)
            worker.start()
            try:
                return worker.submit(Command("start")).result(timeout=5)
            finally:
                worker.finish()

        first = start(source)
        self.assertFalse(first.error)
        self.assertTrue(first.selected)
        self.store.remove(first.selected)
        registry.write_text("broken", encoding="utf-8")
        self.assertEqual(start(source).catalog, {})
        registry.write_text('{"profiles":[{"id":"east","name":"East"},{"id":"west","name":"West"}]}')
        self.assertEqual(start(source).catalog, {})
        forced = start(replace(source, force=True))
        self.assertEqual(forced.catalog, {forced.selected: "West"})

    def test_upgrade_recognizes_a_completed_import_even_if_the_profile_was_deleted(self) -> None:
        self.store.import_profiles((LegacyProfile("east", "East", None),))
        (profile,) = self.store.load_catalog()
        self.store.remove(profile)
        self.store.close()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DROP TABLE source_imports")
            db.execute("PRAGMA user_version = 44")
        self.assertFalse(self.store.needs_profile_import())
        self.assertEqual(self.store.load_catalog(), {})

    def test_absent_registry_completes_first_start(self) -> None:
        registry = self.path.with_name("profiles.json")
        self.store.import_profiles(LegacySource(lambda: registry, lambda *_: {}).read())
        self.store.close()
        self.assertFalse(self.store.needs_profile_import())

    def test_failed_batch_rolls_back_profiles_and_import_markers(self) -> None:
        existing = self.store.create("Local")
        profiles = (LegacyProfile("a", "East", None), LegacyProfile("b", "West", None))
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("""CREATE TRIGGER stop BEFORE INSERT ON profiles WHEN NEW.name = 'West'
                        BEGIN SELECT RAISE(FAIL, 'storage error'); END""")
            with self.assertRaises(sqlite3.IntegrityError):
                self.store.import_profiles(profiles)
            self.assertEqual(self.store.load_catalog(), {existing: "Local"})
            self.assertTrue(self.store.needs_profile_import())
            db.execute("DROP TRIGGER stop")
        self.store.import_profiles(profiles)
        self.assertFalse(self.store.needs_profile_import())
        self.assertEqual(set(self.store.load_catalog().values()), {"Local", "East", "West"})

    def seed_schema(self, version: int) -> str:
        key = str(uuid4())
        with closing(sqlite3.connect(self.path)) as db, db:
            for statement in schema._PROFILE_SCHEMA:
                db.execute(statement)
            db.execute("INSERT INTO profiles VALUES (?, 'Local', 'local', 'pt_BR', 0, 0.45, 1, 1, 0)", (key,))
            if version == 2:
                for statement in schema._TREE_SCHEMA:
                    db.execute(statement)
            db.execute(f"PRAGMA user_version = {version}")
        return key

    def test_v32_upgrade_discards_demo_controls_and_allows_explicit_import(self) -> None:
        key = self.store.create("Local", ProfileData(Options(language="pt_BR")))
        self.store.close()
        source = LegacyProfile(
            "source",
            "Installed",
            None,
            integration_values={
                "control_keys/shortcuts": json.dumps([{"action": "media.down", "sequence": "F8"}]),
                "auto_keys/actions": json.dumps(
                    [{"event": "video_ended", "kind": "usb_relay", "relay_on": True}]
                ),
                "auto_keys/enabled": True,
            },
        )
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
                DROP TABLE automation_preferences;
                DROP TABLE obs_preferences;
                DROP TABLE bindings;
                DROP TABLE event_rules;
                CREATE TABLE bindings(profile_id TEXT,device TEXT,action TEXT,binding TEXT) STRICT;
                CREATE TABLE event_rules(profile_id TEXT,position INTEGER PRIMARY KEY,id TEXT,event TEXT,
                    sequence TEXT,enabled INTEGER) STRICT;
                CREATE INDEX event_order ON event_rules(profile_id,position);
                PRAGMA user_version=32;
            """)
            db.execute("INSERT INTO legacy_profiles VALUES (?,?,17)", (source.source_id, key))
            db.executemany(
                "INSERT INTO bindings VALUES (?,?,?,?)",
                [
                    (key, "keyboard", "up", "F2"),
                    (key, "controller", "toggle", "A"),
                ],
            )
            db.execute("INSERT INTO event_rules VALUES (?,1,'demo','ended','Ctrl+F3',1)", (key,))
        self.assertEqual(self.store.load(key), ProfileData(Options(language="pt_BR")))
        self.store.close()
        self.store.import_profiles((source,))
        self.assertEqual(self.store.load_catalog(), {key: "Local"})
        controls = self.store.load(key).automation
        self.assertEqual([(b.action, b.sequence) for b in controls.bindings], [("media.down", "F8")])
        self.assertEqual([(r.event, r.kind) for r in controls.rules], [("video_ended", "usb_relay")])
        self.assertTrue(controls.enabled)

    def test_v34_upgrade_starts_without_a_saved_window_and_preserves_preferences(self) -> None:
        initial = ProfileData(Options(language="pt_BR"))
        key = self.store.create("Local", initial)
        self.store.close()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DROP TABLE window_placements")
            db.execute("PRAGMA user_version=34")
        self.assertEqual(self.store.load(key), initial)

    def test_v45_upgrade_keeps_docks_and_starts_editors_at_responsive_defaults(self) -> None:
        initial = ProfileData(Options(right_panel_width=310, bottom_panel_height=180))
        key = self.store.create("Local", initial)
        self.store.close()
        with closing(sqlite3.connect(self.path)) as db, db:
            for panel in ("scenes", "sources", "layers", "properties"):
                db.execute(f"ALTER TABLE profiles DROP COLUMN {panel}_panel_width")
            db.execute("PRAGMA user_version=45")
        self.assertEqual(self.store.load(key), initial)

    def test_v46_upgrade_preserves_profiles_and_adds_an_empty_bible_catalog(self) -> None:
        initial = ProfileData(Options(media_language="T"))
        key = self.store.create("Local", initial)
        self.store.close()
        with closing(sqlite3.connect(self.path)) as db, db:
            for table in ("bible_markers", "bible_recordings", "bible_books"):
                db.execute(f"DROP TABLE {table}")
            db.execute("PRAGMA user_version=46")
        self.assertEqual(self.store.load(key), initial)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (schema._VERSION,))
            self.assertIsNone(db.execute("SELECT book FROM bible_books").fetchone())
            self.assertIsNone(db.execute("SELECT id FROM bible_recordings").fetchone())
            self.assertIsNone(db.execute("SELECT verse FROM bible_markers").fetchone())

    def test_v48_upgrade_keeps_display_assignments_and_leaves_the_preview_off(self) -> None:
        initial = ProfileData(monitor_allocations=(("A", "off"), ("B", "timer")))
        key = self.store.create("Hall", initial)
        self.store.close()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("ALTER TABLE profiles DROP COLUMN windowed_preview")
            db.execute("PRAGMA user_version=48")
        self.assertEqual(self.store.load(key), initial)
        with closing(sqlite3.connect(self.path)) as db, self.assertRaises(sqlite3.IntegrityError):
            db.execute("UPDATE profiles SET windowed_preview=2")

    def test_v46_rejects_incompatible_marker_keys_and_rolls_back_the_upgrade(self) -> None:
        key = self.store.create("Local")
        self.store.close()
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("DROP TABLE bible_books")
            db.execute("DROP TABLE bible_markers")
            db.execute("""
                CREATE TABLE bible_markers (
                    recording_id INTEGER REFERENCES bible_recordings(id) ON DELETE CASCADE,
                    position INTEGER, verse INTEGER, start_ms INTEGER, end_ms INTEGER,
                    PRIMARY KEY (recording_id, verse)
                ) STRICT
            """)
            db.execute("PRAGMA user_version=46")
            with self.assertRaises(sqlite3.DatabaseError):
                self.store.load(key)
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (46,))
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_schema WHERE name='bible_books'").fetchone())
            self.assertEqual(db.execute("SELECT id FROM profiles").fetchone(), (key,))

    def test_v36_upgrade_starts_with_default_panel_sizes_and_preserves_preferences(self) -> None:
        initial = ProfileData(Options(language="pt_BR", volume=0.3))
        key = self.store.create("Local", initial)
        self.store.close()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("ALTER TABLE profiles DROP COLUMN right_panel_width")
            db.execute("ALTER TABLE profiles DROP COLUMN bottom_panel_height")
            db.execute("PRAGMA user_version=36")
        self.assertEqual(self.store.load(key), initial)
        resized = replace(initial, options=replace(initial.options, right_panel_width=300))
        self.store.update(key, Changes(initial, resized))
        self.store.close()
        self.assertEqual(self.store.load(key), resized)

    def test_v37_upgrade_leaves_the_timer_panel_off_and_preserves_preferences(self) -> None:
        initial = ProfileData(Options(language="pt_BR", right_panel_width=300))
        key = self.store.create("Local", initial)
        self.store.close()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("ALTER TABLE profiles DROP COLUMN timer_in_rail")
            db.execute("ALTER TABLE profiles DROP COLUMN timer_dock")
            db.execute("PRAGMA user_version=37")
        self.assertEqual(self.store.load(key), initial)
        pinned = replace(initial, options=replace(initial.options, timer_in_rail=True, timer_dock=2))
        self.store.update(key, Changes(initial, pinned))
        self.store.close()
        self.assertEqual(self.store.load(key), pinned)

    def test_v38_upgrade_starts_without_a_panel_order_and_preserves_docks(self) -> None:
        initial = ProfileData(Options(language="pt_BR", timer_in_rail=True, timer_dock=2))
        key = self.store.create("Local", initial)
        self.store.close()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("ALTER TABLE profiles DROP COLUMN panel_order")
            db.execute("PRAGMA user_version=38")
        self.assertEqual(self.store.load(key), initial)
        arranged = replace(initial, options=replace(initial.options, panel_order="scenes timer"))
        self.store.update(key, Changes(initial, arranged))
        self.store.close()
        self.assertEqual(self.store.load(key), arranged)

    def test_v39_upgrade_starts_without_an_open_tab_and_preserves_the_order(self) -> None:
        initial = ProfileData(Options(timer_in_rail=True, timer_dock=2, panel_order="scenes timer"))
        key = self.store.create("Local", initial)
        self.store.close()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("ALTER TABLE profiles DROP COLUMN right_panel_tool")
            db.execute("ALTER TABLE profiles DROP COLUMN bottom_panel_tool")
            db.execute("PRAGMA user_version=39")
        self.assertEqual(self.store.load(key), initial)
        opened = replace(
            initial, options=replace(initial.options, right_panel_tool="room", bottom_panel_tool="timer")
        )
        self.store.update(key, Changes(initial, opened))
        self.store.close()
        self.assertEqual(self.store.load(key), opened)

    def test_v40_upgrade_starts_with_the_default_sidebar_and_preserves_the_panels(self) -> None:
        initial = ProfileData(Options(panel_order="scenes timer", right_panel_tool="room"))
        key = self.store.create("Local", initial)
        self.store.close()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("ALTER TABLE profiles DROP COLUMN sidebar_layout")
            db.execute("PRAGMA user_version=40")
        self.assertEqual(self.store.load(key), initial)
        arranged = replace(initial, options=replace(initial.options, sidebar_layout="timer more more/room"))
        self.store.update(key, Changes(initial, arranged))
        self.store.close()
        self.assertEqual(self.store.load(key), arranged)

    def test_v41_upgrade_offers_the_media_panel_and_preserves_the_trees(self) -> None:
        initial = ProfileData(Options(timer_in_rail=True, sidebar_layout="timer more more/room"))
        key = self.store.create("Local", initial)
        read = TreeCommand(key, "tree")
        self.store.tree(replace(read, nodes=(Node("group", "section", "Songs", collapsed=True),)))
        self.store.close()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("ALTER TABLE profiles DROP COLUMN media_in_rail")
            db.execute("ALTER TABLE profiles DROP COLUMN media_dock")
            db.execute("DROP TABLE media_panel_groups")
            db.execute("PRAGMA user_version=41")
        self.assertEqual(self.store.load(key), initial)
        self.assertEqual(self.store.panel_groups(GroupCommand(key, "tree")).collapsed, {"group": True})
        pinned = replace(initial, options=replace(initial.options, media_in_rail=False, media_dock=1))
        self.store.update(key, Changes(initial, pinned))
        self.store.close()
        self.assertEqual(self.store.load(key), pinned)

    def test_upgrade_from_v1_preserves_existing_profile_and_import_mapping(self) -> None:
        key = self.seed_schema(1)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO legacy_profiles VALUES ('source', ?, 1)", (key,))
        self.assertEqual(self.store.load_catalog(), {key: "Local"})
        read = TreeCommand(key, "other-tree")
        self.assertEqual(self.store.tree(read), TreeResult(read))
        write = replace(read, nodes=(Node("test", "section", "Test"),))
        self.assertEqual(self.store.tree(write).revision, 1)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (schema._VERSION,))
            self.assertEqual(db.execute("SELECT profile_id FROM legacy_profiles").fetchone(), (key,))
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())

    def test_failed_upgrade_keeps_version_and_rolls_back_new_tables(self) -> None:
        key = self.seed_schema(1)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("ALTER TABLE profiles RENAME COLUMN volume TO unknown")
            with self.assertRaises(sqlite3.DatabaseError):
                self.store.load_catalog()
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (1,))
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_schema WHERE name='media_trees'").fetchone())
            self.assertEqual(db.execute("SELECT id FROM profiles").fetchone(), (key,))

    def test_v2_preserves_existing_tree_and_revision_with_blank_artwork_and_opt_in_off(self) -> None:
        key = self.seed_schema(2)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO media_trees VALUES (?, 'other-tree', 5)", (key,))
            db.execute(
                "INSERT INTO media_nodes VALUES (?, 'other-tree', 'a', NULL, NULL, 'media', 'Audio', "
                "'', 0, 'a.mp3', 'audio', 40000)",
                (key,),
            )
        self.assertEqual(
            self.store.load(key), ProfileData(Options(language="pt_BR", volume=0.45, play_order=1))
        )
        read = TreeCommand(key, "other-tree")
        item = Node("a", "media", "Audio", path="a.mp3", media_type="audio", duration=40000)
        self.assertEqual(self.store.tree(read), TreeResult(read, 5, (item,)))
        edited = replace(item, artwork="https://example.invalid/art")
        self.store.tree(replace(read, revision=5, nodes=(edited,)))
        self.store.close()
        self.assertEqual(self.store.tree(read), TreeResult(read, 6, (edited,)))

    def test_early_v3_restores_profiles_and_marks_only_unverified_meetings_for_repair(self) -> None:
        profile = self.store.create("Local")
        other = self.store.create("Other")
        self.store.close()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("ALTER TABLE meetings DROP COLUMN complete")
            db.execute("ALTER TABLE meetings DROP COLUMN canonical")
            db.execute("PRAGMA user_version = 3")
            for kind, dependencies in (("mwb", '[{"pub":"mwb"}]'), ("wt", "[]")):
                key = MeetingKey(kind, date(2026, 4, 6), "T", False)
                db.execute("INSERT INTO media_trees VALUES (?, ?, 7)", (profile, key.context))
                db.execute(
                    "INSERT INTO meetings VALUES (?, ?, ?, '2026-04-06', 'T', 0, 'Study', '1', '', ?)",
                    (profile, key.context, kind, dependencies),
                )
        self.assertEqual(set(self.store.load_catalog()), {profile, other})
        self.store.close()
        saved = self.store.meeting(MeetingCommand("catalog", profile, "token")).snapshots
        self.assertEqual(
            {s.key.kind: (s.complete, s.revision) for s in saved}, {"mwb": (True, 7), "wt": (False, 7)}
        )

    def test_late_v3_keeps_explicit_partial_state_even_with_dependencies(self) -> None:
        profile = self.store.create("Local")
        self.store.close()
        key = MeetingKey("wt", date(2026, 4, 6), "E", False)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("ALTER TABLE meetings DROP COLUMN canonical")
            db.execute("PRAGMA user_version = 3")
            db.execute("INSERT INTO media_trees VALUES (?, ?, 2)", (profile, key.context))
            db.execute(
                "INSERT INTO meetings VALUES (?, ?, 'wt', '2026-04-06', 'E', 0, 'Study', '1', '', ?, 0)",
                (profile, key.context, '[{"pub":"w"}]'),
            )
        (snapshot,) = self.store.meeting(MeetingCommand("catalog", profile, "token")).snapshots
        self.assertFalse(snapshot.complete)
        self.assertTrue(snapshot.dependencies)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (schema._VERSION,))

    def test_missing_artwork_column_rejects_a_damaged_database(self) -> None:
        key = self.store.create("Local")
        self.store.close()
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("ALTER TABLE media_nodes RENAME COLUMN artwork TO unknown")
            with self.assertRaises(sqlite3.DatabaseError):
                self.store.remove(key)
            self.assertEqual(db.execute("SELECT id FROM profiles").fetchone(), (key,))

    def test_unknown_unversioned_and_future_databases_are_left_intact(self) -> None:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)")
            db.execute("INSERT INTO unrelated VALUES (1)")
        for version in (0, 999):
            with closing(sqlite3.connect(self.path)) as db:
                db.execute(f"PRAGMA user_version = {version}")
                with self.assertRaises(sqlite3.DatabaseError):
                    self.store.load_catalog()
                self.assertEqual(db.execute("SELECT * FROM unrelated").fetchall(), [(1,)])
                self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (version,))
                self.assertEqual(db.execute("SELECT name FROM sqlite_schema").fetchall(), [("unrelated",)])
