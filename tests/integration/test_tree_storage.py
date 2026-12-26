"""SQLite tree snapshots and the shared profile worker, using disposable stores."""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QObject, Qt

from solin.core.media.framing import ImageTransform
from solin.features.media_tree.domain import Node, Tree
from solin.features.media_tree.operations import Change, Receipt, Request
from solin.features.media_tree.repository import TreeCommand, TreeResult
from solin.features.meetings import storage
from solin.features.profiles.repository import ProfileRepository
from solin.features.profiles.worker import Command, Result, StorageWorker

SECTION = Node("group", "section", "São Paulo", color="#123456", collapsed=True)
SUBSECTION = Node("sub", "subsection", "Part", parent=SECTION.id)
MARKER = Node("mark", "marker", "Pause", parent=SUBSECTION.id)
VIDEO = Node("clip", "media", "Video", SUBSECTION.id, path="clip.mp4", media_type="video", duration=12345)
IMAGE = Node("photo", "media", "Photo", path="photo.png", media_type="image")
NODES = (SECTION, SUBSECTION, MARKER, VIDEO, IMAGE)


class TreeStorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "solin.sqlite3"
        self.store = self.enterContext(closing(ProfileRepository(self.path)))
        self.profile = self.store.create("Local")
        self.read = TreeCommand(self.profile, "meeting:1")
        self.write = replace(self.read, nodes=NODES)

    def test_framing_persists_and_resets_independently_for_repeated_images(self) -> None:
        first = replace(IMAGE, framing=ImageTransform(2, 0.125, -0.25))
        second = replace(IMAGE, id="again", framing=ImageTransform(0.5, -0.2, 0.3))
        read = TreeCommand(self.profile, "workspace")
        saved = self.store.tree(replace(read, nodes=(first, second)))
        self.store.close()
        self.assertEqual(self.store.tree(read).nodes, (first, second))
        self.store.tree(replace(read, revision=saved.revision, nodes=(IMAGE, second)))
        self.assertEqual(self.store.tree(saved.command).error, "conflict")
        self.store.close()
        self.assertEqual(self.store.tree(read).nodes, (IMAGE, second))

    def test_framing_is_only_valid_for_image_occurrences(self) -> None:
        for node in (SECTION, replace(VIDEO, parent="")):
            with self.subTest(node=node), self.assertRaises(ValueError):
                self.store.tree(replace(self.write, nodes=(replace(node, framing=ImageTransform(2)),)))
        self.assertEqual(self.store.tree(self.read).revision, 0)

    def test_edit_and_destination_metadata_share_a_transaction(self) -> None:
        self.store.tree(self.write)
        edit = replace(self.write, revision=1, nodes=(IMAGE,))
        with patch.object(storage, "sync_edit", side_effect=sqlite3.IntegrityError) as hook:
            self.assertEqual(self.store.tree(self.write).error, "conflict")
            with self.assertRaises(sqlite3.IntegrityError):
                self.store.tree(edit)
            self.assertEqual(self.store.tree(self.read), TreeResult(self.read, 1, NODES))
            hook.assert_called_once()
            self.assertEqual(hook.call_args.args[1:], (self.profile, self.read.context, NODES, (IMAGE,)))
        self.assertEqual(self.store.tree(edit), TreeResult(edit, 2, (IMAGE,)))

    def test_profiles_and_contexts_isolate_same_node_ids_and_cascade_deletion(self) -> None:
        other = self.store.create("Other")
        playlist = TreeCommand(self.profile, "playlist")
        remote = TreeCommand(other, self.read.context)
        self.assertEqual(self.store.tree(self.read), TreeResult(self.read))
        self.store.tree(self.write)
        for command in (playlist, remote):
            self.assertEqual(self.store.tree(command), TreeResult(command))
            self.store.tree(replace(command, nodes=(IMAGE,)))
        self.store.close()
        self.assertEqual(self.store.tree(self.read), TreeResult(self.read, 1, NODES))
        self.assertEqual(self.store.tree(playlist), TreeResult(playlist, 1, (IMAGE,)))
        self.store.remove(self.profile)
        with closing(sqlite3.connect(self.path)) as db:
            for table in ("media_trees", "media_nodes"):
                self.assertEqual(db.execute(f"SELECT profile_id FROM {table}").fetchall(), [(other,)])
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
        self.assertEqual(self.store.tree(remote), TreeResult(remote, 1, (IMAGE,)))
        for command in (self.read, self.write):
            with self.assertRaises(KeyError):
                self.store.tree(command)

    def test_stale_edits_cannot_replace_or_resurrect_a_cleared_tree(self) -> None:
        other = self.enterContext(closing(ProfileRepository(self.path)))
        self.assertEqual(other.tree(self.read).revision, 0)
        self.store.tree(self.write)
        self.assertEqual(other.tree(self.write).error, "conflict")
        self.assertEqual(other.tree(self.read).nodes, NODES)
        clear = replace(self.write, nodes=(), revision=1)
        self.assertEqual(other.tree(clear), TreeResult(clear, 2))
        self.assertEqual(self.store.tree(replace(self.write, revision=1)).error, "conflict")
        self.store.close()
        self.assertEqual(self.store.tree(self.read), TreeResult(self.read, 2))

    def test_delta_preserves_unrelated_rows_on_edit_insert_and_subtree_move(self) -> None:
        saved = self.store.tree(self.write)
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                CREATE TRIGGER untouched BEFORE UPDATE ON media_nodes WHEN OLD.id IN ('sub','mark','clip')
                    BEGIN SELECT RAISE(FAIL, 'unrelated update'); END;
                CREATE TRIGGER no_delete BEFORE DELETE ON media_nodes
                    BEGIN SELECT RAISE(FAIL, 'unexpected deletion'); END;
            """)
        edited = replace(SECTION, collapsed=False)
        audio = Node("song", "media", "Audio", path="song.ogg", media_type="audio")
        for nodes in (
            (edited, *NODES[1:]),
            (audio, edited, *NODES[1:]),
            (audio, IMAGE, edited, SUBSECTION, MARKER, VIDEO),
        ):
            command = replace(self.write, nodes=nodes, revision=saved.revision)
            saved = self.store.tree(command)
            self.assertEqual(saved, TreeResult(command, command.revision + 1, nodes))
            self.assertEqual(self.store.tree(self.read), TreeResult(self.read, saved.revision, nodes))

    def test_reparenting_survives_deleting_ancestors_and_failed_save_can_retry(self) -> None:
        self.store.tree(self.write)
        kept = (replace(VIDEO, parent=""), IMAGE)
        change = replace(self.write, revision=1, nodes=kept)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("""CREATE TRIGGER stop AFTER DELETE ON media_nodes
                          BEGIN SELECT RAISE(FAIL, 'write failed'); END""")
            with self.assertRaises(sqlite3.IntegrityError):
                self.store.tree(change)
            self.assertEqual(self.store.tree(self.read), TreeResult(self.read, 1, NODES))
            db.execute("DROP TRIGGER stop")
        self.store.tree(change)
        self.store.close()
        self.assertEqual(self.store.tree(self.read), TreeResult(self.read, 2, kept))

    def test_database_rejects_cross_tree_parent_and_reopen_checks_composite_key(self) -> None:
        self.store.tree(self.write)
        self.store.tree(TreeCommand(self.profile, "playlist", nodes=(IMAGE,)))
        self.store.close()
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("PRAGMA foreign_keys = ON")
            with self.assertRaises(sqlite3.IntegrityError), db:
                db.execute("UPDATE media_nodes SET parent_id = 'group' WHERE context = 'playlist'")
            db.execute("ALTER TABLE media_nodes RENAME TO old_nodes")
            db.execute("""CREATE TABLE media_nodes (
                profile_id TEXT NOT NULL, context TEXT NOT NULL, id TEXT NOT NULL,
                parent_id TEXT, previous_id TEXT, kind TEXT, title TEXT, color TEXT,
                collapsed INTEGER, path TEXT, media_type TEXT, duration INTEGER, artwork TEXT,
                PRIMARY KEY (profile_id, context, id), UNIQUE (profile_id, context, previous_id),
                FOREIGN KEY (profile_id, context) REFERENCES media_trees(profile_id, context) ON DELETE CASCADE,
                FOREIGN KEY (profile_id, context, previous_id) REFERENCES media_nodes(profile_id, context, id)
            ) STRICT""")
            with self.assertRaises(sqlite3.DatabaseError):
                self.store.remove(self.profile)
            self.assertEqual(db.execute("SELECT id FROM profiles").fetchone(), (self.profile,))

    def test_invalid_preorder_and_damaged_chain_are_not_loaded_as_partial_trees(self) -> None:
        for nodes in ((IMAGE, IMAGE), (SECTION, IMAGE, SUBSECTION), (SUBSECTION,)):
            with self.subTest(nodes=nodes), self.assertRaises(ValueError):
                self.store.tree(replace(self.write, nodes=nodes))
        self.store.tree(self.write)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE media_nodes SET previous_id = 'photo' WHERE id = 'group'")
        with self.assertRaises(ValueError):
            self.store.tree(self.read)

    def test_profile_and_tree_commands_share_one_worker_connection_and_signal_separately(self) -> None:
        # Each SQLite in-memory connection has its own independent catalog.
        owner = QObject()
        worker = StorageWorker(Path(":memory:"), owner)
        profiles: list[Result] = []
        trees: list[Receipt] = []
        worker.completed.connect(profiles.append, Qt.ConnectionType.DirectConnection)
        worker.treeCompleted.connect(trees.append, Qt.ConnectionType.DirectConnection)
        worker.start()
        try:
            created = worker.submit(Command("create", name="Memory")).result(timeout=5)
            self.assertFalse(created.error)
            read = Request(created.selected, "workspace", 0, Tree(), ())
            write = replace(read, edit=lambda tree: Change(NODES))
            worker.submit_tree(write)
            worker.submit_tree(read)
        finally:
            worker.finish()
        self.assertEqual(profiles, [created])
        self.assertEqual([result.request for result in trees], [write, read])
        for result in trees:
            assert result.tree
            self.assertEqual(result.tree.nodes, NODES)
            self.assertEqual(result.revision, 1)

    def test_worker_drains_one_fifo_and_recovers_from_failure(self) -> None:
        owner = QObject()
        worker = StorageWorker(self.path, owner)
        results: list[Result | Receipt] = []
        worker.completed.connect(results.append, Qt.ConnectionType.DirectConnection)
        worker.treeCompleted.connect(results.append, Qt.ConnectionType.DirectConnection)
        load = Request(self.profile, "workspace", 0, Tree(), ())
        write = replace(load, edit=lambda tree: Change(NODES))
        stale = replace(load, edit=lambda tree: Change((IMAGE,)))
        remove = Command("remove", self.profile)
        start = Command("start")
        worker.submit_tree(write)
        worker.submit_tree(stale)
        removed = worker.submit(remove)
        worker.submit_tree(load)
        started = worker.submit(start)
        with self.assertLogs("solin.features.profiles.worker"):
            worker.start()
            worker.finish()
        first, conflict, deleted, missing, catalog = results
        assert isinstance(first, Receipt) and first.tree
        self.assertIs(first.request, write)
        self.assertEqual(first.tree.nodes, NODES)
        self.assertEqual(conflict, Receipt(stale, error="conflict"))
        self.assertIs(deleted, removed.result(timeout=0))
        self.assertEqual(missing, Receipt(load, error="storage"))
        self.assertIs(catalog, started.result(timeout=0))
        self.assertEqual(catalog, Result(start, catalog={}))
