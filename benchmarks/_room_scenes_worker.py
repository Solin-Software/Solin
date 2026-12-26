"""Run one isolated native room scene workload for room_scenes."""

import json
import socket
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path
from queue import Empty, SimpleQueue
from random import SystemRandom
from threading import Event
from time import perf_counter, perf_counter_ns, sleep
from unittest.mock import patch

import psutil

from benchmarks.room_scenes import COLORS
from solin.core.hosted_meeting import participant_video
from solin.core.media.protocol import FEED_PREFIX, THUMBNAIL_PREFIX
from solin.core.media.sidecar.graph import Graph, View
from solin.core.media.sidecar.runtime import CANVAS, CANVAS_FPS, MEDIA_SOURCE_ID, Runtime, presentation_input
from solin.core.media.sidecar.scene_commands import SceneCommands
from solin.core.scenes.room import ROOM_PREFIX, ROOM_SCENE_PREFIX

_POINTS = ((3, 3), (9, 3), (3, 9), (9, 9), (11, 9), (9, 11), (11, 11))
_PROBE = (96, 48)
_STAGES = 3
_BGRA = 5  # GS_BGRA, independent of the OBS video conversion format.
_MIB = 2**20
_TIMEOUT = 8
_MEDIA = len(COLORS)

type Frame = tuple[int, int, tuple[int, ...]]  # arrival/submit time, OBS clock, color markers


def _mark(data, offset: int) -> int:
    b, g, r = data[offset], data[offset + 1], data[offset + 2]
    if max(r, g, b) < 40:
        return 0
    distances = [
        abs(r - (color >> 16)) + abs(g - ((color >> 8) & 255)) + abs(b - (color & 255)) for color in COLORS
    ]
    closest = min(distances)
    return distances.index(closest) + 1 if closest < 95 else -1


