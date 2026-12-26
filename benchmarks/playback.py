"""Measure presented video cadence and audio delivery on a constrained, contended CPU.

The clip encodes its frame number in the picture. Reading it back from the program
view shows what a display would present, independently of decoder counters.
"""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from contextlib import ExitStack
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory

import psutil

from solin.core.media.sidecar import runtime as sidecar
from solin.core.media.sidecar.player import Player
from solin.platform.scheduling import prefer_deadlines

_SIZE = 1920, 1080
_CELLS = 16, 9
_BITS = 12
_STAGES = 3
_WARMUP_S = 1.0
_SAMPLE_RATE = 48_000
_MONITOR_RESERVE_MS = 65.0  # Audio the Windows monitor holds before its first sample plays.


def _clip(ffmpeg: str, path: Path, fps: str, seconds: float) -> None:
    """A detailed picture under a row of cells holding the frame number in binary."""
    width, height = _SIZE
    cell = width // _CELLS[0]
    bits = f"color=black:s={_CELLS[0]}x1:r={fps},format=gray,geq=lum='if(lt(X,{_BITS}),255*mod(floor(N/pow(2,X)),2),0)'"
    graph = (
        f"testsrc2=s={width}x{height}:r={fps}[picture];"
        f"{bits},scale={width}:{cell}:flags=neighbor[bits];"
        "[picture][bits]overlay=0:0,format=yuv420p[video]"
    )
    subprocess.run(
        [ffmpeg, "-v", "error", "-y", "-filter_complex", graph]
        + ["-f", "lavfi", "-i", f"sine=440:sample_rate={_SAMPLE_RATE}", "-map", "[video]", "-map", "0:a"]
        + ["-c:v", "libx264", "-preset", "fast", "-b:v", "6M", "-bf", "3", "-c:a", "aac"]
        + ["-t", str(seconds), str(path)],
        check=True,
    )


def _burn(threads: int, duty: float) -> None:
    """Compete for the CPU in 8 ms bursts, as interactive software does."""
    data = bytes(1 << 16)

    def work() -> None:
        while True:
            end = time.perf_counter() + 0.008
            while time.perf_counter() < end:
                hashlib.sha256(data).digest()
            if duty < 1:
                time.sleep(0.008 * (1 - duty) / duty)

    for _ in range(threads):
        threading.Thread(target=work, daemon=True).start()
    threading.Event().wait()


class _Reader:
    """Sample the program view on every canvas tick, a few ticks late to avoid GPU stalls."""

    def __init__(self, runtime: sidecar.Runtime, view, stack: ExitStack) -> None:
        self._runtime, self._view = runtime, view
        self._black = runtime.ffi.new("struct vec4 *", {"w": 1.0})
        self._stamps = [0] * _STAGES
        self._tick = 0
        self.frames: list[tuple[int, int]] = []
        lib = runtime.lib
        with runtime.graphics():
            self._target = lib.gs_texrender_create(3, 0)
            self._stages = [lib.gs_stagesurface_create(*_CELLS, 3) for _ in range(_STAGES)]
        stack.callback(self._release)
        handle = runtime.ob.add_main_render_callback(self._render)
        stack.callback(runtime.ob.remove_main_render_callback, handle)

    def _release(self) -> None:
        lib = self._runtime.lib
        with self._runtime.graphics():
            lib.gs_texrender_destroy(self._target)
            for stage in self._stages:
                lib.gs_stagesurface_destroy(stage)

    def _collect(self, slot: int) -> None:
        lib, ffi = self._runtime.lib, self._runtime.ffi
        data, line = ffi.new("uint8_t **"), ffi.new("uint32_t *")
        if lib.gs_stagesurface_map(self._stages[slot], data, line):
            number = sum(1 << bit for bit in range(_BITS) if data[0][bit * 4] > 127)
            self.frames.append((self._stamps[slot], number))
            lib.gs_stagesurface_unmap(self._stages[slot])

    def _render(self, _width: int, _height: int) -> None:
        lib, source = self._runtime.lib, self._view.source
        if source is None:
            return
        slot = self._tick % _STAGES
        if self._tick >= _STAGES:
            self._collect(slot)
        lib.gs_texrender_reset(self._target)
        if not lib.gs_texrender_begin(self._target, *_CELLS):
            return
        lib.gs_clear(1, self._black, 0, 0)
        lib.gs_ortho(0, _SIZE[0], 0, _SIZE[1], -100, 100)
        lib.gs_blend_state_push()
        lib.gs_reset_blend_state()
        lib.obs_source_video_render(source._ptr)
        lib.gs_blend_state_pop()
        lib.gs_texrender_end(self._target)
        lib.gs_stage_texture(self._stages[slot], lib.gs_texrender_get_texture(self._target))
        self._stamps[slot] = lib.obs_get_video_frame_time()
        self._tick += 1


