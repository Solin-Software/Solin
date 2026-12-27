"""Controller invalidations against a deterministic, delayed storage queue."""

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from threading import Event
from unittest.mock import patch

from PySide6.QtCore import QObject, QUrl
from PySide6.QtGui import QGuiApplication, QImage
from PySide6.QtTest import QSignalSpy

from solin.core.media.assets.service import MediaAssetService
from solin.core.media.framing import ImageTransform
from solin.features.media_tree import scanner
from solin.features.media_tree.controller import MediaTree
from solin.features.media_tree.domain import Node, Policy
from solin.features.media_tree.operations import Receipt, Request, perform
from solin.features.media_tree.repository import TreeResult
from solin.features.media_tree.rows import TreeRows
from solin.features.media_tree.transfers import Transfer
from tests.support.qml import require_type
from tests.support.qt import owned
from tests.support.signals import wait_for_signal

REMOTE = Node(
    "video",
    "media",
    "Video",
    path="https://example.invalid/Test.mp4?q=3.zip",
    media_type="video",
    artwork="https://example.invalid/cover.jpg",
)
PENDING = replace(REMOTE, id="next", path="pending:next")


class TreeRefreshTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        self.owner = owned(self, QObject())
        self.requests: list[Request] = []
        self.assets = MediaAssetService(None)
        self.addCleanup(self.assets.close)
        self.store = MediaTree("profile", "meeting", Policy(), self.requests.append, self.owner, self.assets)
        self.addCleanup(self.store.shutdown)
        self.rows = require_type(self.store.property("rows"), TreeRows)
        self.roles = {bytes(name.data()).decode(): role for role, name in self.rows.roleNames().items()}
        self.store.transfer(REMOTE.path, Transfer("ready", 1.0, "offline.mp4"))
        self.store.load()
        self.respond(1, (PENDING, REMOTE))

    def respond(self, revision: int, nodes: tuple[Node, ...] = ()):
        (request,) = self.requests
        self.requests.clear()
        result = perform(request, lambda command: TreeResult(command, revision, command.nodes or nodes))
        self.store.completed(result)

    def test_framing_clamps_to_projection_and_flushes_the_last_input_before_retirement(self):
        slide = replace(REMOTE, media_type="image")
        self.store.refresh()
        self.respond(2, (slide,))
        self.store.adjustFraming(0, slide.id, 600, 800, 3, 1, 1)
        first = self.rows.drafts[slide.id]
        self.assertAlmostEqual(first.zoom, (16 / 9) / (600 / 800))
        self.assertAlmostEqual(first.norm_x, 0)
        self.assertAlmostEqual(first.norm_y, (first.zoom - 1) / 2)
        self.assertFalse(self.requests)
        self.store.refresh()
        self.assertTrue(self.store.canPresent)
        self.store.resetFraming(0, slide.id)
        self.store.freeze(True, retire=True)
        self.respond(3)
        self.assertTrue(self.store.saving)
        self.respond(4)
        self.assertFalse(self.store.saving)
        self.assertEqual(self.store.tree.by_id[slide.id].framing, ImageTransform())
        self.assertFalse(self.requests)

    def test_framing_moves_with_the_item_and_rolls_back_on_write_error(self):
        slide = replace(REMOTE, media_type="image")
        self.store.refresh()
        self.respond(2, (slide, PENDING))
        self.store.adjustFraming(0, slide.id, 160, 90, 2, 1, -1)
        self.store.move(slide.id, "", 1)
        self.respond(3)
        self.assertEqual(self.store.tree.nodes[1].framing, ImageTransform(2, 0.5, -0.5))
        self.store.resetFraming(1, slide.id)
        self.store.freeze(True)
        self.store.completed(Receipt(self.requests.pop(), error="storage"))
        self.assertFalse(self.rows.drafts)
        self.assertFalse(self.store.saving)
        frame = require_type(self.rows.data(self.rows.index(1), self.roles["framing"]), dict)
        self.assertEqual(frame["zoom"], 2)

    def test_bulk_removal_rejects_a_confirmation_from_an_earlier_revision(self):
        self.store.set_additional_media(1, {"": frozenset({REMOTE.id})})
        revision = require_type(self.store.property("additionalRevision"), int)
        self.assertEqual(self.store.additionalCount("", revision), 1)
        self.store.refresh()
        self.respond(2, (REMOTE, PENDING))
        self.assertFalse(self.store.additionalRevision)
        self.store.set_additional_media(2, {"": frozenset({REMOTE.id, PENDING.id})})
        self.store.removeAdditionalMedia("", revision)
        current = require_type(self.store.property("additionalRevision"), int)
        self.store.removeAdditionalMedia("missing", current)
        self.assertFalse(self.requests)
        self.assertEqual(self.store.additionalCount("", current), 2)

    def test_refresh_brackets_only_structural_moves_including_a_change_of_parent(self):
        before, after = [], []
        self.rows.reflowAboutToStart.connect(lambda: before.append(self.rows.snapshot()))
        self.rows.reflowFinished.connect(lambda: after.append(self.rows.snapshot()))
        group = Node("group", "section", "Group")
        refreshed = replace(PENDING, title="Title", path=REMOTE.path)
        self.store.refresh()
        self.respond(2, (group, refreshed, REMOTE))
        self.assertFalse(before)
        self.store.refresh()
        self.respond(3, (group, replace(refreshed, parent=group.id), REMOTE))
        self.assertEqual(before, [("group", "next", "video")])
        self.assertEqual(after, before)
        self.store.refresh()
        self.respond(4, (REMOTE, group, replace(refreshed, parent=group.id)))
        self.assertEqual(before[-1], ("group", "next", "video"))
        self.assertEqual(after[-1], ("video", "group", "next"))
        self.assertEqual(len(before), len(after))

    def test_sources_resolve_in_place_after_drag_without_resetting_or_scanning_urls(self):
        reset = QSignalSpy(self.rows.modelReset)
        entry = self.rows.index(1).data(self.roles["entry"])
        self.assertEqual(entry["format"], "MP4")
        self.assertEqual(entry["thumbnail"], self.assets.url(REMOTE.artwork, "image"))
        self.assertTrue(self.rows.index(0).data(self.roles["entry"])["thumbnail"].isEmpty())
        self.assertFalse(self.store.scanning)
        self.assertTrue(self.store.beginDrag("next"))
        self.store.refresh()
        self.store.refresh()
        self.assertFalse(self.requests)
        self.store.cancelDrag()
        self.respond(2, (replace(PENDING, path=REMOTE.path), REMOTE))
        self.assertEqual(reset.count(), 0)
        for row in range(2):
            self.assertEqual(self.rows.index(row).data(self.roles["transferInfo"])["state"], "ready")
        self.assertTrue(self.store.beginDrag(""))
        self.store.aim("video", 0.1, 0)
        changed = QSignalSpy(self.rows.dataChanged)
        self.store.transfer(REMOTE.path, Transfer("downloading", 0.4, ""))
        self.assertEqual([changed.at(i)[0].row() for i in range(changed.count())], [0, 2])
        self.store.cancelDrag()
        self.assertEqual(self.rows.index(1).data(self.roles["transferInfo"])["progress"], 0.4)

    def test_invalidations_during_write_and_reload_use_latest_revision(self):
        self.store.saveName(REMOTE.id, "media", "", "Custom", "")
        self.store.refresh()
        self.respond(2)
        self.assertEqual(self.requests[0].revision, 2)
        self.assertIsNone(self.requests[0].edit)
        self.store.refresh()
        self.respond(3, (replace(REMOTE, title="Custom"),))
        self.assertEqual(self.requests[0].revision, 3)
        self.respond(4, (replace(REMOTE, title="Updated"),))
        self.assertTrue(self.store.ready)
        self.assertEqual(self.rows.index(0).data(), "Updated")

    def test_conflicting_drop_releases_gap_and_issues_only_one_read(self):
        self.store.beginDrag("next")
        self.store.aim("video", 0.9, 0)
        self.store.refresh()
        self.store.drop()
        self.store.completed(Receipt(self.requests.pop(), error="conflict"))
        self.assertIsNone(self.rows.drag)
        self.assertEqual(self.requests[0].displayed, ("next", "video"))
        self.respond(2, (REMOTE,))
        self.assertEqual(self.rows.snapshot(), ("video",))

    def test_restoration_during_a_file_check_never_publishes_stale_missing_paths(self):
        image = Path(self.enterContext(tempfile.TemporaryDirectory())) / "picture.jpg"
        observed = Event()
        revision = scanner.revision

        def inspect(path):
            result = revision(path)
            observed.set()
            return result

        reports = []
        self.store.filesChecked.connect(reports.append)
        with patch.object(scanner, "revision", side_effect=inspect):
            self.store.refresh()
            self.respond(2, (replace(REMOTE, path=str(image), media_type="image"),))
            # Hold queued delivery until the original check has observed the missing file.
            self.assertTrue(observed.wait(5))
            image.write_bytes(b"recovered")
            self.store.invalidate_files()
            while self.store.scanning:
                wait_for_signal(self.store.scanChanged)
        self.assertEqual(reports, [set()])
        self.assertFalse(self.rows.missing)

    def test_external_drop_holds_refresh_until_import_is_saved(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        image = folder / "source.png"
        pixels = QImage(4, 4, QImage.Format.Format_RGB32)
        pixels.fill(0)
        self.assertTrue(pixels.save(str(image)))
        self.store.beginDrag("")
        self.store.aim("video", 0.9, 0)
        self.store.refresh()
        self.assertTrue(self.store.addFiles([QUrl.fromLocalFile(str(image))], "", ""))
        self.assertFalse(self.requests)
        wait_for_signal(self.store.stateChanged)
        self.assertIsNotNone(self.requests[0].edit)
        self.respond(2)
        self.assertEqual(self.requests[0].revision, 2)
        self.respond(3, self.store.tree.nodes)
        self.assertEqual(self.store.tree.paths, (str(image),))
