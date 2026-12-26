# pyright: strict
"""Observable removal decisions across confirmation, worker admission and commit."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from PySide6.QtCore import QObject
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QSignalSpy

from solin.core.media.assets.service import MediaAssetService
from solin.core.media.deletion import MediaInUseError, MediaLease, deletion_guard
from solin.features.media_tree.controller import MediaTree
from solin.features.media_tree.domain import Node, Policy
from solin.features.media_tree.operations import Request, perform
from solin.features.media_tree.repository import TreeCommand, TreeResult
from tests.support.qml import require_type
from tests.support.qt import owned


class RemovalTests(TestCase):
    def setUp(self) -> None:
        self.app = QGuiApplication.instance() or QGuiApplication([])
        root = Path(self.enterContext(TemporaryDirectory()))
        self.one, self.two = root / "first.wav", root / "second.wav"
        self.one.touch()
        self.two.touch()
        self.folder = owned(self, QObject())
        self.folder.setProperty("managedPaths", [str(self.one), str(self.two)])
        self.folder.setProperty("busy", False)
        self.requests: list[Request] = []
        assets = MediaAssetService(None)
        self.addCleanup(assets.close)
        self.tree = MediaTree("p", "test", Policy(), self.requests.append, self.folder, assets)
        self.addCleanup(self.tree.shutdown)
        self.tree.attach_folder(self.folder)
        self.errors = QSignalSpy(self.tree.failed)
        self.nodes = (
            Node("s", "section", "Section", collapsed=True),
            Node("sub", "subsection", "Nested", "s"),
            Node("a", "media", "First", "sub", path=str(self.one), media_type="audio"),
            Node("b", "media", "Second", "sub", path=str(self.two), media_type="audio"),
            Node("c", "media", "Repeat", "s", path=str(self.two), media_type="audio"),
            Node("other", "media", "First again", path=str(self.one), media_type="audio"),
            Node("external", "media", "External", path=str(root / "other.wav"), media_type="audio"),
        )
        self.tree.load()
        self.tree.completed(perform(self.requests.pop(), lambda c: TreeResult(c, 1, self.nodes)))
        self.scope = frozenset(("a", "b", "c", "external"))
        self.tree.set_additional_media(1, {"": self.scope})

    def test_direct_calls_cannot_authorize_physical_removal(self) -> None:
        self.tree.remove("s", False)
        self.tree.removeAdditionalMedia("", 1)
        self.assertFalse(self.requests)

    def test_group_protects_only_last_references_until_storage_returns(self) -> None:
        plan = self.tree.prepareRemoval("s", False)
        self.assertEqual(plan["files"], 1)
        self.tree.remove("s", False, require_type(plan["token"], str))

        def save(command: TreeCommand) -> TreeResult:
            with deletion_guard(self.one), self.assertRaises(MediaInUseError), deletion_guard(self.two):
                self.fail("Admitted concurrent deletion before storage returned")
            return TreeResult(command, 2, command.nodes or ())

        self.tree.completed(perform(self.requests.pop(), save))
        self.assertEqual(self.tree.tree.nodes, self.nodes[-2:])
        self.assertTrue(self.two.exists())
        with deletion_guard(self.two):
            self.assertTrue(self.tree.ready)

    def test_keep_media_and_repeated_occurrences_are_logical_only(self) -> None:
        self.assertEqual(self.tree.prepareRemoval("a", False)["files"], 0)
        self.assertEqual(self.tree.prepareRemoval("sub", False)["files"], 0)
        plan = self.tree.prepareRemoval("s", False)
        self.tree.remove("s", True, require_type(plan["token"], str))
        with deletion_guard(self.two):
            receipt = perform(self.requests.pop(), lambda c: TreeResult(c, 2, c.nodes or ()))
        self.tree.completed(receipt)
        self.assertEqual(len(self.tree.tree.nodes), 5)
        self.assertTrue(all(not n.parent for n in self.tree.tree.nodes))

    @patch("solin.features.media_tree.controller.CONFIRM_CONTAINER_MEDIA_DELETION", False)
    def test_group_policy_never_implies_permission_to_delete_files(self) -> None:
        plan = self.tree.prepareRemoval("s", False)
        self.assertTrue(plan["keepOnly"])
        self.assertFalse(plan["files"])
        self.tree.remove("s", False, require_type(plan["token"], str))

        def save(command: TreeCommand) -> TreeResult:
            self.assertFalse(command.removals)
            return TreeResult(command, 2, command.nodes or ())

        self.tree.completed(perform(self.requests.pop(), save))
        self.assertEqual(len(self.tree.tree.nodes), 5)

    def test_bulk_checks_lease_at_commit_and_keeps_the_tree_intact(self) -> None:
        plan = self.tree.prepareRemoval("", True)
        self.assertEqual(plan["files"], 1)
        self.tree.removeAdditionalMedia("", 1, require_type(plan["token"], str))
        lease = MediaLease()
        self.addCleanup(lease.release)
        lease.pin(self.two)
        self.tree.completed(perform(self.requests.pop(), lambda _: self.fail("Unexpected write")))
        self.assertEqual(self.errors.at(0), ["in_use"])
        self.assertEqual(self.tree.tree.nodes, self.nodes)
        self.assertTrue(self.tree.ready)

    def test_changed_ownership_provenance_and_busy_folder_invalidate_consent(self) -> None:
        plan = self.tree.prepareRemoval("s", False)
        self.folder.setProperty("managedPaths", [])
        self.tree.remove("s", False, require_type(plan["token"], str))
        plan = self.tree.prepareRemoval("", True)
        self.tree.set_additional_media(1, {"": frozenset(("other",))})
        self.tree.removeAdditionalMedia("", 1, require_type(plan["token"], str))
        plan = self.tree.prepareRemoval("other", False)
        self.folder.setProperty("busy", True)
        self.tree.remove("other", False, require_type(plan["token"], str))
        self.assertFalse(self.requests)
        self.assertEqual(self.errors.count(), 3)

    def test_stale_or_replayed_token_cannot_remove_a_new_selection(self) -> None:
        plan = self.tree.prepareRemoval("s", False)
        self.tree.remove("sub", False, require_type(plan["token"], str))
        self.assertFalse(self.requests)
        self.tree.remove("s", False, require_type(plan["token"], str))
        self.assertFalse(self.requests)

    def test_stale_revision_and_cancelled_dialog_cannot_submit(self) -> None:
        token = require_type(self.tree.prepareRemoval("s", False)["token"], str)
        self.tree.cancelRemoval(token)
        self.tree.remove("s", False, token)
        self.assertFalse(self.requests)
        token = require_type(self.tree.prepareRemoval("s", False)["token"], str)
        self.tree.saveName("s", "section", "", "Changed", "")
        self.tree.completed(perform(self.requests.pop(), lambda c: TreeResult(c, 2, c.nodes or ())))
        self.tree.remove("s", False, token)
        self.assertFalse(self.requests)

    def test_disconnected_folder_cannot_grant_removal_by_returning_an_empty_snapshot(self) -> None:
        self.folder.setProperty("managedPaths", [])
        self.folder.setProperty("configured", True)
        self.folder.setProperty("available", False)
        self.assertFalse(self.tree.prepareRemoval("s", False))
        self.tree.remove("s", False)
        self.assertFalse(self.requests)
        self.assertEqual(self.errors.at(0), ["folder_unavailable"])

    def test_busy_member_blocks_entire_batch_and_releases_other_reservations(self) -> None:
        self.tree.set_additional_media(1, {"": self.scope | {"other"}})
        plan = self.tree.prepareRemoval("", True)
        self.assertEqual(plan["files"], 2)
        self.tree.removeAdditionalMedia("", 1, require_type(plan["token"], str))
        with deletion_guard(self.two):
            self.tree.completed(perform(self.requests.pop(), lambda _: self.fail("Unexpected write")))
            with deletion_guard(self.one):
                self.assertEqual(self.errors.at(0), ["folder_busy"])
        self.assertEqual(self.tree.tree.nodes, self.nodes)
