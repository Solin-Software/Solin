"""Expanded groups of the media panel beside the tree that provides their first state."""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QObject, Qt

from solin.features.media_panel.storage import GroupCommand, GroupResult
from solin.features.media_tree.domain import Node
from solin.features.media_tree.repository import TreeCommand
from solin.features.profiles.repository import ProfileRepository
from solin.features.profiles.worker import StorageWorker

SONGS = Node("songs", "section", "Songs", collapsed=True)
CHOICES = Node("choices", "subsection", "Choices", parent=SONGS.id)
CLIP = Node("clip", "media", "Clip", CHOICES.id, path="clip.mp4", media_type="video")
TALKS = Node("talks", "section", "Talks")


class PanelGroupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "solin.sqlite3"
        self.store = self.enterContext(closing(ProfileRepository(self.path)))
        self.profile = self.store.create("Local")
        self.read = GroupCommand(self.profile, "meeting:1")
        self.revision = 0
        self.edit(SONGS, CHOICES, CLIP, TALKS)

    def edit(self, *nodes: Node) -> None:
        result = self.store.tree(TreeCommand(self.profile, "meeting:1", self.revision, nodes))
        self.assertFalse(result.error)
        self.revision = result.revision

    def groups(self) -> dict[str, bool]:
        return self.store.panel_groups(self.read).collapsed

    def test_first_read_copies_the_tree_and_later_changes_stay_apart(self) -> None:
        self.assertEqual(self.groups(), {"songs": True, "choices": False, "talks": False})
        self.store.panel_groups(replace(self.read, key="talks", collapsed=True))
        self.edit(replace(SONGS, collapsed=False), CHOICES, CLIP, TALKS)
        self.store.close()
        self.assertEqual(self.groups(), {"songs": True, "choices": False, "talks": True})
        self.assertEqual(
            [node.collapsed for node in self.store.tree(TreeCommand(self.profile, "meeting:1")).nodes],
            [False] * 4,
        )

    def test_edits_keep_the_state_of_surviving_groups(self) -> None:
        self.groups()
        for key in ("choices", "talks"):
            self.store.panel_groups(replace(self.read, key=key, collapsed=True))
        # Rename, reorder and change the parent in the same edit.
        self.edit(replace(TALKS, title="Public talks"), replace(CHOICES, parent=TALKS.id), CLIP, SONGS)
        self.assertEqual(self.groups(), {"songs": True, "choices": True, "talks": True})

    def test_removed_groups_leave_nothing_behind_and_new_ones_follow_the_tree(self) -> None:
        self.groups()
        self.store.panel_groups(replace(self.read, key="talks", collapsed=True))
        self.edit(SONGS, CHOICES, CLIP)
        self.store.panel_groups(replace(self.read, key="talks", collapsed=True))
        self.assertEqual(self.groups(), {"songs": True, "choices": False})
        self.edit(SONGS, CHOICES, CLIP, TALKS)
        self.assertEqual(self.groups(), {"songs": True, "choices": False, "talks": False})

    def test_profiles_and_contexts_do_not_share_groups(self) -> None:
        self.groups()
        other = self.store.create("Other")
        for command in (GroupCommand(other, "meeting:1"), GroupCommand(self.profile, "meeting:2")):
            self.store.panel_groups(replace(command, key="songs", collapsed=False))
            self.assertEqual(self.store.panel_groups(command).collapsed, {})
        self.assertTrue(self.groups()["songs"])

    def test_a_storage_failure_still_answers_the_panel(self) -> None:
        owner = QObject()
        worker = StorageWorker(self.path, owner)
        results: list[GroupResult] = []
        worker.panelGroupsCompleted.connect(results.append, Qt.ConnectionType.DirectConnection)
        worker.submit_panel_groups(self.read)
        with (
            patch.object(ProfileRepository, "panel_groups", side_effect=sqlite3.OperationalError),
            self.assertLogs("solin.features.profiles.worker"),
        ):
            worker.start()
            worker.finish()
        (result,) = results
        self.assertIs(result.command, self.read)
        self.assertFalse(result.collapsed)
