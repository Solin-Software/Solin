"""Measure the Bible picker with synthetic recordings and an installed, warm text chapter."""

import argparse
import json
import math
import statistics
import unittest
from collections import Counter, defaultdict
from time import perf_counter
from unittest.mock import patch

import psutil
from PySide6.QtCore import QObject, QSize

from solin.core.jw import languages, publication_links
from solin.features.bible import epub
from solin.features.bible.epub_text import Verse
from solin.features.playback.presenter import Playback
from solin.features.profiles.session import ProfileSession
from tests.support.bible import catalog_reply, recording
from tests.support.playback import Transport, simulate_playback
from tests.support.qml import qml, require_type
from tests.support.signals import wait_until
from tests.support.window_case import ShellCase

_runs = 20


class BibleWindow(ShellCase):
    def frame(self, start: float) -> float:
        self.window.update()
        self.assertTrue(wait_until(self.window.frameSwapped, None))
        return (perf_counter() - start) * 1000

    def popup(self, name: str):
        dialog = qml(require_type(self.window.findChild(QObject, name), QObject))
        if dialog.property("visible"):
            self.assertTrue(wait_until(dialog.opened, lambda: dialog.property("opened")))
            return dialog
        return None

    @staticmethod
    def report(samples: dict[str, list[float]], memory: list[float]) -> None:
        for metric, values in samples.items():
            p95 = sorted(values)[math.ceil(len(values) * 0.95) - 1]
            print(f"{metric}, n={len(values)} P50={statistics.median(values):.2f} P95={p95:.2f} ms")
        print(
            f"RSS after warmup/end (MiB): {memory[0]:.1f} / {memory[-1]:.1f}, sampled peak {max(memory):.1f}"
        )


class BiblePicker(BibleWindow):
    def setUp(self):
        simulate_playback(self)
        self.counts = Counter()
        self.enterContext(patch.object(languages, "load", return_value=languages.Catalog([], frozenset())))
        self.enterContext(patch.object(publication_links, "catalog", side_effect=self.reply))
        self.enterContext(patch.object(epub, "installed", return_value=True))
        text = {v: f"Verse {v} " * 16 for v in range(1, 177)}
        self.read = self.enterContext(patch.object(epub, "read_chapter", return_value=text))
        super().setUp()

    def reply(self, params: dict) -> dict:
        data = catalog_reply(params, books=66, chapters=50, verses=32)
        if params["booknum"]:
            data["files"][params["langwritten"]]["MP3"][2] = recording(params["booknum"], 3, 176)
        encoded = json.dumps(data).encode()
        self.counts.update(requests=1, bytes=len(encoded))
        return json.loads(encoded)

    def test_picker(self):
        self.activate_window()
        self.resize_window(self.window, QSize(1280, 800))
        session = require_type(self.workspace.property("session"), ProfileSession)
        picker = qml(session.property("biblePicker"))
        ingest = qml(session.property("ingest"))
        playlists = qml(session.property("playlists"))
        playlists.create("Readings", ())
        self.assertTrue(wait_until(playlists.opened, lambda: playlists.current is not None))
        tree = playlists.current
        self.assertTrue(wait_until(tree.stateChanged, lambda: tree.ready))

        process = psutil.Process()
        samples: dict[str, list[float]] = defaultdict(list)
        memory = []
        for i in range(_runs + 1):
            session.settings.setMediaLanguage(f"X{i}")
            for stage in ("cold", "saved"):
                before = self.counts.copy()
                elapsed = {}
                start = perf_counter()
                ingest.bible(tree)
                self.assertIsNotNone(self.popup("biblePicker"))
                self.assertTrue(wait_until(picker.changed, lambda: len(picker.books) == 66))
                elapsed["books"] = self.frame(start)
                start = perf_counter()
                picker.selectBook(43)
                self.assertTrue(wait_until(picker.changed, lambda: len(picker.chapters) == 50))
                elapsed["chapters"] = self.frame(start)
                start = perf_counter()
                picker.selectChapter(3)
                elapsed["grid on GUI"] = (perf_counter() - start) * 1000
                for verse in (16, 18, 20, 22):
                    click = perf_counter()
                    picker.selectVerse(verse)
                    if i:
                        samples[f"{stage}, verse on GUI"].append((perf_counter() - click) * 1000)
                self.assertTrue(wait_until(picker.changed, lambda: bool(picker.preview)))
                elapsed["preview"] = self.frame(start)
                self.assertEqual(self.counts["requests"] - before["requests"], 2 if stage == "cold" else 0)
                add = next(
                    item
                    for item in self.visual_items(self.window.contentItem())
                    if item.objectName() == "addBibleAudio"
                )
                expected = len(tree.tree.nodes) + 2
                start = perf_counter()
                qml(add).click()
                if position := self.popup("destinationPosition"):
                    start = perf_counter()
                    position.accept()
                self.assertTrue(
                    wait_until(
                        tree.stateChanged, lambda count=expected: len(tree.tree.nodes) == count and tree.ready
                    )
                )
                elapsed["saved batch"] = self.frame(start)
                self.assertTrue(wait_until(picker.changed, lambda: not picker.books))
                memory.append(process.memory_info().rss / 2**20)
                if i:
                    for metric, value in elapsed.items():
                        samples[f"{stage}, {metric}"].append(value)
            if i == 0:
                self.counts.clear()
                self.read.reset_mock()
        self.report(samples, memory)
        print(f"Catalog: {dict(self.counts)}, chapter reads: {self.read.call_count}")
        self.assertEqual(self.read.call_count, 2 * _runs)


