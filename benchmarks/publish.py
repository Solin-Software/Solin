"""Measure immutable playback queue publication in a hidden workspace."""

import argparse
import math
import statistics
import sys
import unittest
from time import perf_counter_ns

import psutil
from PySide6.QtQuick import QQuickWindow

from solin.features.playback.presenter import Playback
from solin.features.playback.queue import Track
from tests.support.playback import simulate_playback
from tests.support.qml import require_type
from tests.support.signals import wait_for_signal
from tests.support.window_case import ShellCase


class Publication(ShellCase):
    def __init__(self, size: int, samples: list[tuple[float, float]]) -> None:
        super().__init__("measure")
        self.size = size
        self.samples = samples

    def setUp(self) -> None:
        simulate_playback(self)
        super().setUp()

    def measure(self) -> None:
        player = require_type(self.engine.findChild(Playback), Playback)
        payload = (Track(str(i), f"{i}.wav", f"Track {i}", 10000, "audio") for i in range(self.size))
        start = perf_counter_ns()
        player.request(payload, str(self.size // 2))
        submitted = (perf_counter_ns() - start) / 1_000_000
        wait_for_signal(player.trackChanged)
        elapsed = (perf_counter_ns() - start) / 1_000_000
        self.assertEqual(player.count, self.size)
        self.samples.append((submitted, elapsed))
        self.app.processEvents()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=20)
    parser.add_argument("--sizes", nargs="+", type=int, default=[10, 1000])
    args = parser.parse_args()
    if args.runs < 1 or min(args.sizes) < 1:
        parser.error("Sizes and repetitions must be positive")
    results: dict[int, list[tuple[float, float]]] = {size: [] for size in args.sizes}
    suite = unittest.TestSuite()
    for run in range(args.runs + 1):
        for size in reversed(results) if run % 2 else results:
            suite.addTest(Publication(size, results[size]))
    process = psutil.Process()
    initial = process.memory_info().rss
    if not unittest.TextTestRunner().run(suite).wasSuccessful():
        return 1
    final = process.memory_info().rss
    print(sys.platform, Publication.app.platformName(), QQuickWindow.sceneGraphBackend())
    print(f"Process RSS before/after suite (MiB): {initial / 2**20:.1f} / {final / 2**20:.1f}")
    for size, samples in results.items():
        for name, series in zip(("submit", "published"), zip(*samples, strict=True), strict=True):
            warmup, *values = series
            p95 = sorted(values)[math.ceil(0.95 * len(values)) - 1]
            print(
                f"{size} tracks, {name}, n={len(values)}, ms: warmup={warmup:.2f} "
                f"P50={statistics.median(values):.2f} P95={p95:.2f} max={max(values):.2f}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