def _play(args: argparse.Namespace) -> dict:
    if not args.normal_priority:
        prefer_deadlines()
    if args.canvas_fps:
        sidecar.CANVAS_FPS = args.canvas_fps
    runtime = sidecar.Runtime()
    runtime.start()
    audio: list[tuple[int, int, int]] = []
    errors: list[str] = []
    with ExitStack() as stack:
        stack.callback(runtime.close)
        player = Player(runtime)
        stack.callback(player.graph.shutdown)
        stack.callback(player.shutdown)
        player.graph.route(False)
        view = player.graph.add(*_SIZE, errors.append)
        player.set_rendering(True)
        reader = _Reader(runtime, view, stack)

        @runtime.ffi.callback("void(void *, obs_source_t *, const struct audio_data *, bool)")
        def heard(_param, _source, data, _muted) -> None:
            audio.append((time.perf_counter_ns(), data.frames, data.timestamp))

        player.command(
            dict(type="open", epoch=1, path=str(args.video), volume=0.0, rate=1.0, monitorAudio=False)
        )
        assert player._source
        source = player._source.native._ptr
        lib, null = runtime.lib, runtime.ffi.NULL
        lib.obs_source_add_audio_capture_callback(source, heard, null)
        stack.callback(lib.obs_source_remove_audio_capture_callback, source, heard, null)

        process = psutil.Process()
        end = time.perf_counter() + _WARMUP_S + args.seconds
        begin = None
        while (now := time.perf_counter()) < end:
            time.sleep(player.interval or 0.1)
            player.sample()
            if begin is None and now > end - args.seconds:
                begin = now, sum(process.cpu_times()[:2]), lib.obs_get_lagged_frames()
        assert begin
        cpu = (sum(process.cpu_times()[:2]) - begin[1]) / (time.perf_counter() - begin[0])
        lagged = lib.obs_get_lagged_frames() - begin[2]
        rss = process.memory_info().rss / 2**20
    if errors:
        raise RuntimeError(errors[0])
    return dict(frames=reader.frames, audio=audio, cpu=cpu, rss=rss, lagged=lagged)


def _percentile(values: list[float], quantile: float) -> float:
    values = sorted(values)
    return values[min(len(values) - 1, int(quantile * len(values)))]


def _report(raw: dict, fps: Fraction) -> str:
    start = raw["frames"][0][0] + _WARMUP_S * 1e9
    shown: list[list[int]] = []
    for stamp, number in raw["frames"]:
        if stamp >= start and (not shown or number != shown[-1][1]):
            shown.append([stamp, number])
    if len(shown) < 3:
        raise RuntimeError("The clip did not play")
    period = float(1000 / fps)
    pairs = list(zip(shown, shown[1:], strict=False))
    holds = [(b[0] - a[0]) / 1e6 for a, b in pairs]
    steps = [b[1] - a[1] for a, b in pairs]
    uneven = sum(
        abs(hold - period * max(step, 1)) > period / 4 for hold, step in zip(holds, steps, strict=True)
    )
    minutes = (shown[-1][0] - shown[0][0]) / 6e10

    # The monitor starts with its reserve and drains in real time between deliveries.
    level, previous, gaps = _MONITOR_RESERVE_MS, None, []
    for arrival, frames, _ in raw["audio"]:
        if previous is not None:
            level -= (arrival - previous) / 1e6
            if level < 0:
                gaps.append(-level)
                level = 0.0
        level += frames * 1000 / _SAMPLE_RATE
        previous = arrival
    lateness = [(arrival - deadline) / 1e6 for arrival, _, deadline in raw["audio"]]
    lateness = [value - min(lateness) for value in lateness]
    return (
        f"uneven {uneven / minutes:.0f}/min, skipped {sum(max(0, s - 1) for s in steps) / minutes:.0f}/min, "
        f"longest frame {max(holds):.0f} ms | audio late P50 {_percentile(lateness, 0.5):.1f} "
        f"P95 {_percentile(lateness, 0.95):.1f} max {max(lateness):.1f} ms, "
        f"{len(gaps)} gaps ({sum(gaps):.0f} ms) | "
        f"CPU {raw['cpu'] * 100:.0f}% of a core, lagged ticks {raw['lagged']}, RSS {raw['rss']:.0f} MiB"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--video", type=Path, help="reuse a clip generated by this benchmark")
    parser.add_argument("--ffmpeg", default=shutil.which("ffmpeg"), help="build with libx264 for a new clip")
    parser.add_argument("--fps", default="30000/1001", help="frame rate of the clip")
    parser.add_argument("--seconds", type=float, default=15)
    parser.add_argument("--cpus", type=int, default=0, help="restrict playback and load to N logical CPUs")
    parser.add_argument("--load", type=int, default=0, help="competing threads on the same CPUs")
    parser.add_argument("--duty", type=float, default=1.0, help="busy fraction of each competing thread")
    parser.add_argument("--canvas-fps", type=int, default=0, help="override the canvas rate")
    parser.add_argument("--normal-priority", action="store_true", help="skip the process scheduling policy")
    parser.add_argument("--worker", choices=("burn", "play"), help=argparse.SUPPRESS)
    parser.add_argument("--result", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker == "burn":
        _burn(args.load, args.duty)
    if args.worker == "play":
        args.result.write_text(json.dumps(_play(args)))
        return 0
    if not 0 < args.duty <= 1 or args.seconds < 2 or args.load < 0:
        parser.error("Use a duty in (0, 1], at least 2 seconds and a non-negative load")
    if args.cpus and sys.platform == "darwin":
        parser.error("macOS cannot restrict a process to chosen CPUs")
    if not args.video and not args.ffmpeg:
        parser.error("Supply --video or an ffmpeg build with libx264")

    with TemporaryDirectory(prefix="solin-playback-") as folder, ExitStack() as stack:
        video, result = args.video or Path(folder, "clip.mp4"), Path(folder, "result.json")
        if not args.video:
            _clip(args.ffmpeg, video, args.fps, args.seconds + 3)
        command = [sys.executable, __file__, *sys.argv[1:], "--video", str(video), "--result", str(result)]
        if args.cpus and sys.platform != "darwin":
            # Children inherit the restriction. Leave CPU 0 to interrupts and the desktop.
            psutil.Process().cpu_affinity(list(range(os.cpu_count() or 1))[-args.cpus :])
        if args.load:
            load = subprocess.Popen([*command, "--worker", "burn"])
            stack.callback(load.wait)
            stack.callback(load.kill)
        subprocess.run([*command, "--worker", "play"], check=True, timeout=args.seconds + 45)
        print(_report(json.loads(result.read_text()), Fraction(args.fps)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