def _markers(data, stride: int) -> tuple[int, ...]:
    width, height = _PROBE
    return tuple(_mark(data, (y * height // 12) * stride + (x * width // 12) * 4) for x, y in _POINTS)


class FrameProbe:
    """Observe actual Program packets and sample Projection with delayed GPU readback."""

    def __init__(self, runtime: Runtime, graph: Graph, view: View, stack: ExitStack):
        self.program: list[Frame] = []
        self.projection: list[Frame] = []
        self.changed = Event()
        self._runtime, self._graph, self._view = runtime, graph, view
        self._clock: list[tuple[int, int] | None] = [None] * _STAGES
        self._tick = 0
        lib, ffi = runtime.lib, runtime.ffi
        self._black = ffi.new("struct vec4 *", {"w": 1.0})
        self._data = ffi.new("uint8_t **")
        self._line = ffi.new("uint32_t *")
        stack.callback(self._close)
        with runtime.graphics():
            self._target = lib.gs_texrender_create(_BGRA, 0)
            self._samples = lib.gs_texrender_create(_BGRA, 0)
            self._stages = [lib.gs_stagesurface_create(len(_POINTS), 1, _BGRA) for _ in range(_STAGES)]
            if not (self._target and self._samples and all(self._stages)):
                raise RuntimeError("Could not allocate the Projection probe")
            if not lib.gs_texrender_begin(self._samples, len(_POINTS), 1):
                raise RuntimeError("Could not initialize the Projection probe")
            lib.gs_texrender_end(self._samples)
            self._pixels = lib.gs_texrender_get_texture(self._samples)
        ob = runtime.ob
        program = ob.add_raw_video_callback(
            self._receive, format=int(ob.VideoFormat.BGRA), width=_PROBE[0], height=_PROBE[1]
        )
        stack.callback(ob.remove_raw_video_callback, program)
        projection = ob.add_main_render_callback(self._render)
        stack.callback(ob.remove_main_render_callback, projection)

    def _close(self) -> None:
        lib = self._runtime.lib
        with self._runtime.graphics():
            if self._target:
                lib.gs_texrender_destroy(self._target)
            if self._samples:
                lib.gs_texrender_destroy(self._samples)
            for stage in self._stages:
                if stage:
                    lib.gs_stagesurface_destroy(stage)

    def _receive(self, planes, strides, _width, _height, _format, stamp) -> None:
        self.program.append((perf_counter_ns(), stamp, _markers(planes[0], strides[0])))
        self.changed.set()

    def _render(self, _width: int, _height: int) -> None:
        lib = self._runtime.lib
        slot = self._tick % _STAGES
        clock, self._clock[slot] = self._clock[slot], None
        if clock is not None and lib.gs_stagesurface_map(self._stages[slot], self._data, self._line):
            try:
                marks = tuple(_mark(self._data[0], index * 4) for index in range(len(_POINTS)))
                self.projection.append((*clock, marks))
                self.changed.set()
            finally:
                lib.gs_stagesurface_unmap(self._stages[slot])
        source, _ = self._graph.program_frame(self._view)
        if source is None:
            return
        size = self._view.size
        if not _draw(lib, source, self._target, self._black, size, size):
            return
        rendered = lib.gs_texrender_get_texture(self._target)
        for index, (x, y) in enumerate(_POINTS):
            lib.gs_copy_texture_region(
                self._pixels, index, 0, rendered, x * size[0] // 12, y * size[1] // 12, 1, 1
            )
        lib.gs_stage_texture(self._stages[slot], self._pixels)
        self._clock[slot] = perf_counter_ns(), lib.obs_get_video_frame_time()
        self._tick += 1

    def first(self, start: int, expected: tuple[int, ...]) -> dict[str, float]:
        deadline = perf_counter() + _TIMEOUT
        first: dict[str, float] = {}
        while True:
            self.changed.clear()
            for key, stream in (("program", self.program), ("projection", self.projection)):
                if key not in first:
                    # The hold bounds how many frames precede a cut. Read the active tail only.
                    for arrival, _, marks in stream[-CANVAS_FPS * _TIMEOUT :]:
                        if arrival >= start and marks == expected:
                            first[key] = (arrival - start) / 1e6
                            break
            if len(first) == 2:
                return first
            if not self.changed.wait(max(0, deadline - perf_counter())):
                raise RuntimeError(
                    f"Expected {expected}, received Program {self.program[-1:]} "
                    f"and Projection {self.projection[-1:]}"
                )


def _draw(lib, source, target, black, canvas: tuple[int, int], output: tuple[int, int]) -> bool:
    lib.gs_texrender_reset(target)
    if not lib.gs_texrender_begin(target, *output):
        return False
    try:
        lib.gs_clear(1, black, 0, 0)
        lib.gs_ortho(0, canvas[0], 0, canvas[1], -100, 100)
        lib.gs_blend_state_push()
        try:
            lib.gs_reset_blend_state()
            lib.obs_source_video_render(source._ptr)
        finally:
            lib.gs_blend_state_pop()
    finally:
        lib.gs_texrender_end(target)
    return True


class FeedProbe:
    """Draw an operator feed at the cadence supplied by the graph."""

    def __init__(
        self,
        runtime: Runtime,
        graph: Graph,
        key: str,
        size: tuple[int, int],
        errors: list[str],
        stack: ExitStack,
    ):
        self.frames = 0
        self._last_static = None
        self._runtime, self._graph = runtime, graph
        self._view = graph.add(*size, errors.append, feed=key)
        stack.callback(graph.remove, self._view)
        self._black = runtime.ffi.new("struct vec4 *", {"w": 1.0})
        with runtime.graphics():
            self._target = runtime.lib.gs_texrender_create(_BGRA, 0)
        if not self._target:
            raise RuntimeError("Could not allocate a feed target")
        stack.callback(self._close)
        callback = runtime.ob.add_main_render_callback(self._render)
        stack.callback(runtime.ob.remove_main_render_callback, callback)

    def _close(self) -> None:
        with self._runtime.graphics():
            self._runtime.lib.gs_texrender_destroy(self._target)

    def _render(self, _width: int, _height: int) -> None:
        source, static = self._graph.program_frame(self._view)
        if source is None or (static is not None and self._last_static is static):
            return
        self._last_static = static
        if _draw(self._runtime.lib, source, self._target, self._black, self._view.size, self._view.size):
            self.frames += 1


def _layer(id_: str, kind: str, source: str, **rect: float) -> dict:
    return dict(
        id=id_,
        kind=kind,
        sourceId=source,
        visible=True,
        fit="contain",
        rotation=0,
        mirror=False,
        crop={},
        **({"x": 0, "y": 0, "width": 1, "height": 1} | rect),
    )


def _documents(count: int, thumbnails: bool, part_preview: bool) -> tuple[dict, dict, dict[str, str]]:
    room = ROOM_PREFIX + "benchmark"
    grid, media, pip = (ROOM_SCENE_PREFIX + key for key in ("participants", "media", "pip"))
    inset = dict(x=2 / 3, y=2 / 3, width=1 / 3, height=1 / 3)
    cut = dict(kind="cut", duration=0)
    app = "application"
    scenes = [
        (app, [_layer("app-content", "content", "content")]),
        (grid, [_layer("participants-layer", "participants", "participants")]),
        (media, [_layer("media-content", "content", "content")]),
        (
            pip,
            [
                _layer("pip-content", "content", "content"),
                _layer("pip-grid", "participants", "participants", **inset),
            ],
        ),
    ]
    document = dict(
        scenes=[dict(id=key, layers=layers, transition=cut) for key, layers in scenes],
        cameras=[],
        transition=cut,
    )
    application = dict(
        type="scenes",
        document=document,
        sceneId="",
        layerId="",
        profileId="benchmark",
        liveId=app,
        programId=app,
        virtualCamera=False,
        feeds={},
    )
    slots = tuple(range(1, count + 1))
    feeds = {THUMBNAIL_PREFIX + key: key for key in (grid, media, pip)} if thumbnails else {}
    if part_preview:
        feeds[FEED_PREFIX + "part-preview"] = room
    prepared = application | dict(roomId=room, roomSlots=slots, roomVideoSlots=slots, feeds=feeds)
    return application, prepared, dict(grid=grid, media=media, pip=pip)


def _ports(count: int, stack: ExitStack) -> list[int]:
    """Select unused loopback pairs below the default dynamic port range."""
    ports = []
    with ExitStack() as reservations:
        for port in SystemRandom().sample(range(20000, 30000, 2), count * 20):
            rtp = reservations.enter_context(socket.socket(type=socket.SOCK_DGRAM))
            rtcp = reservations.enter_context(socket.socket(type=socket.SOCK_DGRAM))
            try:
                rtp.bind(("127.0.0.1", port))
                rtcp.bind(("127.0.0.1", port + 1))
            except OSError:
                continue
            ports.append(port)
            if len(ports) == count:
                break
        else:
            raise RuntimeError("Could not reserve private RTP port pairs")
    unused = (0,) * (participant_video.SLOT_COUNT - count)
    stack.enter_context(patch.object(participant_video, "SLOT_PORTS", (*ports, *unused)))
    return ports


def _stop_sender(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.terminate()
    process.wait(timeout=5)


def _send(ffmpeg: str, clips: Path, scratch: Path, ports: list[int], stack: ExitStack) -> None:
    for slot, port in enumerate(ports, start=1):
        log = stack.enter_context((scratch / f"rtp-{slot}.log").open("wb"))
        process = subprocess.Popen(
            [
                ffmpeg,
                "-nostdin",
                "-v",
                "error",
                "-re",
                "-stream_loop",
                "-1",
                "-i",
                str(clips / f"{slot}.mp4"),
                "-map",
                "0:v:0",
                "-c:v",
                "copy",
                "-bsf:v",
                "h264_mp4toannexb",
                "-f",
                "rtp",
                "-payload_type",
                "96",
                f"rtp://127.0.0.1:{port}?pkt_size=1200",
            ],
            stdout=subprocess.DEVNULL,
            stderr=log,
        )
        stack.callback(_stop_sender, process)


def _cadence(frames: list[Frame], start: int, end: int) -> dict:
    selected = [(wall, clock) for wall, clock, _ in frames if start <= wall < end]
    if len(selected) < 2:
        raise RuntimeError("Too few delivered frames")
    period = 1e9 / CANVAS_FPS
    pairs = zip(selected, selected[1:], strict=False)
    gaps = [(after[0] - before[0], after[1] - before[1]) for before, after in pairs]
    return dict(
        gaps_ms=[wall / 1e6 for wall, _ in gaps],
        missing=sum(max(0, round(clock / period) - 1) for _, clock in gaps),
        delivered=len(selected),
    )


def run(
    count: int,
    thumbnails: bool,
    part_preview: bool,
    cycles: int,
    hold: float,
    ffmpeg: str,
    clips: Path,
    scratch: Path,
) -> dict:
    application, prepared, ids = _documents(count, thumbnails, part_preview)
    grid = (1,) * 7 if count == 1 else (1, 2, 3, 4, 4, 4, 4)
    pip = (_MEDIA,) * 3 + ((1,) * 4 if count == 1 else (1, 2, 3, 4))
    media = (_MEDIA,) * 7
    process = psutil.Process()

    with ExitStack() as stack:
        ports = _ports(count, stack)
        ensure_sdp = participant_video.ensure_sdp_file
        opened = stack.enter_context(
            patch.object(
                participant_video, "ensure_sdp_file", side_effect=lambda slot: ensure_sdp(slot, scratch)
            )
        )
        _send(ffmpeg, clips, scratch, ports, stack)
        runtime = Runtime()
        runtime.start()
        stack.callback(runtime.close)
        content = stack.enter_context(
            presentation_input(
                runtime,
                MEDIA_SOURCE_ID,
                "benchmark-content",
                dict(
                    is_local_file=True,
                    local_file=str(clips / f"{_MEDIA}.mp4"),
                    looping=True,
                    hw_decode=False,
                    close_when_inactive=False,
                    restart_on_activate=False,
                    log_changes=False,
                ),
            )
        )
        if not content:
            raise RuntimeError("Could not open synthetic content")
        runtime.monitor(content, enabled=False)
        graph = Graph(runtime)
        stack.callback(graph.shutdown)
        errors: list[str] = []
        graph.attach(content)
        graph.route(False)
        view = graph.add(*CANVAS, errors.append, audience=True)
        stack.callback(graph.remove, view)
        probe = FrameProbe(runtime, graph, view, stack)
        replies: SimpleQueue[dict] = SimpleQueue()
        feeds = {
            key: FeedProbe(
                runtime,
                graph,
                key,
                (256, 144) if key.startswith(THUMBNAIL_PREFIX) else (960, 540),
                errors,
                stack,
            )
            for key in prepared["feeds"]
        }
        serial = 0

        commands = SceneCommands(graph, lambda reply: replies.put(reply.message))
        stack.callback(commands.close)

        def configure(message: dict) -> tuple[int, dict]:
            nonlocal serial
            serial += 1
            start = perf_counter_ns()
            commands.submit(message | dict(serial=serial))
            deadline = perf_counter() + _TIMEOUT
            while True:
                try:
                    event = replies.get(timeout=max(0, deadline - perf_counter()))
                except Empty as exc:
                    raise RuntimeError(f"Scene command {serial} timed out") from exc
                if event["type"] == "retire_captures":
                    commands.retire()
                if event["type"] == "scene_result" and event["serial"] == serial:
                    if event["error"] or event.get("errors"):
                        raise RuntimeError(f"Scene command {serial} failed: {event}")
                    return start, event

        def decoded() -> dict:
            cache = graph._captures
            return {key: entry.frames.sequence for key, entry in cache._sources.items()} if cache else {}

        graph_start, _ = configure(application)
        probe.first(graph_start, media)
        rss_before = process.memory_info().rss
        start, status = configure(prepared)
        deadline = perf_counter() + _TIMEOUT
        # A ready grid can still show silhouettes. Measure until every slot has decoded video.
        while not (status["roomReady"] and len(frames := decoded()) == count and all(frames.values())):
            if perf_counter() >= deadline:
                raise RuntimeError(f"Four-way or single-slot preparation did not complete: {status}")
            sleep(1 / CANVAS_FPS)
            status = graph.status()
        prepare_ms = (perf_counter_ns() - start) / 1e6

        def cut(key: str, expected: tuple[int, ...]) -> dict[str, float]:
            destination = ids[key]
            started, result = configure(prepared | dict(liveId=destination, programId=destination))
            if (result["liveId"], result["programId"]) != (destination, destination):
                raise RuntimeError(f"Unexpected confirmed routes: {result}")
            return probe.first(started, expected)

        take = cut("grid", grid)
        sleep(hold)
        begin = perf_counter_ns()
        cpu_before = sum(process.cpu_times()[:2])
        lib = runtime.lib
        lag_before = lib.obs_get_lagged_frames()
        skips_before = lib.video_output_get_skipped_frames(lib.obs_get_video())
        latencies: dict[str, list] = {"media": [], "pip": [], "grid": []}
        rss = [process.memory_info().rss]
        counts = [len(decoded())]
        cycle_rss = []
        hidden_frames: list[int] = []
        for _ in range(cycles):
            for key, expected in (("media", media), ("pip", pip), ("grid", grid)):
                latencies[key].append(cut(key, expected))
                before = decoded()
                sleep(hold)
                after = decoded()
                counts.append(len(after))
                if key == "media":
                    if before.keys() != after.keys():
                        raise RuntimeError("Participant captures changed while the grid was hidden")
                    hidden_frames.extend(after[key] - sequence for key, sequence in before.items())
                rss.append(process.memory_info().rss)
            cycle_rss.append(rss[-1] / _MIB)
        end = perf_counter_ns()
        cpu = (sum(process.cpu_times()[:2]) - cpu_before) / ((end - begin) / 1e9)
        lagged = lib.obs_get_lagged_frames() - lag_before
        skipped = lib.video_output_get_skipped_frames(lib.obs_get_video()) - skips_before
        reopen_count = opened.call_count
        returned, _ = configure(prepared | dict(feeds={}))
        release = probe.first(returned, media)
        _, status = configure(application)
        final_captures = len(decoded())
        if (
            status["roomReady"]
            or final_captures
            or set(counts) != {count}
            or reopen_count != count
            or not hidden_frames
            or min(hidden_frames) < 1
        ):
            raise RuntimeError(
                f"Capture continuity failed: counts {counts}, opens {reopen_count}, final {final_captures}, "
                f"decoded while hidden {hidden_frames}"
            )
        feed_frames = {key: feed.frames for key, feed in feeds.items()}
        if errors or any(frames == 0 for frames in feed_frames.values()):
            raise RuntimeError(f"Output errors {errors}, operator feed frames {feed_frames}")
        return dict(
            prepare_ms=prepare_ms,
            take_ms=take,
            switch_ms=latencies,
            release_ms=release,
            program=_cadence(probe.program, begin, end),
            projection=_cadence(probe.projection, begin, end),
            obs_lagged=lagged,
            obs_skipped=skipped,
            cpu_cores=cpu,
            elapsed_seconds=(end - begin) / 1e9,
            rss_before_mib=rss_before / _MIB,
            rss_sampled_peak_mib=max(rss) / _MIB,
            rss_after_return_mib=process.memory_info().rss / _MIB,
            rss_end_cycles_mib=cycle_rss,
            captures_peak=max(counts),
            captures_after_return=final_captures,
            min_frames_decoded_while_hidden=min(hidden_frames),
            capture_opens=reopen_count,
            feed_frames=feed_frames,
            canvas=CANVAS,
            fps=CANVAS_FPS,
            libobs_version=runtime.ffi.string(lib.obs_get_version_string()).decode(),
            source=str(Path(sys.modules["solin"].__file__ or "").resolve()),
        )


def main() -> None:
    count, thumbnails, part_preview, cycles, hold, ffmpeg, clips, scratch = sys.argv[1:]
    directory = Path(scratch)
    result = run(
        int(count),
        thumbnails == "1",
        part_preview == "1",
        int(cycles),
        float(hold),
        ffmpeg,
        Path(clips),
        directory,
    )
    (directory / "report.json").write_text(json.dumps(result), encoding="utf-8")


if __name__ == "__main__":
    main()
