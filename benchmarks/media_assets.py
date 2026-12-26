"""Measure static artwork delivery after cold extraction, disk reopen and memory reuse."""

import argparse
from math import ceil
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

import psutil
from PySide6.QtCore import QCoreApplication

from solin.core.media.assets.service import MediaAssetService
from solin.core.media.probe import read_artwork


def measure(source: Path, kind: str, runs: int) -> None:
    process = psutil.Process()
    baseline = process.memory_info().rss
    samples: dict[str, list[float]] = {"cold": [], "disk": [], "memory": []}
    with (
        TemporaryDirectory() as temp,
        patch("solin.core.media.assets.service.read_artwork", wraps=read_artwork) as reads,
    ):
        for i in range(runs + 1):
            root = Path(temp) / str(i)
            service = MediaAssetService(root)
            try:
                for stage, durations in samples.items():
                    if stage == "disk":
                        service.close()
                        service = MediaAssetService(root)
                    url = service.url(str(source), kind)
                    start = perf_counter()
                    result = service.request(url, 192).result(timeout=20)
                    elapsed = (perf_counter() - start) * 1000
                    if result.isNull():
                        raise RuntimeError("The supplied file has no usable artwork")
                    if i:
                        durations.append(elapsed)
            finally:
                service.close()
        print(f"{runs} rounds after warmup, {reads.call_count} source reads including warmup")
    for stage, timings in samples.items():
        print(f"{stage} P50 {median(timings):.2f} ms, P95 {sorted(timings)[ceil(0.95 * runs) - 1]:.2f} ms")
    print(f"Process RSS {baseline / 2**20:.1f} -> {process.memory_info().rss / 2**20:.1f} MiB")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--kind", choices=("audio", "video", "image"), default="video")
    parser.add_argument("--runs", type=int, default=30)
    args = parser.parse_args()
    if not args.source.is_file() or args.runs < 1:
        parser.error("Supply a local file with artwork and a positive run count")
    app = QCoreApplication([])
    measure(args.source.absolute(), args.kind, args.runs)
