"""Measure hidden windows through Meetings readiness and repeated session replacements."""

import argparse
import math
import sqlite3
import statistics
import sys
import tempfile
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from time import perf_counter_ns

import psutil
from PySide6.QtCore import QEvent

from solin.features.automations.model import Automation, Binding, Rule
from solin.features.profiles.model import Changes, Options, ProfileData
from solin.features.profiles.repository import ProfileRepository
from solin.features.profiles.session import ProfileSession
from solin.features.profiles.worker import StorageWorker
from tests.support.window_case import WindowTestCase


def report(label: str, samples: list[float], rss: list[float]) -> None:
    warmup, *runs = samples
    p95 = sorted(runs)[math.ceil(0.95 * len(runs)) - 1]
    print(
        f"{label}, n={len(runs)}, ms: warmup={warmup:.2f} "
        f"P50={statistics.median(runs):.2f} P95={p95:.2f} max={max(runs):.2f} "
        f"RSS after warmup/end (MiB): {rss[0]:.1f} / {rss[-1]:.1f}"
    )


def measure(database: Path, runs: int) -> None:
    process = psutil.Process()
    with closing(ProfileRepository(database)) as store:
        first = store.create("One")
    case = WindowTestCase()
    print(sys.platform, case.app.platformName())
    second = ""
    for mode in ("startup", "switch"):
        samples: list[float] = []
        memory: list[float] = []
        if mode == "switch":
            case.create_window(database=database)
            case.profiles.leave()
            case.wait_for_profiles()
            case.profiles.create("Two", {})
            case.wait_for_profiles()
            second = case.profiles.property("activeId")
        try:
            for index in range(runs + 1):
                start = perf_counter_ns()
                if mode == "startup":
                    case.create_window(database=database)
                else:
                    target = first if index % 2 == 0 else second
                    case.profiles.activate(target)
                    case.wait_for_profiles()
                    case.assertEqual(case.profiles.property("activeId"), target)
                case.open_section("meetings")
                samples.append((perf_counter_ns() - start) / 1_000_000)
                case.assertTrue(
                    any(item.property("monday") is not None for item in case.visual_items(case.workspace))
                )
                case.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                case.assertEqual(len(case.engine.findChildren(ProfileSession)), 1)
                (worker,) = case.engine.findChildren(StorageWorker)
                case.assertTrue(worker.isRunning())
                if mode == "startup":
                    case.doCleanups()
                memory.append(process.memory_info().rss / 1048576)
        finally:
            case.doCleanups()
        report(mode, samples, memory)


def measure_storage(database: Path, runs: int) -> None:
    """Time repository calls including validation and commit, outside the GUI and worker queues."""
    process = psutil.Process()
    print(f"SQLite {sqlite3.sqlite_version}")
    with closing(ProfileRepository(database)) as store:
        for count in (0, 100):
            rules = tuple(
                Rule(str(i), "media_started", ("Ctrl+", "Alt+", "Shift+")[i // 35] + f"F{i % 35 + 1}", True)
                for i in range(count)
            )
            data = ProfileData(
                Options(language="pt_BR", volume=0.4),
                automation=Automation(
                    (Binding("mute", "media.mute", "F8"), Binding("next", "media.next", "gamepad:button:1")),
                    rules,
                ),
            )
            key = store.create(f"Rules {count}", data)
            other = replace(data, options=replace(data.options, volume=0.6))
            for mode in ("load", "volume"):
                samples: list[float] = []
                memory: list[float] = []
                for _ in range(runs + 1):
                    changes = Changes(data, other)
                    loaded = None
                    start = perf_counter_ns()
                    if mode == "load":
                        loaded = store.load(key)
                    else:
                        store.update(key, changes)
                    samples.append((perf_counter_ns() - start) / 1_000_000)
                    if loaded is not None:
                        assert loaded == data
                    else:
                        data, other = other, data
                    memory.append(process.memory_info().rss / 1048576)
                assert store.load(key) == data
                report(f"{mode} ({count} rules)", samples, memory)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=30)
    parser.add_argument(
        "--storage", action="store_true", help="Measure repository load and volume commits only"
    )
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("Runs must be positive")
    WindowTestCase.setUpClass()
    try:
        with tempfile.TemporaryDirectory() as directory:
            run = measure_storage if args.storage else measure
            run(Path(directory) / "solin.sqlite3", args.runs)
    finally:
        WindowTestCase.doClassCleanups()


if __name__ == "__main__":
    main()
