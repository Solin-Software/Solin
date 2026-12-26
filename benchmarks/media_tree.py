"""Time tree model publication and drag notifications, excluding rendering and I/O."""

import argparse
import math
from statistics import median
from time import perf_counter_ns

import psutil
from PySide6.QtCore import QCoreApplication, QObject

from solin.core.media.assets.service import MediaAssetService
from solin.features.media_tree.domain import Node, Tree
from solin.features.media_tree.operations import Change, Request, perform
from solin.features.media_tree.repository import TreeCommand, TreeResult
from solin.features.media_tree.rows import TreeRows


def in_memory(command: TreeCommand) -> TreeResult:
    assert command.nodes
    return TreeResult(command, command.revision + 1, command.nodes)


def measure(size: int, runs: int, *, branch: bool) -> None:
    process = psutil.Process()
    baseline = process.memory_info().rss
    parent = QObject()
    rows = TreeRows(Tree(), parent, MediaAssetService(None))
    group = "A" if branch else ""
    nodes = tuple(
        Node(str(i), "media", str(i), parent=group, path=f"{i}.wav", media_type="audio") for i in range(size)
    )
    if branch:
        nodes = (Node(group, "section", "A"), *nodes, Node("B", "section", "B"))
    initial = perform(Request("local", "bench", 0, Tree(), (), lambda tree: Change(nodes)), in_memory)
    assert initial.tree and initial.rows
    rows.publish(initial.tree, initial.rows)
    samples: dict[str, list[float]] = {"begin": [], "preview": [], "prepare": [], "publish": []}
    for i in range(runs + 1):
        source = group or "0"
        sibling = "B" if branch else (str(size - 1) if i % 2 == 0 else "1")
        start = perf_counter_ns()
        rows.begin(source)
        started = perf_counter_ns()
        drag = rows.drag
        assert drag
        rows.place(drag.locate(sibling, 0.9 if i % 2 == 0 else 0.1, 0))
        aimed = perf_counter_ns()
        assert drag.target
        slot = drag.target.slot
        request = Request(
            "local",
            "bench",
            i + 1,
            rows.tree,
            rows.snapshot(),
            lambda tree, key=source, dest=slot: Change(tree.move(key, dest), key),
        )
        receipt = perform(request, in_memory)
        assert receipt.tree and receipt.rows
        prepared = perf_counter_ns()
        rows.publish(receipt.tree, receipt.rows)
        end = perf_counter_ns()
        assert rows.position(source) == slot.index
        if i:
            for metric, duration in zip(
                samples, (started - start, aimed - started, prepared - aimed, end - prepared), strict=True
            ):
                samples[metric].append(duration / 1e6)
    print(
        f"{size} media ({'section' if branch else 'single item'}), {runs} runs after warmup, RSS {baseline / 2**20:.1f} -> {process.memory_info().rss / 2**20:.1f} MiB"
    )
    for label, values in samples.items():
        print(
            f"{label}: P50 {median(values):.3f} ms, P95 {sorted(values)[math.ceil(0.95 * runs) - 1]:.3f} ms"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=30)
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("Runs must be positive")
    app = QCoreApplication([])
    for size in (1000, 10000):
        measure(size, args.runs, branch=False)
        measure(size, args.runs, branch=True)
