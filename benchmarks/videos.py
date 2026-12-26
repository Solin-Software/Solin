"""Measure the visible video picker with a local catalog of realistic size, excluding the network."""

import argparse
import gzip
import json
import math
import statistics
import unittest
from collections.abc import Callable
from io import BytesIO
from itertools import pairwise
from time import perf_counter
from unittest.mock import patch

import psutil
from PySide6.QtCore import QSize, Qt, QTimer, SignalInstance
from PySide6.QtGui import QColor, QImage

from solin.core.jw import transport
from solin.features.profiles.session import ProfileSession
from tests.support.jw_videos import CDN, category, media
from tests.support.playback import simulate_playback
from tests.support.qml import qml, require_type
from tests.support.signals import wait_until
from tests.support.window_case import ShellCase

_SECTIONS = 14
_VIDEOS = 270  # Per section, close to the published catalog of about 4,100
_PADDING = [f"L{n}" for n in range(560)]  # Unused fields account for most of the published bytes
_runs = 20


def _replies() -> dict[str, bytes]:
    def item(number: int) -> dict:
        images = {
            shape: dict.fromkeys(("sm", "lg"), f"{CDN}{number}-{shape}.jpg") for shape in ("wss", "sqr")
        }
        return media(number, f"Vídeo número {number}", images=images, availableLanguages=_PADDING)

    names = [f"Section{n}" for n in range(_SECTIONS)]
    # Interleave dates, so every arriving section inserts rows throughout the list.
    found = {name: [item(n * _SECTIONS + i) for n in range(_VIDEOS)] for i, name in enumerate(names)}
    newest = [item(n) for n in range(_SECTIONS * _VIDEOS - 60, _SECTIONS * _VIDEOS)]
    replies = {name: category(name, items) for name, items in found.items()}
    replies["LatestVideos"] = category("LatestVideos", newest)
    replies["VideoOnDemand"] = category("VideoOnDemand", children=[(name, name) for name in names])
    return {key: gzip.compress(json.dumps(reply).encode(), 6) for key, reply in replies.items()}


def _summary(values: list[float]) -> str:
    p95 = sorted(values)[math.ceil(0.95 * len(values)) - 1]
    return f"n={len(values)} P50={statistics.median(values):.1f} P95={p95:.1f} max={max(values):.1f} ms"


class VideoPicker(ShellCase):
    def setUp(self) -> None:
        simulate_playback(self)
        replies = _replies()
        picture = QImage(320, 180, QImage.Format.Format_RGB32)
        picture.fill(QColor("steelblue"))

        def reply(url: str, **_: object) -> BytesIO:
            if payload := replies.get(url.partition("?")[0].rsplit("/", 1)[1]):
                return BytesIO(payload)
            raise OSError("offline")

        self.enterContext(patch.object(transport, "open_resource", side_effect=reply))
        self.enterContext(
            patch("solin.core.media.assets.service.fetch_picture", side_effect=lambda *_: picture.copy())
        )
        super().setUp()

    def frame(self, start: float) -> float:
        """Milliseconds until the window presents its next frame."""
        self.window.update()
        self.assertTrue(wait_until(self.window.frameSwapped, None))
        return (perf_counter() - start) * 1000

    def until(self, changed: SignalInstance, ready: Callable[[], bool]) -> None:
        self.assertTrue(wait_until(changed, ready, timeout_ms=30000))

    def test_picker(self) -> None:
        self.activate_window()
        self.resize_window(self.window, QSize(1280, 800))
        session = require_type(self.workspace.property("session"), ProfileSession)
        settings, picker = session.settings, qml(session.property("videoPicker"))
        playlists = qml(session.property("playlists"))
        playlists.create("Videos", ())
        self.until(playlists.opened, lambda: playlists.current is not None)
        tree = playlists.current
        self.until(tree.stateChanged, lambda: tree.ready)
        qml(session.property("ingest")).videos(tree)
        self.until(picker.changed, lambda: picker.count and not picker.refreshing)

        process = psutil.Process()
        samples: dict[str, list[float]] = {
            f"{stage}, {metric}": []
            for stage in ("download", "saved")
            for metric in ("first rows", "complete", "GUI timer gaps", "worst gap per run")
        }
        samples["search, next frame"] = []
        memory: list[float] = []
        ticks: list[float] = []
        timer = QTimer(timerType=Qt.TimerType.PreciseTimer)
        timer.timeout.connect(lambda: ticks.append(perf_counter()))
        for i in range(_runs + 1):  # The first round warms up
            # A language never opened downloads everything. Returning to it only reads the database.
            for stage, language in (("download", f"X{i}"), ("saved", "Y"), ("saved", f"X{i}")):
                if language == "Y":
                    settings.setMediaLanguage(language)
                    self.until(picker.changed, lambda: picker.count and not picker.refreshing)
                    continue
                self.frame(0)
                ticks.clear()
                timer.start(2)
                start = perf_counter()
                ticks.append(start)
                settings.setMediaLanguage(language)
                self.until(picker.changed, lambda: picker.count)
                first = self.frame(start)
                if picker.refreshing:
                    self.until(picker.changed, lambda: not picker.refreshing)
                complete = self.frame(start)
                timer.stop()
                self.assertEqual(picker.count, _SECTIONS * _VIDEOS)
                if i:
                    samples[f"{stage}, first rows"].append(first)
                    samples[f"{stage}, complete"].append(complete)
                    gaps = [(b - a) * 1000 for a, b in pairwise(ticks)]
                    samples[f"{stage}, GUI timer gaps"] += gaps
                    samples[f"{stage}, worst gap per run"].append(max(gaps))
            for query in ("numero 12", "numero", ""):
                start = perf_counter()
                picker.setQuery(query)
                elapsed = self.frame(start)
                if i:
                    samples["search, next frame"].append(elapsed)
            memory.append(process.memory_info().rss / 2**20)
        print(f"\n{_SECTIONS * _VIDEOS} videos in {_SECTIONS} sections, {_runs} runs after warmup")
        for label, values in samples.items():
            print(f"{label}: {_summary(values)}")
        print(f"RSS after warmup/end (MiB): {memory[0]:.1f} / {memory[-1]:.1f}, peak {max(memory):.1f}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=_runs)
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("Runs must be positive")
    _runs = args.runs
    unittest.main(argv=[parser.prog])
