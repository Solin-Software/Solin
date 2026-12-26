"""Measure uploads into a visible receive page over loopback, with the sender in another process."""

import argparse
import math
import os
import statistics
import subprocess
import sys
import threading
import unittest
from collections.abc import Callable, Iterator
from http.client import HTTPConnection
from pathlib import Path
from time import perf_counter, sleep

import psutil
from PySide6.QtCore import QEventLoop, QSize, Qt, QTimer

from solin.features.profiles.session import ProfileSession
from solin.features.receive.presenter import Receive
from tests.support.playback import simulate_playback
from tests.support.qml import require_type
from tests.support.receive import Device, network, png
from tests.support.signals import wait_until
from tests.support.window_case import ShellCase

_CHUNK = bytes(256 * 1024)
_VIDEO = Path("tests/fixtures/media_extract/video.mp4")


class Receiver(ShellCase):
    """Print the address, then answer each input line with the item count and the worst GUI timer gap."""

    def test_receive(self) -> None:
        simulate_playback(self)
        self.enterContext(network("127.0.0.1"))
        self.activate_window()
        self.resize_window(self.window, QSize(1280, 800))
        self.open_section("receive")
        session = require_type(self.workspace.property("session"), ProfileSession)
        receive = require_type(session.receive, Receive)
        receive.start()
        self.assertTrue(wait_until(receive.changed, lambda: receive.state == "receiving"))

        last, worst = perf_counter(), 0.0
        loop = QEventLoop()

        def tick() -> None:
            nonlocal last, worst
            now = perf_counter()
            last, worst = now, max(worst, now - last)
            if not reader.is_alive():
                loop.quit()

        def answer() -> None:
            nonlocal worst
            for _ in sys.stdin:
                print("REPLY", len(receive._rows.items), worst * 1000, flush=True)
                worst = 0.0

        reader = threading.Thread(target=answer, daemon=True)
        reader.start()
        timer = QTimer(timerType=Qt.TimerType.PreciseTimer)
        timer.timeout.connect(tick)
        timer.start(2)
        print("REPLY", receive.address, os.getpid(), flush=True)
        loop.exec()


class Process:
    """Run a receiver and sample its resident memory."""

    def __init__(self, command: list[str]) -> None:
        self.child = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True
        )
        # A virtual environment on Windows starts the interpreter through a launcher with its own id.
        self.address, pid = self.reply()
        self.memory = psutil.Process(int(pid)).memory_info
        self.peak = 0
        self.closed = threading.Event()
        threading.Thread(target=self.sample, daemon=True).start()

    def reply(self) -> list[str]:
        assert self.child.stdout
        for line in self.child.stdout:
            if line.startswith("REPLY "):
                return line.split()[1:]
        raise RuntimeError("The receiver ended")

    def status(self) -> tuple[int, float]:
        assert self.child.stdin
        self.child.stdin.write("\n")
        self.child.stdin.flush()
        count, gap = self.reply()
        return int(count), float(gap)

    def sample(self) -> None:
        while not self.closed.wait(0.005):
            try:
                self.peak = max(self.peak, self.memory().rss)
            except psutil.NoSuchProcess:
                return

    def close(self) -> None:
        self.closed.set()
        assert self.child.stdin
        self.child.stdin.close()
        self.child.wait(30)


def video(size: int) -> Iterator[bytes]:
    """A playable clip followed by a free box, which players skip."""
    clip = _VIDEO.read_bytes()
    padding = size - len(clip)
    yield clip + padding.to_bytes(4) + b"free"
    left = padding - 8
    while left:
        part = _CHUNK[:left]
        yield part
        left -= len(part)


def put(device: Device, name: str, size: int, body: Iterator[bytes]) -> None:
    key = device.offer(name, size)["id"]
    connection = HTTPConnection(device.host, device.port, timeout=120)
    headers = {"Origin": device.origin, "Content-Length": str(size)}
    connection.request("PUT", f"{device.root}uploads/{key}", body, headers)
    if (status := connection.getresponse().status) != 201:
        raise RuntimeError(f"Upload failed: {status}")
    connection.close()


def measure(process: Process, send: Callable[[], None], arrived: int) -> tuple[float, float, float]:
    """Seconds sending, then worst GUI gap and memory growth until the new cards have settled."""
    expected = process.status()[0] + arrived
    baseline = process.peak = process.memory().rss
    start = perf_counter()
    send()
    elapsed = perf_counter() - start
    gap, deadline = 0.0, perf_counter() + 60
    while (status := process.status())[0] < expected:
        if perf_counter() > deadline:
            raise RuntimeError("Files did not arrive")
        gap = max(gap, status[1])
        sleep(0.05)
    sleep(0.5)  # Artwork loads after the card appears
    return elapsed, max(gap, status[1], process.status()[1]), (process.peak - baseline) / 2**20


def _summary(values: list[float]) -> str:
    p95 = sorted(values)[math.ceil(0.95 * len(values)) - 1]
    return f"P50={statistics.median(values):.1f} P95={p95:.1f} max={max(values):.1f}"


def main(size: int, files: int, runs: int) -> None:
    process = Process([sys.executable, "-m", "benchmarks.receive", "--serve"])
    try:
        device = Device(process.address)

        def large(number: int) -> None:
            # A different length changes the content digest, so no run reuses an earlier file.
            put(device, f"{number}.mp4", size + number, video(size + number))

        def small(number: int) -> None:
            for index in range(files):
                data = png(0xFF000000 + number * files + index) + bytes(3 * 2**20)
                put(device, f"{number}-{index}.png", len(data), iter((data,)))

        for label, send, total, arrived in (
            (f"One file of {size / 2**20:.0f} MiB", large, size, 1),
            (f"{files} files of 3 MiB", small, files * 3 * 2**20, files),
        ):
            measure(process, lambda send=send: send(0), arrived)
            results = [
                measure(process, lambda send=send, run=run: send(run), arrived) for run in range(1, runs + 1)
            ]
            seconds, gaps, memory = map(list, zip(*results, strict=True))
            print(f"{label}, {runs} runs after warmup")
            print(f"  MiB/s: {_summary([total / 2**20 / value for value in seconds])}")
            print(f"  worst GUI timer gap per run (ms): {_summary(gaps)}")
            print(f"  RSS growth at peak (MiB): {_summary(memory)}")
    finally:
        process.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--size", type=int, default=256, help="Large file size in MiB")
    parser.add_argument("--files", type=int, default=20)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--serve", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.serve:
        unittest.main(argv=[parser.prog])
    elif min(args.size, args.files, args.runs) < 1:
        parser.error("Values must be positive")
    else:
        main(args.size * 2**20, args.files, args.runs)
