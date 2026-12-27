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
from solin.features.profiles.session import ProfileSession
from tests.support.bible import catalog_reply, recording
from tests.support.playback import simulate_playback
from tests.support.qml import qml, require_type
from tests.support.signals import wait_until
from tests.support.window_case import ShellCase

_runs = 20


class BiblePicker(ShellCase):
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
        for metric, values in samples.items():
            p95 = sorted(values)[math.ceil(len(values) * 0.95) - 1]
            print(f"{metric}, n={len(values)} P50={statistics.median(values):.2f} P95={p95:.2f} ms")
        print(
            f"RSS after warmup/end (MiB): {memory[1]:.1f} / {memory[-1]:.1f}, sampled peak {max(memory):.1f}"
        )
        print(f"Catalog: {dict(self.counts)}, chapter reads: {self.read.call_count}")
        self.assertEqual(self.read.call_count, 2 * _runs)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=_runs)
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("Runs must be positive")
    _runs = args.runs
    unittest.main(argv=[parser.prog])