class Projection(BibleWindow):
    """Time the tab through Qt display, transport submission and a durable playlist batch."""

    def setUp(self):
        simulate_playback(self)
        self.enterContext(patch.object(languages, "load", return_value=languages.Catalog([], frozenset())))
        self.enterContext(patch.object(epub, "installed", return_value=True))
        books = tuple(epub.TextBook(n, f"Book {n}", tuple(range(1, 51))) for n in range(1, 67))
        verses = tuple(Verse(n, (f"A short reading for verse {n}.",)) for n in range(1, 177))
        self.enterContext(patch.object(epub, "books", return_value=books))
        self.enterContext(patch.object(epub, "read_verses", return_value=verses))
        super().setUp()

    def wait_for_navigation(self) -> None:
        workspace = self.workspace
        self.assertTrue(
            wait_until(
                qml(workspace).navigationBlockedChanged, lambda: not workspace.property("navigationBlocked")
            )
        )

    def test_projection(self):
        self.activate_window()
        self.resize_window(self.window, QSize(1280, 800))
        session = require_type(self.workspace.property("session"), ProfileSession)
        tab = qml(session.property("bibleProjection"))
        player = require_type(session.player, Playback)
        engine = require_type(player.engine, Transport)
        playlists = qml(session.property("playlists"))
        process = psutil.Process()
        memory = []
        samples: dict[str, list[float]] = defaultdict(list)
        start = perf_counter()
        self.open_section("book")
        self.assertTrue(wait_until(tab.changed, lambda: tab.textState == "ready"))
        print(f"First opening {self.frame(start):.2f} ms")
        tab.selectBook(43)
        tab.selectChapter(3)
        self.assertTrue(wait_until(tab.changed, lambda: len(tab.verses) == 176))
        tab.setSeparate(True)
        preview = next(
            item for item in self.visual_items(self.workspace) if item.objectName() == "biblePagePreview"
        )
        for i in range(_runs + 1):
            if i:
                # Creation opens the playlist before saved. The stack blocks navigation during the push.
                self.wait_for_navigation()
                self.open_section("book")
            self.wait_for_navigation()
            self.assertTrue(wait_until(preview.visibleChanged, preview.isVisible))
            tab.clearSelection()
            # Present the cleared Bible view before measuring the next selection.
            self.window.update()
            self.assertTrue(wait_until(self.window.frameSwapped, None))
            self.assertTrue(preview.isVisible())
            elapsed = {}
            start = perf_counter()
            tab.selectVerse(1)
            tab.selectVerse(3)
            elapsed["selection on GUI"] = (perf_counter() - start) * 1000
            self.assertTrue(wait_until(tab.changed, lambda: tab.ready))
            elapsed["selection to preview"] = self.frame(start)
            start = perf_counter()
            tab.setTheme("night" if i % 2 == 0 else "reading")
            self.assertTrue(wait_until(tab.changed, lambda: tab.ready))
            elapsed["theme to preview"] = self.frame(start)
            start = perf_counter()
            tab.setPage(2)
            self.assertTrue(wait_until(tab.changed, lambda: tab.page == 2 and tab.ready))
            elapsed["page to preview"] = self.frame(start)
            start = perf_counter()
            tab.project()
            elapsed["project on GUI"] = (perf_counter() - start) * 1000
            self.assertTrue(wait_until(engine.frameSubmitted, None))
            elapsed["first simulated frame"] = (perf_counter() - start) * 1000
            self.assertEqual((player.count, player.index), (3, 1))
            player.stop()
            memory.append(process.memory_info().rss / 2**20)
            tab.add(False)
            dialog = self.popup("destinationDialog")
            assert dialog is not None
            if not dialog.property("creating"):
                qml(require_type(self.window.findChild(QObject, "newDestination"), QObject)).click()
            name = require_type(self.window.findChild(QObject, "destinationName"), QObject)
            name.setProperty("text", f"Passage {i}")
            start = perf_counter()
            dialog.accept()
            self.assertTrue(wait_until(playlists.saved, None, timeout_ms=15000))
            elapsed["saved batch"] = self.frame(start)
            self.assertEqual(len(playlists.items), i + 1)
            if i:
                for metric, value in elapsed.items():
                    samples[metric].append(value)
        self.report(samples, memory)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=_runs)
    parser.add_argument(
        "--projection", action="store_true", help="Measure the projection tab and three-page delivery"
    )
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("Runs must be positive")
    _runs = args.runs
    unittest.main(argv=[parser.prog, "Projection" if args.projection else "BiblePicker"])
