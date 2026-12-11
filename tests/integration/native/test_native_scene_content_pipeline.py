from __future__ import annotations
import time
import re
import json
import statistics
import subprocess
import sys
import textwrap
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict, replace
from pathlib import Path
from pprint import pformat
from queue import Empty, SimpleQueue
from tempfile import TemporaryDirectory
from threading import Event
from uuid import uuid4

import pytest
from PySide6.QtCore import QCoreApplication, QObject, Signal
from PySide6.QtGui import QColor, QImage
from PIL import Image

from solin.controllers.content_frame_ingress_controller import (
    ContentFrameIngressController,
)
from solin.controllers.scene_runtime_controller import SceneRuntimeController
from solin.controllers.program_content_controller import ProgramContentController
from solin.controllers.remote_scene_previews import _encode_atlas
from solin.core.foundation.runtime_paths import ProfilePaths
from solin.core.projection.application import ProjectionSession
from solin.core.projection.image_framing import ImageTransform
from solin.core.scenes.content_frame_channel import (
    ContentFrame,
    SharedFrameChannelReader,
)
from solin.core.scenes.content_frame_publisher import SharedMemoryContentPublisher
from solin.core.scenes.engine import (
    MAX_REMOTE_SCENE_PREVIEW_BATCH_SIZE,
    REMOTE_SCENE_PREVIEWS_CHANNEL,
    FrameEgressReadyEvent,
    MediaPlaybackEvent,
    MediaPresentationReadyEvent,
    MediaTrackSelectedEvent,
    SceneEngine,
    SceneEngineSnapshot,
    camera_still_channel,
    remote_scene_preview_atlas_height,
    scene_window_channel,
)
from solin.core.scenes.libobs_engine import create_libobs_scene_engine
from solin.core.scenes.process_engine import SubprocessSceneEngine
from solin.core.scenes.media_control import ContentSourceKind, MediaControlAction, MediaPlaybackState
from solin.core.scenes.model import (
    BusId,
    CONTENT_SOURCE_ID,
    NO_SIGNAL_SOURCE_ID,
    ColorSourceConfig,
    NormalizedRect,
    SceneDefinition,
    SceneDocument,
    SceneLayer,
    SourceDefinition,
    SourceKind,
    TransitionKind,
    TransitionSpec,
    VideoPixelFormat,
)
from solin.core.scenes.presets import SceneSeedNames, create_default_scene_document
from tests._paths import MEDIA_EXTRACT_FIXTURES, REPO_ROOT, checkout_python_env
from tests.fixtures.frame_probe import BgraEgress, BgraFrame, PixelWaitProbe, bgra_pixel


def _wait_for(
    predicate: Callable[[], bool],
    *,
    application: QCoreApplication | None = None,
    timeout: float = 5.0,
) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if application is not None:
            application.processEvents()
        if predicate():
            return True
        time.sleep(1 / 240)
    return False


def _program_pixel_matches(pixel: bytes, expected: bytes) -> bool:
    # The main mix uses limited-range NV12; its BGRA mirror has the rounding
    # error of an RGB -> YUV -> RGB conversion. Editor BGRA stays lossless.
    return pixel[3] == expected[3] and all(
        abs(actual - target) <= 6 for actual, target in zip(pixel[:3], expected[:3], strict=True)
    )


@contextmanager
def _record_program_centers(
    subscriber: BgraEgress,
) -> Iterator[list[tuple[int, bytes]]]:
    """Observe egress while the control thread waits for prepare/Take replies."""
    samples: list[tuple[int, bytes]] = []
    descriptor = subscriber.descriptor
    reader = SharedFrameChannelReader(descriptor.handle_token, descriptor.width, descriptor.height)
    started = Event()
    stopped = Event()

    def record() -> None:
        started.set()
        while not stopped.is_set():
            frame = reader.read_latest()
            if frame is None:
                stopped.wait(1 / 240)
                continue
            x, y = frame.width // 2, frame.height // 2
            offset = (y * frame.width + x) * 4
            samples.append((reader._last_seq, frame.data[offset:offset + 4]))

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="program-frame-recorder") as executor:
        recording = executor.submit(record)
        assert started.wait(2), "Program recorder did not start"
        try:
            yield samples
        finally:
            stopped.set()
            recording.result(2)
            reader.close()


def _wait_for_pixel(
    subscriber: BgraEgress,
    *,
    x: int,
    y: int,
    expected: bytes,
    after_sequence: int = 0,
    timeout: float = 5.0,
    probe: PixelWaitProbe | None = None,
) -> BgraFrame | None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            candidate = subscriber.read_latest() if probe is None else probe.read_latest(subscriber)
        except TimeoutError:
            candidate = None
        if candidate is not None and candidate.sequence > after_sequence:
            if bgra_pixel(candidate, x, y) == expected:
                return candidate
        time.sleep(1 / 120)
    return None


def _image_framing_ingress_observation(
    ingress: ContentFrameIngressController,
) -> dict[str, object]:
    observation: dict[str, object] = {"worker_alive": ingress._worker.is_alive()}
    # Match _publish's lock order and never wait indefinitely for diagnostics.
    if not ingress._publisher_lock.acquire(timeout=0.05):
        observation["snapshot_error"] = "Publisher state busy"
        return observation
    try:
        if not ingress._condition.acquire(timeout=0.05):
            observation["snapshot_error"] = "Control state busy"
            return observation
        try:
            publisher = ingress._publisher
            observation.update({
                "media_epoch": ingress._media_epoch,
                "requested_transform": ingress._image_transform,
                "pending_transform": ingress._pending_image_transform,
                "frame_pending": ingress._pending_frame is not None,
                "retained_epoch": (
                    ingress._retained_frame[1] if ingress._retained_frame is not None else None
                ),
                "publisher_sequence": getattr(publisher, "_sequence", None),
                "publisher_present": publisher is not None,
                "publisher_type": type(publisher).__name__,
            })
            descriptor = publisher.descriptor if publisher is not None else None
        finally:
            ingress._condition.release()
    finally:
        ingress._publisher_lock.release()
    if publisher is None or descriptor is None:
        return observation
    observation["descriptor"] = {
        "channel_id": descriptor.channel_id,
        "generation": descriptor.generation,
        "transport": descriptor.transport.value,
        "size": (descriptor.width, descriptor.height),
        "pixel_format": descriptor.pixel_format.value,
        "color_space": descriptor.color_space.value,
        "color_range": descriptor.color_range.value,
    }
    reader = None
    try:
        reader = SharedFrameChannelReader(
            descriptor.handle_token, descriptor.width, descriptor.height,
        )
        frame = reader.read_latest()
        if frame is None:
            observation["frame"] = "No complete ingress snapshot"
        else:
            observation["frame"] = {
                "sequence": reader._last_seq,
                "media_epoch": frame.media_epoch,
                "size": (frame.width, frame.height),
                "stride": frame.stride,
                "quadrant_centers": [
                    (x, y, frame.data[
                        y * frame.stride + x * 4 : y * frame.stride + x * 4 + 4
                    ].hex())
                    for y in (frame.height // 4, 3 * frame.height // 4)
                    for x in (frame.width // 4, 3 * frame.width // 4)
                ],
            }
    except (OSError, ValueError, BufferError) as error:
        observation["snapshot_error"] = {
            "type": type(error).__name__, "errno": getattr(error, "errno", None),
        }
    finally:
        if reader is not None:
            try:
                reader.close()
            except (OSError, ValueError, BufferError) as error:
                observation["snapshot_close_error"] = {
                    "type": type(error).__name__, "errno": getattr(error, "errno", None),
                }
    return observation


def _quadrant_image(width: int = 800, height: int = 600) -> QImage:
    image = QImage(width, height, QImage.Format.Format_ARGB32)
    half_width = width // 2
    half_height = height // 2
    for y in range(height):
        for x in range(width):
            if x < half_width and y < half_height:
                color = QColor("#e02020")
            elif x >= half_width and y < half_height:
                color = QColor("#20d020")
            elif x < half_width:
                color = QColor("#2040e0")
            else:
                color = QColor("#e0d020")
            image.setPixelColor(x, y, color)
    return image


def _engine_observation(engine: SceneEngine) -> dict[str, object]:
    health = engine.health
    heartbeat = health.last_heartbeat_monotonic
    observation = {
        "status": health.status.value,
        "message": health.message,
        "process_id": health.process_id,
        "restart_count": health.restart_count,
        "health_snapshot_last_receive_age_seconds": (
            None if heartbeat is None else round(time.monotonic() - heartbeat, 3)
        ),
        "metrics": asdict(engine.metrics),
    }
    if sys.platform == "darwin" and health.process_id is not None:
        # Only called to explain a failed assertion, after its deadline. Sample
        # the live sidecar before cleanup removes the native execution stacks.
        try:
            with TemporaryDirectory(prefix="solin-native-sample-") as directory:
                report = Path(directory) / "sample.txt"
                result = subprocess.run(
                    # A 10 ms interval captures blocked calls without building
                    # thousands of software-shader branches before the timeout.
                    ["/usr/bin/sample", str(health.process_id), "1", "10", "-file", str(report)],
                    capture_output=True, text=True, timeout=5, check=False,
                )
                if result.returncode == 0 and report.is_file():
                    # Loaded-image paths are not needed to locate blocked calls.
                    sample = report.read_text(errors="replace").split(
                        "Binary Images:", 1,
                    )[0]
                    # A busy software shader can produce thousands of branches
                    # in one thread. Keep every thread's call-chain prefix within
                    # the report budget rather than truncating away later threads.
                    sections = re.split(r"(?m)(?=^    \d+ Thread_)", sample)
                    budget = max(0, 65536 // len(sections) - 32)
                    observation["native_stacks"] = "\n".join(
                        section if len(section) <= budget
                        else section[:budget] + "\n[Remaining samples omitted]\n"
                        for section in sections
                    )[:65536]
                else:
                    observation["native_sample_error"] = result.stderr[-2000:]
        except (OSError, subprocess.TimeoutExpired) as error:
            observation["native_sample_error"] = type(error).__name__
    return observation


def _wait_for_clean_aspect_transition(
    subscriber: BgraEgress,
    *,
    ingress: ContentFrameIngressController,
    engine: SceneEngine,
    stage: str,
    previous_center: bytes,
    previous_edge: bytes,
    next_center: bytes,
    next_edge: bytes,
    timeout: float = 5.0,
) -> BgraFrame:
    probe = PixelWaitProbe()

    def observation() -> dict[str, object]:
        return {
            "stage": stage,
            "expected_center_edge": (next_center.hex(), next_edge.hex()),
            "previous_center_edge": (previous_center.hex(), previous_edge.hex()),
            "egress": probe.observation(aspect_ratio=True),
            "ingress": _image_framing_ingress_observation(ingress),
            "engine": _engine_observation(engine),
        }

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        candidate = probe.read_latest(subscriber)
        if candidate is None:
            time.sleep(1 / 240)
            continue
        center = bgra_pixel(candidate, candidate.width // 2, candidate.height // 2)
        edge = bgra_pixel(candidate, 0, candidate.height // 2)
        if center == previous_center:
            assert edge == previous_edge, (
                "the previous raster was rendered with the next sample's geometry\n"
                + pformat(observation(), width=120)
            )
        if center == next_center and edge == next_edge:
            return candidate
    raise AssertionError(
        "the aspect-ratio transition did not reach its next frame\n"
        + pformat(observation(), width=120)
    )


def _seed_names() -> SceneSeedNames:
    return SceneSeedNames(
        content_source="Content",
        default_camera_source="Camera",
        no_signal_source="No signal",
        content_scene="Content scene",
        camera_scene="Camera scene",
        content_camera_pip_scene="Content and camera",
        no_signal_scene="No signal scene",
        content_layer="Content",
        camera_layer="Camera",
        background_layer="Background",
    )


def _content_document() -> tuple[SceneDocument, SceneDefinition]:
    document = create_default_scene_document(
        _seed_names(),
        document_id="libobs-content-pipeline-smoke",
        created_at="2026-01-01T00:00:00+00:00",
    )
    content_scene = next(
        scene
        for scene in document.scenes
        if len(scene.layers) == 1 and scene.layers[0].source_id == CONTENT_SOURCE_ID
    )
    return document, content_scene


def _select_black_return_scene(workspace) -> str:
    """Choose explicit output bases for transport-retirement assertions."""
    return_scene_id = workspace.runtime.state.output(BusId.VIRTUAL_CAMERA).base_scene_id
    media_scene = workspace.documents.document.scene(workspace.documents.program_media_scene_id)
    for layer in workspace.documents.document.scene(return_scene_id).layers:
        workspace.documents.delete_layer(return_scene_id, layer.id)
    workspace.documents.add_layer(
        return_scene_id,
        replace(media_scene.layers[0], id="return-background", source_id=NO_SIGNAL_SOURCE_ID),
    )
    workspace.runtime.select_base_scenes({
        BusId.VIRTUAL_CAMERA: return_scene_id, BusId.MEDIA_WINDOWS: return_scene_id,
    })
    return return_scene_id


class _FontManager(QObject):
    font_ready = Signal(str)

    def ensure(self, _name: str) -> None:
        pass

    def family(self, _name: str) -> str:
        return "Arial"


_TRANSITION_CANVAS = (320, 180)


def _create_native_transition_engine(
    tmp_path: Path, *, size: tuple[int, int] = _TRANSITION_CANVAS, withhold_video_readiness: bool = False,
) -> SubprocessSceneEngine:
    """Measure real transition delivery at bounded native render cost.

    Full HD geometry/readback and individual shader phases are qualified
    separately, independently of asynchronous egress delivery cadence.
    """
    width, height = size
    script = tmp_path / "native_transition_engine.py"
    script.write_text(textwrap.dedent(f'''
        import sys
        from solin.core.media.obs_runtime import ObsRuntime
        from solin.core.scenes.libobs_sidecar import (
            LibobsSidecarEngine, serve,
        )
        from solin.core.scenes.ipc_protocol import reserve_protocol_stream

        if {withhold_video_readiness!r}:
            from solin.core.scenes.libobs_media_source import LibobsMediaSource
            presentation_ready = LibobsMediaSource._presentation_ready
            LibobsMediaSource._presentation_ready = (
                lambda self, state, *, audio_only:
                    audio_only and presentation_ready(self, state, audio_only=audio_only)
            )

        def runtime_factory():
            runtime = ObsRuntime()
            runtime.ensure_started(width={width}, height={height})
            return runtime

        with reserve_protocol_stream() as protocol_out:
            serve(
                sys.stdin.buffer, protocol_out,
                engine=LibobsSidecarEngine(runtime_factory),
            )
    '''), encoding="utf-8")
    config = create_libobs_scene_engine()._config
    return SubprocessSceneEngine(replace(config, arguments=(str(script),)))


@pytest.mark.parametrize("scene_count", [2, MAX_REMOTE_SCENE_PREVIEW_BATCH_SIZE + 2])
def test_remote_scene_atlas_delivers_all_slices_and_detaches_independently(
    tmp_path: Path, scene_workspace_factory, qt_object_owner: QObject, scene_count: int,
) -> None:
    from io import BytesIO

    paths = ProfilePaths.from_roots(
        data_dir=tmp_path / "data", cache_dir=tmp_path / "cache", profile_id="remote-scene-atlas",
    )
    paths.ensure_dirs()
    workspace = scene_workspace_factory(paths, seed_names=_seed_names())
    scene_id = workspace.documents.document.scenes[0].id
    magenta = SourceDefinition(
        id="preview-subject", kind=SourceKind.COLOR, name="Subject",
        configuration=ColorSourceConfig(color="#FF00FFFF"),
    )
    workspace.documents.add_source_layer(scene_id, magenta, SceneLayer(
        id="preview-subject-layer", source_id=magenta.id, name="Subject", rect=NormalizedRect(),
    ))
    engine = _create_native_transition_engine(tmp_path, size=(320, 240))
    runtime = SceneRuntimeController(workspace, ProjectionSession(), engine=engine, parent=qt_object_owner)
    app = QCoreApplication.instance()
    assert app is not None
    scene_ids = (*[f"missing-scene-{index}" for index in range(scene_count - 1)], scene_id)
    previews = BgraEgress(
        256, remote_scene_preview_atlas_height(scene_count, 144), channel_id=REMOTE_SCENE_PREVIEWS_CHANNEL,
    )
    local = BgraEgress(160, 90, channel_id=scene_window_channel(scene_id))
    edges: SimpleQueue[FrameEgressReadyEvent] = SimpleQueue()

    def observe(event):
        if isinstance(event, FrameEgressReadyEvent) and event.channel_id == REMOTE_SCENE_PREVIEWS_CHANNEL:
            edges.put(event)

    def read_slice(index: int) -> ContentFrame:
        deadline = time.monotonic() + 5
        while (remaining := deadline - time.monotonic()) > 0:
            try:
                event = edges.get(timeout=remaining)
            except Empty:
                break
            assert event.handle_token == previews.descriptor.handle_token
            assert event.generation == previews.descriptor.generation
            # Notifications wake the reader. The mapping holds the latest slice.
            frame = previews._reader.read_latest(atlas=True)
            if frame is not None and frame.atlas_start_index == index:
                return frame
        pytest.fail(f"Timed out waiting for remote preview atlas slice {index}")

    unsubscribe = engine.subscribe(observe)
    try:
        runtime.start_engine()
        assert _wait_for(lambda: bool(runtime.applied_scenes), application=app, timeout=15)
        assert engine.set_thumbnail_egress(
            local.descriptor, (scene_id,), 160, 90, request_id="local-feed",
            sequence=runtime._next_sequence(), deadline_ms=10_000, channel_id=local.descriptor.channel_id,
        ).result(15).applied
        assert engine.set_thumbnail_egress(
            previews.descriptor, scene_ids, 256, 144, request_id="remote-feed",
            sequence=runtime._next_sequence(), deadline_ms=10_000, channel_id=REMOTE_SCENE_PREVIEWS_CHANNEL,
        ).result(15).applied
        frame = read_slice(0)
        if scene_count > MAX_REMOTE_SCENE_PREVIEW_BATCH_SIZE:
            assert (frame.width, frame.height) == (192, MAX_REMOTE_SCENE_PREVIEW_BATCH_SIZE * 144)
            assert _encode_atlas(frame, scene_ids) == dict.fromkeys(scene_ids[:MAX_REMOTE_SCENE_PREVIEW_BATCH_SIZE], b"")
            frame = read_slice(MAX_REMOTE_SCENE_PREVIEW_BATCH_SIZE)
        assert (frame.width, frame.height) == (192, 288)
        frames = _encode_atlas(frame, scene_ids)
        assert frames.keys() == set(scene_ids[-2:])
        assert frames[scene_ids[-2]] == b"" and 0 < len(frames[scene_id]) <= 16 * 1024
        with Image.open(BytesIO(frames[scene_id])) as image:
            assert image.format == "JPEG" and image.size == (192, 144)
            assert image.getpixel((96, 72)) == pytest.approx((255, 0, 255), abs=4)
        assert engine.set_thumbnail_egress(
            None, (), 0, 0, request_id="detach-remote-feed", sequence=runtime._next_sequence(),
            deadline_ms=10_000, channel_id=REMOTE_SCENE_PREVIEWS_CHANNEL,
        ).result(15).applied
        while not edges.empty():
            edges.get_nowait()
        local._reader.read_latest()
        assert _wait_for_pixel(local, x=80, y=45, expected=bytes((255, 0, 255, 255))) is not None
        with pytest.raises(Empty):
            edges.get(timeout=0.75)
    finally:
        unsubscribe()
        runtime.close()
        previews.close()
        local.close()


@pytest.mark.parametrize("pinned", [False, True], ids=["auto-routes", "pinned-other-scene"])
def test_thumbnail_only_applies_image_opened_before_its_feed(
    tmp_path: Path, scene_workspace_factory, qt_object_owner: QObject, pinned: bool,
) -> None:
    paths = ProfilePaths.from_roots(
        data_dir=tmp_path / "data", cache_dir=tmp_path / "cache", profile_id="image-thumbnails",
    )
    paths.ensure_dirs()
    workspace = scene_workspace_factory(paths, seed_names=_seed_names())
    base_scene_id = _select_black_return_scene(workspace)
    content_scene_id = workspace.documents.program_media_scene_id
    if pinned:
        for bus_id in (BusId.MEDIA_WINDOWS, BusId.VIRTUAL_CAMERA):
            workspace.runtime.take_scene(bus_id, base_scene_id)

    projection = ProjectionSession()
    engine = _create_native_transition_engine(tmp_path)
    ingress = ContentFrameIngressController(canvas_width=320, canvas_height=180)
    ingress.set_enabled(False)
    thumbnails = BgraEgress(160, 90, channel_id="solin-thumbnails")
    controller = SceneRuntimeController(workspace, projection, engine=engine, parent=qt_object_owner)
    controller.content_ingress_demand_changed.connect(ingress.set_enabled)
    application = QCoreApplication.instance()
    assert application is not None
    probe = PixelWaitProbe()

    def thumbnail_is_green() -> bool:
        frame = probe.read_latest(thumbnails)
        return frame is not None and bgra_pixel(frame, 80, 45) == bytes((0, 255, 0, 255))

    try:
        controller.set_content_ingress(ingress.descriptor)
        controller.start_engine()
        assert _wait_for(lambda: bool(controller.applied_scenes), application=application, timeout=15)
        projection.set_state({"type": "image"})
        ingress.begin_presentation(projection.presentation_session_id)
        ingress.set_image_transform(
            ImageTransform(1.4, 0.0, 0.0), media_epoch=projection.presentation_session_id,
            canvas_width=320, canvas_height=180, animate=False,
        )
        image = QImage(160, 90, QImage.Format.Format_ARGB32)
        image.fill(QColor("#00ff00"))
        ingress.submit_frame(image)
        assert not ingress.enabled
        assert controller.last_engine_error_code == ""

        assert controller.set_thumbnail_egress(thumbnails.descriptor, (content_scene_id,), 160, 90)
        assert _wait_for(thumbnail_is_green, application=application, timeout=10), probe
        assert ingress.enabled
        assert controller.last_engine_error_code == ""
        assert controller.applied_scene(BusId.MEDIA_WINDOWS) == base_scene_id
        assert controller.applied_scene(BusId.VIRTUAL_CAMERA) == base_scene_id

        controller.set_thumbnail_egress(None, (), 0, 0)
        assert not ingress.enabled
    finally:
        controller.close()
        ingress.close()
        thumbnails.close()


@pytest.mark.parametrize(
    "transition",
    [TransitionSpec(TransitionKind.CUT, 0), TransitionSpec(TransitionKind.DISSOLVE, 600),
     TransitionSpec(TransitionKind.FADE_TO_BLACK, 600)],
    ids=["cut", "dissolve", "fade-to-black"],
)
@pytest.mark.parametrize(
    "preview_content", ["none", "thumbnails", "editor"],
    ids=["automatic-preview", "thumbnail-only", "content-preview"],
)
def test_closing_image_preserves_outgoing_pixels_until_return_transition(
    tmp_path: Path, scene_workspace_factory, qt_object_owner: QObject, request,
    transition: TransitionSpec, preview_content: str,
) -> None:
    paths = ProfilePaths.from_roots(
        data_dir=tmp_path / "data", cache_dir=tmp_path / "cache", profile_id="image-return",
    )
    paths.ensure_dirs()
    workspace = scene_workspace_factory(paths, seed_names=_seed_names())
    workspace.documents.set_program_transition(transition)
    content_scene_id = workspace.documents.program_media_scene_id
    return_scene_id = _select_black_return_scene(workspace)
    engine = _create_native_transition_engine(tmp_path)
    ingress = ContentFrameIngressController(
        publisher_factory=SharedMemoryContentPublisher,
        canvas_width=_TRANSITION_CANVAS[0], canvas_height=_TRANSITION_CANVAS[1],
    )
    program = BgraEgress(*_TRANSITION_CANVAS, channel_id="solin-program")
    scene_ids = tuple(scene.id for scene in workspace.documents.document.scenes)
    thumbnails = (
        BgraEgress(160, 90 * len(scene_ids), channel_id="solin-thumbnails")
        if preview_content != "none" else None
    )
    # A scene window's feed runs beside the card atlas, at its own size.
    window_feed = (
        BgraEgress(320, 180, channel_id=scene_window_channel(content_scene_id))
        if preview_content == "thumbnails" else None
    )
    projection = ProjectionSession()
    content = ProgramContentController(
        projection, _FontManager(), ingress.submit_frame, lambda: ("", "", ""),
        media_epoch_sink=ingress.begin_presentation,
        image_transform_sink=ingress.set_image_transform,
        width=_TRANSITION_CANVAS[0], height=_TRANSITION_CANVAS[1],
        parent=qt_object_owner,
    )
    request.addfinalizer(content.close)
    controller = SceneRuntimeController(workspace, projection, engine=engine, parent=qt_object_owner)
    application = QCoreApplication.instance()
    assert application is not None
    probe = PixelWaitProbe()

    def green_on_air() -> bool:
        frame = probe.read_latest(program)
        return frame is not None and _program_pixel_matches(
            bgra_pixel(frame, frame.width // 2, frame.height // 2), bytes((0, 255, 0, 255)),
        )

    try:
        controller.set_content_ingress(ingress.descriptor)
        controller.set_program_egress(program.descriptor)
        controller.start_engine()
        assert _wait_for(
            lambda: controller.applied_scene(BusId.VIRTUAL_CAMERA) == return_scene_id,
            application=application, timeout=15,
        )
        if thumbnails is not None:
            assert engine.set_thumbnail_egress(
                thumbnails.descriptor, scene_ids, 160, 90, request_id="image-thumbnails",
                sequence=controller._next_sequence(), deadline_ms=10_000,
            ).result(15).applied
        if window_feed is not None:
            assert engine.set_thumbnail_egress(
                window_feed.descriptor, (content_scene_id,), 320, 180,
                request_id="image-scene-window", sequence=controller._next_sequence(),
                deadline_ms=10_000, channel_id=scene_window_channel(content_scene_id),
            ).result(15).applied
        projection.set_state({"type": "image"})
        image = QImage(160, 90, QImage.Format.Format_ARGB32)
        image.fill(QColor("#00ff00"))
        content.submit_frame(image)
        assert _wait_for(green_on_air, application=application)
        if preview_content == "editor":
            controller.set_preview_scene(content_scene_id)
            assert _wait_for(lambda: not controller._pending, application=application)
        if thumbnails is not None:
            assert thumbnails is not None
            assert _wait_for_pixel(
                thumbnails, x=80, y=scene_ids.index(content_scene_id) * 90 + 45,
                expected=bytes((0, 255, 0, 255)),
            ) is not None
        if window_feed is not None:
            assert _wait_for_pixel(
                window_feed, x=160, y=90, expected=bytes((0, 255, 0, 255)),
            ) is not None
        time.sleep(0.7)
        projection.update_image_transform((1.4, 0.4, 0.0), animate=True)
        assert _wait_for_pixel(
            program, x=2, y=_TRANSITION_CANVAS[1] // 2, expected=bytes((0, 0, 0, 255)),
        ) is not None
        with _record_program_centers(program) as samples:
            projection.reset_state()
            # Allow ingress to deliver idle's transparent frame while Qt has not
            # yet processed the asynchronous return Take acknowledgement.
            time.sleep(0.15)
            outgoing = tuple(samples)
            assert outgoing
            if transition.kind is not TransitionKind.CUT:
                # A fast preparation can finish synchronously while reset_state
                # is still on the Qt thread. A legitimate fade may already have
                # started, but cannot consume its green origin in 150 ms.
                assert all(pixel[1] > 20 for _, pixel in outgoing), (
                    f"Idle blank erased the image before its transition: {outgoing!r}"
                )
            assert _wait_for(
                lambda: controller.applied_scene(BusId.VIRTUAL_CAMERA) == return_scene_id
                and controller.applied_scene(BusId.MEDIA_WINDOWS) == return_scene_id
                and not controller._pending,
                application=application,
            )
            time.sleep(0.8)
        assert _program_pixel_matches(samples[-1][1], bytes((0, 0, 0, 255))), (
            f"Program did not finish its return to its selected base: {samples!r}"
        )
        if transition.kind is not TransitionKind.CUT:
            # Egress may repeat an earlier GPU readback, then publish a later
            # frame after the entire animation. Only assert delivery invariants
            # here; native shader phases and AUTO duration are tested separately.
            lowest_green = samples[0][1][1]
            for _, pixel in samples[1:]:
                green = pixel[1]
                assert green <= lowest_green + 6, (
                    f"The outgoing image reappeared during its fade: {samples!r}"
                )
                lowest_green = min(lowest_green, green)
        assert controller.applied_scene(BusId.VIRTUAL_CAMERA) != content_scene_id
        if thumbnails is not None:
            assert _wait_for_pixel(
                thumbnails, x=80, y=scene_ids.index(content_scene_id) * 90 + 45,
                expected=bytes((0, 0, 0, 255)),
            ) is not None
    finally:
        controller.close()
        content.close()
        ingress.close()
        program.close()
        if thumbnails is not None:
            thumbnails.close()
        if window_feed is not None:
            window_feed.close()


def test_a_source_still_shows_that_source_alone(
    tmp_path: Path, scene_workspace_factory, qt_object_owner: QObject,
) -> None:
    """A preset still renders the camera's own picture, not the scene around it."""
    paths = ProfilePaths.from_roots(
        data_dir=tmp_path / "data", cache_dir=tmp_path / "cache", profile_id="source-still",
    )
    paths.ensure_dirs()
    workspace = scene_workspace_factory(paths, seed_names=_seed_names())
    scene_id = workspace.documents.document.scenes[0].id
    magenta = SourceDefinition(
        id="still-subject", kind=SourceKind.COLOR, name="Subject",
        configuration=ColorSourceConfig(color="#FF00FFFF"),
    )
    # A small inset: the scene around it is not what the still must show.
    workspace.documents.add_source_layer(scene_id, magenta, SceneLayer(
        id="still-subject-layer", source_id=magenta.id, name="Subject",
        rect=NormalizedRect(x=0.7, y=0.7, width=0.2, height=0.2),
    ))
    engine = _create_native_transition_engine(tmp_path)
    still = BgraEgress(320, 180, channel_id=camera_still_channel(magenta.id))
    controller = SceneRuntimeController(workspace, ProjectionSession(), engine=engine, parent=qt_object_owner)
    application = QCoreApplication.instance()
    assert application is not None
    try:
        controller.start_engine()
        assert _wait_for(lambda: controller.engine_ready, application=application, timeout=15)
        assert engine.set_thumbnail_egress(
            still.descriptor, (magenta.id,), 320, 180, request_id="source-still",
            sequence=controller._next_sequence(), deadline_ms=10_000,
            channel_id=camera_still_channel(magenta.id),
        ).result(15).applied
        assert _wait_for_pixel(still, x=160, y=90, expected=bytes((255, 0, 255, 255))) is not None
        # A source no scene shows cannot be pictured.
        ghost = BgraEgress(320, 180, channel_id=camera_still_channel("ghost"))
        try:
            refused = engine.set_thumbnail_egress(
                ghost.descriptor, ("ghost",), 320, 180, request_id="ghost-still",
                sequence=controller._next_sequence(), deadline_ms=10_000,
                channel_id=camera_still_channel("ghost"),
            ).result(15)
            assert not refused.applied and refused.error_code == "camera_unavailable"
        finally:
            ghost.close()
    finally:
        controller.close()
        still.close()


def test_native_camera_only_take_uses_selected_track_without_frame_readiness(
    tmp_path: Path, scene_workspace_factory, qt_object_owner: QObject,
) -> None:
    paths = ProfilePaths.from_roots(
        data_dir=tmp_path / "data", cache_dir=tmp_path / "cache", profile_id="track-selection",
    )
    paths.ensure_dirs()
    workspace = scene_workspace_factory(paths, seed_names=_seed_names())
    base_scene_id = _select_black_return_scene(workspace)
    media_scene_id = "camera-only"
    workspace.documents.create_scene("Camera only", scene_id=media_scene_id)
    workspace.documents.add_layer(
        media_scene_id, replace(workspace.documents.document.scene(base_scene_id).layers[0], id="camera-only-layer"),
    )
    workspace.documents.set_program_media_scene(media_scene_id)
    engine = _create_native_transition_engine(tmp_path, withhold_video_readiness=True)
    projection = ProjectionSession()
    controller = SceneRuntimeController(workspace, projection, engine=engine, parent=qt_object_owner)
    app = QCoreApplication.instance()
    events = []
    unsubscribe = engine.subscribe(events.append)
    try:
        controller.start_engine()
        assert _wait_for(lambda: controller.applied_scene(BusId.VIRTUAL_CAMERA) == base_scene_id,
                         application=app, timeout=15)
        projection.set_state({"type": "video"})
        epoch = projection.presentation_session_id
        _, opened = engine.open_media(
            str(MEDIA_EXTRACT_FIXTURES / "video.mp4"), is_local_file=True, autoplay=False,
            content_media_epoch=epoch, request_id="camera-only-video", deadline_ms=4000,
        )
        assert opened.result(5).applied
        assert _wait_for(
            lambda: all(controller.applied_scene(bus) == media_scene_id for bus in BusId),
            application=app,
        ), (events, _engine_observation(engine))
        assert any(
            isinstance(event, MediaTrackSelectedEvent) and event.content_media_epoch == epoch and event.has_video
            for event in events
        )
        assert not any(isinstance(event, MediaPresentationReadyEvent) for event in events)
        assert engine.metrics.protocol_error_count == 0
    finally:
        controller.close()
        unsubscribe()


@pytest.mark.parametrize("autoplay", [True, False], ids=["playing", "paused"])
@pytest.mark.parametrize("return_kind", ["idle", "image"], ids=["base-return", "image-return"])
@pytest.mark.parametrize(
    "transition",
    [
        TransitionSpec(TransitionKind.CUT, 0),
        TransitionSpec(TransitionKind.DISSOLVE, 350),
        TransitionSpec(TransitionKind.FADE_TO_BLACK, 350),
    ],
    ids=["cut", "dissolve", "fade-to-black"],
)
def test_video_auto_switch_reaches_program_without_app_decoded_frames(
    tmp_path: Path,
    scene_workspace_factory,
    qt_object_owner: QObject,
    autoplay: bool,
    transition: TransitionSpec,
    return_kind: str,
    record_property,
) -> None:
    # Each clip has a persistent identity at its center and a changing corner.
    # A latest-frame observer can skip any 200 ms interval under render load;
    # verify identity and motion without requiring a particular playback phase.
    media_paths = []
    for cycle, color in enumerate(("#ff0000", "#0000ff")):
        path = tmp_path / f"video-{cycle}.gif"
        media_paths.append(path)
        images = [Image.new("RGB", (160, 90), color) for _ in range(80)]
        try:
            for index, image in enumerate(images):
                image.paste((index * 3,) * 3, (0, 0, 40, 30))
            images[0].save(path, save_all=True, append_images=images[1:], duration=200, loop=0)
        finally:
            for image in images:
                image.close()

    paths = ProfilePaths.from_roots(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        profile_id="video-route",
    )
    paths.ensure_dirs()
    workspace = scene_workspace_factory(paths, seed_names=_seed_names())
    workspace.documents.set_program_transition(transition)
    content_scene_id = workspace.documents.program_media_scene_id
    assert content_scene_id is not None
    return_scene_id = _select_black_return_scene(workspace)
    engine = _create_native_transition_engine(tmp_path)
    ingress = ContentFrameIngressController(
        publisher_factory=SharedMemoryContentPublisher,
        canvas_width=_TRANSITION_CANVAS[0], canvas_height=_TRANSITION_CANVAS[1],
    )
    program = BgraEgress(*_TRANSITION_CANVAS, channel_id="solin-program")
    scene_ids = tuple(scene.id for scene in workspace.documents.document.scenes)
    thumbnails = BgraEgress(160, 90 * len(scene_ids), channel_id="solin-thumbnails")
    projection = ProjectionSession()
    unsubscribe_projection = projection.subscribe(
        lambda: ingress.begin_presentation(projection.presentation_session_id)
    )
    controller = SceneRuntimeController(workspace, projection, engine=engine, parent=qt_object_owner)
    events: list[object] = []
    errors: list[str] = []
    fallbacks: list[str] = []
    unsubscribe_engine = engine.subscribe(events.append)
    controller.engine_error.connect(errors.append)
    controller.transition_fallback.connect(fallbacks.append)
    application = QCoreApplication.instance()
    assert application is not None
    probe = PixelWaitProbe()
    close_latencies_ms: list[float] = []
    destination_latencies_ms: list[float] = []

    def program_is_color(expected: bytes, after_sequence: int) -> bool:
        frame = probe.read_latest(program)
        return frame is not None and frame.sequence > after_sequence and _program_pixel_matches(
            bgra_pixel(frame, frame.width // 2, frame.height // 2),
            expected,
        )

    def observation() -> str:
        return pformat(
            {
                "errors": errors,
                "fallbacks": fallbacks,
                "events": events[-10:],
                "program": probe.observation(),
                "desired": controller.desired_scenes,
                "applied": controller.applied_scenes,
                "engine": _engine_observation(engine),
            },
            width=120,
        )

    try:
        controller.set_content_ingress(ingress.descriptor)
        controller.set_program_egress(program.descriptor)
        controller.start_engine()
        assert _wait_for(
            lambda: controller.applied_scene(BusId.VIRTUAL_CAMERA) == return_scene_id,
            application=application,
            timeout=15,
        ), observation()

        assert engine.set_thumbnail_egress(
            thumbnails.descriptor, scene_ids, 160, 90, request_id="video-thumbnails",
            sequence=controller._next_sequence(), deadline_ms=10_000,
        ).result(15).applied

        for cycle, path in enumerate(media_paths):
            before_image = program.channel_sequence()
            projection.set_state({"type": "image", "title": f"Image {cycle}"})
            previous_image = QImage(160, 90, QImage.Format.Format_ARGB32)
            previous_image.fill(QColor("#00ff00"))
            ingress.submit_frame(previous_image)
            assert _wait_for(
                lambda boundary=before_image: (
                    controller.applied_scene(BusId.VIRTUAL_CAMERA) == content_scene_id
                    and program_is_color(bytes((0, 255, 0, 255)), boundary)
                ),
                application=application,
            ), observation()

            before_open = program.channel_sequence()
            ingress_sequence = getattr(ingress._publisher, "_sequence", 0)
            # Match MediaProjectionController: commit presentation identity first,
            # immediately queue open_media next, without pumping Qt between them.
            # An ingress wait here blocks the decoder queued behind preparation.
            expected = bytes((0, 0, 255, 255)) if cycle == 0 else bytes((255, 0, 0, 255))
            with _record_program_centers(program) as entry_samples:
                projection.set_state({"type": "video", "title": f"Video {cycle}"})
                source_id, opened = engine.open_media(
                    str(path),
                    content_media_epoch=projection.presentation_session_id,
                    is_local_file=True,
                    autoplay=autoplay,
                    request_id=f"video-open-{cycle}",
                    deadline_ms=4000,
                )
                assert opened.result(5).applied
                assert _wait_for(
                    lambda current_path=str(path), current_source_id=source_id: any(
                        isinstance(event, MediaPlaybackEvent)
                        and event.state.source_id == current_source_id
                        and event.state.slot == 0 and event.state.path == current_path
                        and event.state.state
                        is (MediaPlaybackState.PLAYING if autoplay else MediaPlaybackState.PAUSED)
                        for event in events
                    ),
                    application=application,
                ), observation()
                assert _wait_for(
                    lambda: (
                        controller.applied_scene(BusId.VIRTUAL_CAMERA) == content_scene_id
                        and controller.applied_scene(BusId.MEDIA_WINDOWS) == content_scene_id
                    ),
                    application=application,
                ), observation()
                if not autoplay:
                    assert _wait_for(
                        lambda expected=expected, boundary=before_open: program_is_color(
                            expected, boundary,
                        ),
                        application=application,
                    ), f"Paused video never published its first frame: {observation()}"
                    assert (
                        engine.control_media(
                            MediaControlAction.PLAY,
                            request_id=f"video-play-{cycle}",
                            deadline_ms=4000,
                        )
                        .result(5)
                        .applied
                    )
                assert _wait_for(
                    lambda expected=expected, boundary=before_open: program_is_color(
                        expected, boundary,
                    ),
                    application=application,
                ), observation()
                assert _wait_for(
                    lambda current_path=str(path), current_source_id=source_id: any(
                        isinstance(event, MediaPlaybackEvent)
                        and event.state.source_id == current_source_id
                        and event.state.slot == 0 and event.state.path == current_path
                        and event.state.state is MediaPlaybackState.PLAYING
                        and event.state.position_ms > 800 and not event.state.error_code
                        for event in events
                    ), application=application,
                ), observation()

                animation_origin: bytes | None = None

                def animation_changed(expected=expected) -> bool:
                    nonlocal animation_origin
                    frame = probe.read_latest(program)
                    if frame is None or not _program_pixel_matches(
                        bgra_pixel(frame, frame.width // 2, frame.height // 2), expected,
                    ):
                        return False
                    pixel = bgra_pixel(frame, frame.width // 8, frame.height // 8)
                    if animation_origin is None:
                        animation_origin = pixel
                    # Exclude limited-range conversion rounding from the motion check.
                    return abs(pixel[0] - animation_origin[0]) > 12

                assert _wait_for(animation_changed, application=application), observation()
                assert getattr(ingress._publisher, "_sequence", 0) == ingress_sequence
            if transition.kind is TransitionKind.DISSOLVE:
                # Egress is a latest-frame mirror: a consumer may miss the
                # entire 350 ms interval under software rendering. Native
                # controlled-progress tests qualify the shader phases, and
                # engine tests qualify AUTO mode and the configured duration.
                # Every delivered dissolve picture must still contain the
                # outgoing image, the prepared video, or their mixture.
                assert all(
                    pixel[1] + max(pixel[0], pixel[2]) >= 240
                    for _, pixel in entry_samples
                ), f"Image faded to an empty decoder: {entry_samples!r}"
            elif transition.kind is TransitionKind.FADE_TO_BLACK:
                # Fade-to-black may deliver only its midpoint and endpoints.
                # Its phases must never mix the incoming and outgoing colors.
                assert all(
                    pixel[1] <= 6 or max(pixel[0], pixel[2]) <= 6
                    for _, pixel in entry_samples
                ), f"Fade-to-black mixed both presentations: {entry_samples!r}"
            assert errors == [], observation()
            assert fallbacks == [], observation()
            assert _wait_for_pixel(
                thumbnails, x=80, y=scene_ids.index(content_scene_id) * 90 + 45,
                expected=expected,
            ) is not None

            with _record_program_centers(program) as samples:
                close_started_at = time.monotonic()
                assert (
                    engine.control_media(
                        MediaControlAction.CLOSE,
                        source_id=source_id,
                        request_id=f"video-close-{cycle}",
                        deadline_ms=4000,
                    )
                    .result(5)
                    .applied
                )
                close_latencies_ms.append((time.monotonic() - close_started_at) * 1000)
                # IPC and Qt reconciliation are asynchronous. Observe the closed
                # content scene before the return Take can hide an invalid swap.
                time.sleep(0.15)
                outgoing = tuple(samples)
                assert outgoing and all(
                    pixel[1] <= 6 and max(pixel[0], pixel[2]) >= 240
                    for _, pixel in outgoing
                ), f"Closing transport discarded the outgoing video picture: {outgoing!r}"
                destination_started_at = time.monotonic()
                if return_kind == "image":
                    projection.set_state({"type": "image", "title": "Next image"})
                    next_image = QImage(160, 90, QImage.Format.Format_ARGB32)
                    next_image.fill(QColor("#ff00ff"))
                    ingress.submit_frame(next_image)
                    destination_scene_id = content_scene_id
                else:
                    projection.reset_state()
                    destination_scene_id = return_scene_id
                assert _wait_for(
                    lambda destination_scene_id=destination_scene_id: (
                        controller.applied_scene(BusId.VIRTUAL_CAMERA) == destination_scene_id
                        and controller.applied_scene(BusId.MEDIA_WINDOWS) == destination_scene_id
                        and not controller._pending
                    ),
                    application=application,
                ), observation()
                if return_kind == "image":
                    assert _wait_for(
                        lambda: any(pixel[0] >= 240 and pixel[2] >= 240 for _, pixel in tuple(samples)),
                        application=application,
                    ), observation()
                destination_latencies_ms.append((time.monotonic() - destination_started_at) * 1000)
                time.sleep(transition.duration_ms / 1000 + 0.1)
            assert samples, observation()
            assert all(pixel[1] <= max(pixel[0], pixel[2]) + 6 for _, pixel in samples), (
                f"The previous green image reappeared while closing video: {samples!r}"
            )
            assert _wait_for_pixel(
                thumbnails, x=80, y=scene_ids.index(content_scene_id) * 90 + 45,
                expected=bytes((255, 0, 255, 255)) if return_kind == "image" else bytes((0, 0, 0, 255)),
            ) is not None
            events.clear()
        record_property("media_close_ms", ",".join(f"{value:.3f}" for value in close_latencies_ms))
        record_property(
            "destination_commit_ms",
            ",".join(f"{value:.3f}" for value in destination_latencies_ms),
        )
    finally:
        controller.close()
        unsubscribe_projection()
        unsubscribe_engine()
        ingress.close()
        program.close()
        thumbnails.close()


@pytest.mark.parametrize("autoplay", [True, False], ids=["playing", "paused"])
def test_slow_native_video_loading_preserves_image_then_updates_every_bus(
    tmp_path: Path, scene_workspace_factory, qt_object_owner: QObject, autoplay: bool, monkeypatch,
) -> None:
    from http.server import BaseHTTPRequestHandler
    from threading import Thread
    from tests._http import ThreadingLoopbackHTTPServer

    path = tmp_path / "slow-video.gif"
    images = [Image.new("RGB", (160, 90), (255 - index % 2, 0, 0)) for index in range(40)]
    try:
        images[0].save(path, save_all=True, append_images=images[1:], duration=200, loop=0)
    finally:
        for image in images:
            image.close()
    payload = path.read_bytes()
    requested = Event()
    release = Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requested.set()
            if not release.wait(10):
                self.send_error(503)
                return
            start = int(self.headers.get("Range", "bytes=0-").split("=")[1].split("-")[0])
            if start >= len(payload):
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{len(payload)}")
                self.end_headers()
                return
            body = payload[start:]
            self.send_response(206 if start else 200)
            self.send_header("Content-Type", "image/gif")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Accept-Ranges", "bytes")
            if start:
                self.send_header("Content-Range", f"bytes {start}-{len(payload) - 1}/{len(payload)}")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = ThreadingLoopbackHTTPServer(Handler)
    server_thread = Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    paths = ProfilePaths.from_roots(data_dir=tmp_path / "data", cache_dir=tmp_path / "cache",
                                   profile_id="slow-video-route")
    paths.ensure_dirs()
    workspace = scene_workspace_factory(paths, seed_names=_seed_names())
    workspace.documents.set_program_transition(TransitionSpec(TransitionKind.DISSOLVE, 350))
    content_scene_id = workspace.documents.program_media_scene_id
    engine = _create_native_transition_engine(tmp_path)
    ingress = ContentFrameIngressController(publisher_factory=SharedMemoryContentPublisher,
                                           canvas_width=_TRANSITION_CANVAS[0],
                                           canvas_height=_TRANSITION_CANVAS[1])
    program = BgraEgress(*_TRANSITION_CANVAS, channel_id="solin-program")
    projection = ProjectionSession()
    unsubscribe = projection.subscribe(lambda: ingress.begin_presentation(projection.presentation_session_id))
    controller = SceneRuntimeController(workspace, projection, engine=engine, parent=qt_object_owner)
    application = QCoreApplication.instance()
    errors = []
    controller.engine_error.connect(errors.append)
    events = []
    unsubscribe_engine = engine.subscribe(events.append)
    takes = []
    take = engine.take_prepared

    def record_take(prepared, **kwargs):
        takes.append(prepared.bus_id)
        return take(prepared, **kwargs)

    monkeypatch.setattr(engine, "take_prepared", record_take)

    def is_color(output, expected):
        frame = output.read_latest()
        return frame is not None and _program_pixel_matches(bgra_pixel(frame, 160, 90), expected)

    try:
        controller.set_content_ingress(ingress.descriptor)
        controller.set_program_egress(program.descriptor)
        controller.start_engine()
        assert _wait_for(lambda: bool(controller.applied_scenes), application=application, timeout=15)
        projection.set_state({"type": "image", "title": "Outgoing image"})
        image = QImage(160, 90, QImage.Format.Format_ARGB32)
        image.fill(QColor("#00ff00"))
        ingress.submit_frame(image)
        assert _wait_for(lambda: is_color(program, bytes((0, 255, 0, 255))), application=application)
        assert _wait_for(lambda: not controller._pending, application=application)
        image_takes = len(takes)
        projection.set_state({"type": "video", "title": "Slow video"})
        _source_id, opened = engine.open_media(
            f"http://127.0.0.1:{server.server_port}/video.gif", is_local_file=False,
            autoplay=autoplay, content_media_epoch=projection.presentation_session_id,
            request_id="slow-video-open", deadline_ms=4000,
        )
        assert opened.result(5).applied
        assert _wait_for(requested.is_set, application=application)
        # Real loading outlasts the one-second Take budget. Keep Qt, IPC and the
        # native renderer running while the origin deliberately withholds bytes.
        loading_until = time.monotonic() + 1.3
        assert _wait_for(lambda: time.monotonic() >= loading_until, application=application, timeout=2)
        assert is_color(program, bytes((0, 255, 0, 255)))
        assert len(takes) == image_takes, (takes, errors)
        assert errors == []
        release.set()
        assert _wait_for(lambda: is_color(program, bytes((0, 0, 255, 255))),
                         application=application, timeout=5), (
            errors, controller._failed_takes, controller.applied_scenes,
        )
        assert not controller._pending
        assert all(controller.applied_scene(bus) == content_scene_id for bus in BusId)
        assert takes[image_takes:] == [BusId.VIRTUAL_CAMERA, BusId.MEDIA_WINDOWS, BusId.EDITOR]
        ready = [event for event in events if isinstance(event, MediaPresentationReadyEvent)]
        assert len(ready) == 1 and ready[0].content_media_epoch == projection.presentation_session_id
        assert errors == []
    finally:
        release.set()
        controller.close()
        unsubscribe()
        unsubscribe_engine()
        ingress.close()
        program.close()
        server.shutdown()
        server.server_close()
        server_thread.join(5)


@pytest.mark.parametrize("autoplay", [True, False], ids=["playing", "paused"])
def test_replacing_native_video_preserves_the_outgoing_picture_during_dissolve(
    tmp_path: Path, autoplay: bool, record_property,
) -> None:
    paths = []
    for name, colors in (("red", ("#ff0000", "#fe0000")), ("blue", ("#0000ff", "#0000fe"))):
        path = tmp_path / f"{name}.gif"
        images = [Image.new("RGB", (160, 90), colors[index % 2]) for index in range(40)]
        try:
            images[0].save(path, save_all=True, append_images=images[1:], duration=200, loop=0)
        finally:
            for image in images:
                image.close()
        paths.append(path)
    engine = _create_native_transition_engine(tmp_path)
    program = BgraEgress(*_TRANSITION_CANVAS, channel_id="solin-program")
    document, scene = _content_document()
    sequence = 1
    take_latencies_ms = []

    def prepare(epoch: int, bus: BusId):
        nonlocal sequence
        sequence += 1
        return engine.prepare_scene(
            bus, scene.id, document_revision=document.revision,
            transition=TransitionSpec(TransitionKind.DISSOLVE, 600),
            content_media_epoch=epoch, content_source_kind=ContentSourceKind.NATIVE_MEDIA,
            request_id=f"video-replacement-prepare-{sequence}", sequence=sequence,
            deadline_ms=4000,
        ).result(5)

    def take(prepared):
        nonlocal sequence
        sequence += 1
        started = time.monotonic()
        assert engine.take_prepared(
            prepared, request_id=f"video-replacement-take-{sequence}",
            sequence=sequence, deadline_ms=4000,
        ).result(5).applied
        take_latencies_ms.append((time.monotonic() - started) * 1000)

    def is_color(color: bytes):
        frame = program.read_latest()
        return frame is not None and _program_pixel_matches(
            bgra_pixel(frame, frame.width // 2, frame.height // 2), color,
        )

    try:
        engine.start(session_id="native-video-replacement", deadline_ms=10_000).result(15)
        assert engine.hydrate(
            SceneEngineSnapshot(
                session_id="native-video-replacement", sequence=sequence, document=document,
                active_scenes=tuple((bus, scene.id) for bus in BusId),
                render_enabled=tuple((bus, True) for bus in BusId),
                output_enabled=tuple((bus, False) for bus in BusId),
                program_egress=program.descriptor,
            ),
            request_id="native-video-replacement-hydrate", deadline_ms=10_000,
        ).result(15).applied
        _source_id, opened = engine.open_media(
            str(paths[0]), is_local_file=True, content_media_epoch=1,
            request_id="native-video-first", deadline_ms=4000,
        )
        assert opened.result(5).applied
        for bus in (BusId.VIRTUAL_CAMERA, BusId.MEDIA_WINDOWS, BusId.EDITOR):
            take(prepare(1, bus))
        assert _wait_for(lambda: is_color(bytes((0, 0, 255, 255))))
        # Preparation precedes opening on the ordered stream, as in production.
        prepared = prepare(2, BusId.VIRTUAL_CAMERA)
        with _record_program_centers(program) as samples:
            _source_id, opened = engine.open_media(
                str(paths[1]), is_local_file=True, autoplay=autoplay, content_media_epoch=2,
                request_id="native-video-second", deadline_ms=4000,
            )
            assert opened.result(5).applied
            time.sleep(0.1)
            assert samples and all(pixel[2] >= 240 and pixel[0] <= 6 for _, pixel in samples)
            take(prepared)
            for bus in (BusId.MEDIA_WINDOWS, BusId.EDITOR):
                take(prepare(2, bus))
            assert _wait_for(lambda: any(
                _program_pixel_matches(pixel, bytes((255, 0, 0, 255)))
                for _, pixel in tuple(samples)
            ))
        # This latest-frame observer can miss the entire dissolve while native
        # rendering continues. Controlled-progress native readback qualifies
        # its intermediate phases; here every delivered picture must preserve
        # the outgoing video, the incoming video, or their mixture.
        assert all(pixel[0] + pixel[2] >= 230 for _, pixel in samples), samples
        record_property("native_presentation_take_ms", ",".join(f"{value:.3f}" for value in take_latencies_ms))
    finally:
        engine.stop()
        program.close()


@pytest.mark.parametrize("local", [True, False], ids=["local", "http"])
@pytest.mark.parametrize("autoplay", [True, False], ids=["playing", "paused"])
def test_retired_native_presentations_unload_inputs_and_release_scenes(
    tmp_path: Path, local: bool, autoplay: bool,
) -> None:
    """Observe native destruction, not just Python bookkeeping or noisy RSS."""

    path = tmp_path / "retirement.gif"
    images = [Image.new("RGB", (160, 90), "red") for _ in range(40)]
    try:
        for index, image in enumerate(images):
            image.putpixel((0, 0), (0, 0, index * 6))  # retain distinct GIF frames
        images[0].save(path, save_all=True, append_images=images[1:], duration=100, loop=0)
    finally:
        for image in images:
            image.close()
    # Native libobs belongs in a separate process, including its weak references.
    script = tmp_path / "native_retirement.py"
    script.write_text(textwrap.dedent('''
        import sys
        import time
        from http.server import BaseHTTPRequestHandler
        from pathlib import Path
        from queue import SimpleQueue
        from threading import Event, Thread
        from uuid import uuid4
        from pylibobs._ffi import ffi, get_lib
        from solin.core.media.obs_runtime import ObsRuntime
        from solin.core.media.obs_source_render import render_source_to_bgra
        from solin.core.scenes.ipc_protocol import SceneIpcEnvelope
        from solin.core.scenes.libobs_sidecar import LibobsSidecarEngine

        from tests._http import ThreadingLoopbackHTTPServer

        lib = get_lib()
        get_weak = ffi.cast(
            "obs_weak_source_t *(*)(obs_source_t *)", lib.obs_source_get_weak_source,
        )
        engine = LibobsSidecarEngine(runtime_factory=ObsRuntime)
        sequence = 0
        weak_refs = []
        buses = ("virtual_camera", "media_windows", "editor")
        local = sys.argv[2] == "True"
        autoplay = sys.argv[3] == "True"
        server = None
        server_thread = None
        path = sys.argv[1]
        if not local:
            payload = Path(path).read_bytes()
            class Handler(BaseHTTPRequestHandler):
                protocol_version = "HTTP/1.1"

                def do_GET(self):
                    start, end = 0, len(payload) - 1
                    byte_range = self.headers.get("Range")
                    if byte_range:
                        first, last = byte_range.removeprefix("bytes=").split("-", 1)
                        start = int(first)
                        if last:
                            end = min(int(last), end)
                    self.send_response(206 if byte_range else 200)
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Type", "image/gif")
                    self.send_header("Content-Length", str(end - start + 1))
                    if byte_range:
                        self.send_header("Content-Range", f"bytes {start}-{end}/{len(payload)}")
                    self.end_headers()
                    self.wfile.write(payload[start:end + 1])

                def log_message(self, *_args):
                    pass
            server = ThreadingLoopbackHTTPServer(Handler)
            server_thread = Thread(target=server.serve_forever, daemon=True)
            server_thread.start()
            path = f"http://127.0.0.1:{server.server_port}/{Path(path).name}"

        def capture(source, *, canvas_width, canvas_height):
            # Observe pixels in the native render phase, as production egresses do.
            # The control thread must not contend for the Cocoa graphics context.
            result = SimpleQueue()
            sampled = Event()

            def sample(_width, _height):
                if sampled.is_set():
                    return
                sampled.set()
                try:
                    result.put(render_source_to_bgra(
                        source, 160, 90,
                        canvas_width=canvas_width, canvas_height=canvas_height,
                    ))
                except Exception as error:  # noqa: BLE001 - report native callback errors to the test
                    result.put(error)

            callback = engine._runtime.ob.add_main_render_callback(sample)
            try:
                frame = result.get(timeout=4)
                if isinstance(frame, Exception):
                    raise frame
                return frame
            finally:
                engine._runtime.ob.remove_main_render_callback(callback)

        def assert_picture(source):
            frame = capture(source, canvas_width=160, canvas_height=90)
            assert frame is not None, "Retired picture is no longer drawable"
            data, stride = frame
            pixel = data[45 * stride + 80 * 4:45 * stride + 80 * 4 + 4]
            assert pixel[0] < 8 and pixel[1] < 8 and pixel[2] > 245 and pixel[3] == 255, pixel

        def send(kind, payload=None):
            global sequence
            sequence += 1
            result = engine.handle(SceneIpcEnvelope(
                message_type=kind, request_id=f"retire-{sequence}",
                session_id="native-retirement", process_generation="native-retirement",
                sequence=sequence, document_revision=0,
                deadline_monotonic_ms=int(time.monotonic() * 1000) + 4000,
                payload=payload or {},
            ))
            assert result.message_type != "error", result
            assert result.payload.get("applied", True), result
            return result

        try:
            send("hello")
            send("hydrate", {"document": {
                "sources": [{"id": "solin.content.current", "type": "solin_content",
                             "configuration": {"mode": "presentation"}}],
                "scenes": [{"id": "idle", "layers": []}, {"id": "content", "layers": [{
                    "id": "picture", "source_id": "solin.content.current",
                }]}],
            }, "active_scenes": dict.fromkeys(buses, "idle")})
            previous = []
            for epoch in range(1, 7):
                source_id = uuid4().hex
                send("open_media", {
                    "source_id": source_id, "path": path, "autoplay": autoplay,
                    "is_local_file": local, "content_media_epoch": epoch,
                })
                for bus in buses:
                    prepared = send("prepare_scene", {
                        "bus_id": bus, "scene_id": "content",
                        "content_media_epoch": epoch, "content_source_kind": "native_media",
                        "transition": {"kind": "cut", "duration_ms": 0},
                    })
                    send("take_prepared", {
                        "bus_id": bus,
                        "preparation_token": prepared.payload["preparation_token"],
                    })
                deadline = time.monotonic() + 4
                while previous and not all(lib.obs_weak_source_expired(weak) for weak in previous):
                    assert time.monotonic() < deadline, (
                        "Retired native scene/decoder is still alive",
                        [bool(lib.obs_weak_source_expired(weak)) for weak in previous],
                        [[(key, scene.as_source().showing)
                          for key, scene in presentation.scenes.items()]
                         for presentation in engine._scene_graph._retired_presentations],
                        len(engine._retired_media_sources),
                    )
                    # This headless output needs its own render, like a room display.
                    capture(
                        engine._projection_route._transition,
                        canvas_width=1920, canvas_height=1080,
                    )
                    time.sleep(.02)
                    send("ping")
                graph = engine._scene_graph
                media = engine._media_source.source
                assert media.media_duration > 0, "Input never became ready"
                assert_picture(media)
                previous = [get_weak(media._ptr)] + [
                    get_weak(graph._scenes["content"].as_source()._ptr)
                ]
                weak_refs.extend(previous)
                assert not any(lib.obs_weak_source_expired(weak) for weak in previous)
                send("control_media", {"action": "close", "source_id": source_id})
                deadline = time.monotonic() + 4
                while media.media_duration != 0:
                    assert time.monotonic() < deadline, "Closed presentation still owns its decoder/input"
                    time.sleep(.02)
                # The same native source remains borrowed; only its input is gone.
                assert graph.content_source is media
                for _ in range(5):
                    assert_picture(media)
                    time.sleep(.02)
                assert not lib.obs_weak_source_expired(previous[0])
                for bus in buses:
                    prepared = send("prepare_scene", {
                        "bus_id": bus, "scene_id": "idle",
                        "transition": {"kind": "cut", "duration_ms": 0},
                    })
                    send("take_prepared", {
                        "bus_id": bus,
                        "preparation_token": prepared.payload["preparation_token"],
                    })
                assert media.media_duration == 0
                assert_picture(media)
            engine.shutdown()
            assert all(lib.obs_weak_source_expired(weak) for weak in weak_refs)
        finally:
            for weak in weak_refs:
                lib.obs_weak_source_release(weak)
            engine.shutdown()
            if server is not None:
                server.shutdown()
                server.server_close()
                server_thread.join(timeout=2)
    '''), encoding="utf-8")
    try:
        result = subprocess.run(
            [sys.executable, str(script), str(path), str(local), str(autoplay)],
            env=checkout_python_env(),
            capture_output=True, text=True,
            errors="replace", timeout=45,
        )
    except subprocess.TimeoutExpired as error:
        pytest.fail(f"Native retirement timed out: {error.stdout!r}\n{error.stderr!r}")
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    "retained_kind",
    ["image", "idle"],
    ids=["image-shm", "idle-shm"],
)
def test_return_to_cached_content_never_publishes_the_previous_presentation(
    retained_kind: str,
    record_property,
) -> None:
    engine = create_libobs_scene_engine()
    ingress = ContentFrameIngressController(
        publisher_factory=SharedMemoryContentPublisher,
        maximum_fps=30,
        canvas_width=1920,
        canvas_height=1080,
    )
    descriptor = ingress.descriptor
    preview = BgraEgress(1920, 1080, channel_id="solin-preview")
    program = BgraEgress(1920, 1080, channel_id="solin-program")
    document, content_scene = _content_document()
    away_scene = next(
        scene
        for scene in document.scenes
        if len(scene.layers) == 1 and scene.layers[0].source_id == NO_SIGNAL_SOURCE_ID
    )
    retained = QImage(1280, 720, QImage.Format.Format_ARGB32)
    retained.fill(QColor("#20d020" if retained_kind == "idle" else "#e02020"))
    retained_frame = retained
    next_image = QImage(1280, 720, QImage.Format.Format_ARGB32)
    next_image.fill(QColor("#0000ff"))
    retained_pixel = (
        bytes((0x20, 0xD0, 0x20, 0xFF))
        if retained_kind == "idle"
        else bytes((0x20, 0x20, 0xE0, 0xFF))
    )
    events: list[object] = []
    program_ready = Event()

    def on_engine_event(event: object) -> None:
        events.append(event)
        if (
            isinstance(event, FrameEgressReadyEvent)
            and event.channel_id == program.descriptor.channel_id
            and event.generation == program.descriptor.generation
            and event.handle_token == program.descriptor.handle_token
        ):
            program_ready.set()

    unsubscribe = engine.subscribe(on_engine_event)
    prepare_latencies: list[float] = []
    take_latencies: list[float] = []
    program_probe = PixelWaitProbe()
    sequence = 1

    def prepare(
        scene_id: str,
        *,
        record_latency: bool = False,
        content_media_epoch: int | None = None,
    ):
        nonlocal sequence
        sequence += 1
        started_at = time.monotonic()
        prepared = engine.prepare_scene(
            BusId.VIRTUAL_CAMERA,
            scene_id,
            transition=TransitionSpec(TransitionKind.CUT, 0),
            document_revision=document.revision,
            request_id=f"cached-content-prepare-{sequence}",
            sequence=sequence,
            deadline_ms=10_000,
            content_media_epoch=content_media_epoch,
        ).result(15)
        if record_latency:
            prepare_latencies.append((time.monotonic() - started_at) * 1_000)
        return prepared

    def take(prepared) -> None:
        nonlocal sequence
        sequence += 1
        started_at = time.monotonic()
        assert (
            engine.take_prepared(
                prepared,
                request_id=f"cached-content-take-{sequence}",
                sequence=sequence,
                deadline_ms=10_000,
            )
            .result(15)
            .applied
        )
        if prepared.scene_id == content_scene.id:
            take_latencies.append((time.monotonic() - started_at) * 1000)

    def program_matches(match: Callable[[BgraFrame, int, int], bool]) -> bool:
        frame = program_probe.read_latest(program)
        return frame is not None and match(frame, frame.width // 2, frame.height // 2)

    def is_blue(pixel: bytes) -> bool:
        return _program_pixel_matches(pixel, bytes((0xFF, 0, 0, 0xFF)))

    def is_black_to_blue(pixel: bytes) -> bool:
        return pixel[1] <= 6 and pixel[2] <= 6 and pixel[3] == 0xFF

    try:
        capabilities = engine.start(
            session_id="libobs-cached-content-return", deadline_ms=10_000
        ).result(15)
        assert capabilities.hardware_compositing
        ingress.begin_presentation(1)
        ingress.submit_frame(retained_frame)
        publisher = ingress._publisher
        assert publisher is not None
        assert _wait_for(lambda: int(getattr(publisher, "_sequence", 0)) > 0), (
            "Initial retained presentation was not published"
        )
        assert (
            engine.hydrate(
                SceneEngineSnapshot(
                    session_id="libobs-cached-content-return",
                    sequence=sequence,
                    document=document,
                    active_scenes=tuple((bus_id, content_scene.id) for bus_id in BusId),
                    render_enabled=tuple((bus_id, True) for bus_id in BusId),
                    output_enabled=tuple(
                        (bus_id, bus_id is BusId.MEDIA_WINDOWS) for bus_id in BusId
                    ),
                    content_ingress=descriptor,
                    preview_egress=preview.descriptor,
                    program_egress=program.descriptor,
                ),
                request_id="cached-content-hydrate",
                deadline_ms=10_000,
            )
            .result(15)
            .applied
        )
        assert program_ready.wait(15), pformat({
            "stage": "program egress readiness",
            "descriptor": asdict(program.descriptor),
            "events": events,
            "program": program_probe.observation(),
            "engine": _engine_observation(engine),
        }, width=120)

        take(prepare(content_scene.id, content_media_epoch=1))
        for cycle in range(3):
            if cycle:
                ingress.begin_presentation(cycle * 2 + 1)
                ingress.submit_frame(retained_frame)
                take(prepare(content_scene.id, content_media_epoch=cycle * 2 + 1))
            assert _wait_for(
                lambda: program_matches(
                    lambda frame, x, y: _program_pixel_matches(
                        bgra_pixel(frame, x, y), retained_pixel
                    )
                )
            ), pformat({
                "stage": "retained program presentation", "cycle": cycle,
                "expected_pixel": retained_pixel.hex(),
                "program": program_probe.observation(),
                "ingress": _image_framing_ingress_observation(ingress),
                "engine": _engine_observation(engine),
            }, width=120)

            take(prepare(away_scene.id))
            assert _wait_for(
                lambda: program_matches(
                    lambda frame, x, y: _program_pixel_matches(
                        bgra_pixel(frame, x, y), bytes((0, 0, 0, 0xFF))
                    )
                )
            ), events

            # Production auto switch starts preparing Program as soon as the
            # presentation identity changes. The first pixels are published by
            # the content controller in the same turn, but the sidecar still has
            # to retire the previous presentation before those pixels are safe
            # to expose. Waiting for Preview to finish that transition here
            # hides the race seen by the application.
            ingress.begin_presentation(cycle * 2 + 2)
            ingress.submit_frame(next_image)
            assert ingress.descriptor == descriptor

            with _record_program_centers(program) as samples:
                # Delaying or draining the Qt loop here masks the race. Take
                # immediately after preparation, as production auto switch does.
                prepared = prepare(
                    content_scene.id,
                    record_latency=True,
                    content_media_epoch=cycle * 2 + 2,
                )
                take(prepared)
                assert _wait_for(lambda: any(is_blue(pixel) for _, pixel in tuple(samples))), (
                    cycle,
                    samples,
                    events,
                )
                time.sleep(0.1)
            assert samples, "Program emitted no frames during the cached return"
            assert all(is_black_to_blue(pixel) for _, pixel in samples), (
                f"cached {retained_kind} reappeared on return {cycle}: {samples!r}"
            )
            sequences = [frame_sequence for frame_sequence, _ in samples]
            assert sequences == sorted(set(sequences)), (
                f"Program egress sequence regressed or repeated: {sequences!r}"
            )
        assert prepare_latencies and max(prepare_latencies) < 1_500, prepare_latencies
        assert take_latencies and max(take_latencies) < 1_500, take_latencies
        record_property("content_presentation_take_ms", ",".join(f"{value:.3f}" for value in take_latencies))
    finally:
        ingress.close()
        preview.close()
        program.close()
        unsubscribe()
        engine.stop()


def _run_native_readback(scenario: str) -> None:
    # libobs, its plugins and registered source types have process-wide state.
    # Give each scenario the same lifetime boundary as the production sidecar.
    result = subprocess.run(
        [sys.executable, "-c", (
            f"from {__name__} import {scenario}; {scenario}()"
        )],
        env=checkout_python_env(),
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("arrangement", ["flat", "nested"])
def test_unified_content_modes_transition_and_restart_in_the_same_scene(
    tmp_path: Path, arrangement: str,
) -> None:
    from tests.integration.native import test_native_idle_screen as native

    if any(mark.name == "skipif" and mark.args[0] for mark in native.pytestmark):
        pytest.skip("Native libobs and FFmpeg fixture tools required")
    result = subprocess.run(
        [sys.executable, "-B", "-X", "faulthandler", "-c", (
            "import sys; from pathlib import Path; "
            f"from {__name__} import _assert_unified_content_modes; "
            "_assert_unified_content_modes(Path(sys.argv[1]), sys.argv[2])"
        ), str(tmp_path), arrangement],
        capture_output=True, text=True, errors="replace", timeout=45, check=False,
        env=checkout_python_env(),
        cwd=REPO_ROOT,
    )
    assert result.returncode == 0, (result.stdout + result.stderr)[-16000:]
    report = json.loads((tmp_path / "unified-metrics.json").read_text(encoding="utf-8"))
    assert report["samples"] == 8
    assert report["retired_idle_owners"] == 8
    assert all(1 <= count <= 2 for count in report["steady_native_decoders"])
    assert report["native_decoders_before_runtime_shutdown"] == 0
    print("NATIVE_UNIFIED_CONTENT", json.dumps(report, sort_keys=True))


def _assert_unified_content_modes(directory: Path, arrangement: str) -> None:
    """Real native Takes preserve both content modes across presentation generations."""
    from contextlib import ExitStack
    from types import SimpleNamespace

    from solin.core.media.obs_runtime import ObsRuntime
    from solin.core.media.obs_source_render import shutdown as shutdown_readback
    from solin.core.scenes.idle import IdleScreenState
    from solin.core.scenes.ipc_protocol import SceneIpcEnvelope
    from solin.core.scenes.libobs_media_source import STATE_PLAYING
    from solin.core.scenes.libobs_sidecar import LibobsSidecarEngine
    from solin.core.scenes.libobs_idle_source import LibobsIdleSource
    from pylibobs._ffi import ffi, get_lib
    from tests.integration.native import test_native_idle_screen as native

    deadline = time.monotonic() + 38
    video = directory / "idle-first-red-then-blue.mp4"
    native._command([
        "ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
        "color=red:size=160x90:rate=30:duration=4,"
        "drawbox=color=blue:t=fill:enable='gte(t,1.2)'",
        "-f", "lavfi", "-i", "sine=frequency=750:sample_rate=48000",
        "-t", "4", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(video),
    ], deadline)
    foreground = directory / "foreground.gif"
    images = [Image.new("RGB", (160, 90), "green") for _ in range(8)]
    try:
        for index, image in enumerate(images):
            image.putpixel((0, 0), (index * 25,) * 3)
        images[0].save(foreground, save_all=True, append_images=images[1:], duration=200, loop=0)
    finally:
        for image in images:
            image.close()

    sequence = 0
    with ExitStack() as stack:
        runtime = ObsRuntime()
        stack.callback(runtime.shutdown)
        runtime.ensure_started(width=native._WIDTH, height=native._HEIGHT, fps=native._FPS)
        engine = LibobsSidecarEngine(lambda: runtime)
        stack.callback(engine.shutdown)
        stack.callback(shutdown_readback)

        def send(kind, payload=None):
            nonlocal sequence
            sequence += 1
            response = engine.handle(SceneIpcEnvelope(
                kind, f"unified-{sequence}", "native-unified", "generation-1", sequence, 7,
                int((time.monotonic() + native._remaining(deadline)) * 1000), payload or {},
            ))
            assert response is not None and response.message_type != "error", response
            assert response.payload.get("applied", True), response
            return response

        send("hello")
        # Stop readback callbacks before releasing their graphics context.
        assert engine._preview_egress is not None and engine._program_egress is not None
        stack.callback(engine._preview_egress.shutdown)
        stack.callback(engine._program_egress.shutdown)
        state = IdleScreenState(10, str(video), "", 0)
        baseline_preparation = []
        with ExitStack() as baseline_stack:
            configuration = LibobsIdleSource(runtime)
            baseline_stack.callback(configuration.close)
            configuration.apply(state, int((time.monotonic() + native._remaining(deadline)) * 1000))
            # Exclude the first transfer of the already-prepared configuration.
            configuration.prepare_presentation(
                int((time.monotonic() + native._remaining(deadline)) * 1000),
            ).close()
            for _ in range(8):
                started = time.perf_counter()
                owner = configuration.prepare_presentation(
                    int((time.monotonic() + native._remaining(deadline)) * 1000),
                )
                baseline_preparation.append((time.perf_counter() - started) * 1000)
                try:
                    assert native._native_decoder_count() == 1
                finally:
                    owner.close()
        assert native._native_decoder_count() == 0
        scene_id = "combined" if arrangement == "flat" else "parent"
        sources = [
            {"id": "presentation", "type": "solin_content",
             "configuration": {"mode": "presentation"}},
            {"id": "foreground", "type": "solin_content",
             "configuration": {"mode": "media_only"}},
            {"id": "background", "type": "color", "configuration": {"color": "#00ffff"}},
        ]
        scenes = [{"id": "combined", "layers": [
            {"id": "background", "source_id": "background"},
            {"id": "presentation", "source_id": "presentation", "fit_mode": "stretch",
             "rect": {"x": 0.0, "y": 0.0, "width": 0.5, "height": 1.0}},
            {"id": "foreground", "source_id": "foreground", "fit_mode": "stretch",
             "rect": {"x": 0.5, "y": 0.0, "width": 0.5, "height": 1.0}},
        ]}]
        if arrangement == "nested":
            sources.append({"id": "child", "type": "scene_reference",
                            "configuration": {"target_scene_id": "combined"}})
            scenes.append({"id": "parent", "layers": [{"id": "child", "source_id": "child"}]})
        buses = ("virtual_camera", "media_windows", "editor")
        send("hydrate", {
            "document": {"revision": 7, "sources": sources, "scenes": scenes},
            "idle_screen": state.to_record(),
            "active_scenes": dict.fromkeys(buses, scene_id),
            "render_enabled": dict.fromkeys(buses, True),
            "output_enabled": {"virtual_camera": False},
        })
        graph, projection = engine._scene_graph, engine._projection_route
        assert graph is not None and projection is not None
        assert graph.scene_uses_presentation_source(scene_id)

        def idle_owner(source):
            return next(owner for owner, cached in engine._idle_presentations.values()
                        if cached is source)

        initial_source = graph.content_source
        initial_owner = idle_owner(initial_source)
        initial_pixels = native._frame(initial_source)
        assert initial_pixels is not None
        assert not initial_owner._live_demand

        def capture(source):
            frame = native._frame(source)
            assert frame is not None
            pixels, stride = frame
            return tuple(pixels[45 * stride + x * 4:45 * stride + (x + 1) * 4]
                         for x in (40, 120))

        def matches(actual, expected):
            return all(_program_pixel_matches(a, b)
                       for a, b in zip(actual, expected, strict=True))

        initial_data, initial_stride = initial_pixels
        red = initial_data[45 * initial_stride + 80 * 4:45 * initial_stride + 81 * 4]
        assert red[2] > 240 and max(red[:2]) < 35 and red[3] == 255, red
        green, background = bytes((0, 128, 0, 255)), bytes((255, 255, 0, 255))

        def blue_on_air():
            left, right = capture(graph.program_source)
            return (left[0] > 240 and max(left[1:3]) < 35 and left[3] == 255
                    and _program_pixel_matches(right, background))
        try:
            native._wait_for(lambda: matches(capture(graph.program_source), (red, background)), deadline)
        except AssertionError as error:
            raise AssertionError({
                "program": capture(graph.program_source),
                "scene": capture(graph.scene_source(scene_id)),
                "idle": capture(initial_source),
                "canvas": (runtime.video.width, runtime.video.height),
                "items": [(record["layer"], record["item"].source.width,
                           record["item"].source.height) for record in graph._scene_layers[scene_id]],
            }) from error
        empty = native._frame(graph.media_only_source)
        assert empty is not None and all(alpha == 0 for alpha in empty[0][3::4])

        camera = SimpleNamespace(active=True)
        camera.stop = lambda: setattr(camera, "active", False)
        patch = stack.enter_context(pytest.MonkeyPatch.context())
        patch.setattr(engine, "_virtual_camera", camera)
        native._wait_decoder(initial_owner, lambda decoder: decoder.media_state == STATE_PLAYING, deadline)
        native._wait_for(blue_on_air, deadline)
        decoder = native._idle_decoder(initial_owner)
        assert decoder.muted and decoder.volume == 0 and decoder.audio_mixers == 0

        def prepare(epoch, kind, duration=600):
            return [send("prepare_scene", {
                "bus_id": bus, "scene_id": scene_id,
                "transition": {"kind": "cut" if duration == 0 else "dissolve", "duration_ms": duration},
                "content_media_epoch": epoch, "content_source_kind": kind.value,
            }).payload["preparation_token"] for bus in buses]

        def take(tokens):
            for bus, token in zip(buses, tokens, strict=True):
                send("take_prepared", {"bus_id": bus, "scene_id": scene_id,
                                       "preparation_token": token})
            assert graph._active_scene_id == scene_id and projection.scene_id == scene_id

        def settle(expected):
            samples = []

            def finished():
                samples.append(capture(graph.program_source))
                # Projection has no physical display in this isolated process.
                capture(projection.transition_source)
                return matches(samples[-1], expected) and graph.program_source.progress >= 1.0

            native._wait_for(finished, deadline)
            return samples

        send("open_media", {"source_id": uuid4().hex, "path": str(foreground), "autoplay": False,
                            "is_local_file": True, "content_media_epoch": 1})
        take(prepare(1, ContentSourceKind.NATIVE_MEDIA))
        entered = settle((green, green))
        assert any(10 < left[1] < 120 and left[0] > 10 for left, _right in entered), entered
        assert graph.content_source is graph.media_only_source

        returning = prepare(2, ContentSourceKind.IDLE)
        return_source = engine._current_content_source((ContentSourceKind.IDLE, 2))
        return_owner = idle_owner(return_source)
        assert return_owner is not initial_owner
        assert native._frame(return_source) == initial_pixels, "Idle did not prepare its first pixels"
        take(returning)
        returned = settle((red, background))
        assert any(10 < left[1] < 120 and left[2] > 10 for left, _right in returned), returned
        native._wait_for(blue_on_air, deadline)

        # Return while the outgoing blue idle still belongs to a live transition.
        source_id = uuid4().hex
        send("open_media", {"source_id": source_id, "path": str(foreground), "autoplay": False,
                            "is_local_file": True, "content_media_epoch": 3})
        take(prepare(3, ContentSourceKind.NATIVE_MEDIA, duration=2000))
        rapid = prepare(4, ContentSourceKind.IDLE)
        rapid_source = engine._current_content_source((ContentSourceKind.IDLE, 4))
        rapid_owner = idle_owner(rapid_source)
        assert rapid_owner is not return_owner
        assert runtime.transition_source_tree_contains(graph.program_source, return_source)
        assert return_owner._live_demand, "The test must retain a live outgoing idle generation"
        assert not rapid_owner._live_demand
        assert native._frame(rapid_source) == initial_pixels, "Rapid return reused a later video frame"
        take(rapid)
        settle((red, background))
        native._wait_decoder(rapid_owner, lambda decoder: decoder.media_state == STATE_PLAYING, deadline)
        assert graph.content_source is rapid_source
        assert runtime.active_source_tree_contains(graph.scene_source(scene_id), rapid_source)
        assert runtime.active_source_tree_contains(projection.scene_source, rapid_source)

        send("control_media", {"action": "close", "source_id": source_id})
        lib = get_lib()
        get_weak = ffi.cast("obs_weak_source_t *(*)(obs_source_t *)", lib.obs_source_get_weak_source)
        preparation_ms, switch_ms, retirement_ms = [], [], []
        peak_decoders, steady_decoders = [], []
        weak_sources = []
        retired_at = []
        for epoch in range(5, 13):
            previous = graph.content_source
            weak = get_weak(previous._ptr)
            weak_sources.append(weak)
            stack.callback(lib.obs_weak_source_release, weak)
            started = time.perf_counter()
            tokens = prepare(epoch, ContentSourceKind.IDLE, duration=0)
            preparation_ms.append((time.perf_counter() - started) * 1000)
            peak_decoders.append(native._native_decoder_count())
            incoming = engine._current_content_source((ContentSourceKind.IDLE, epoch))
            assert native._frame(incoming) == initial_pixels
            started = time.perf_counter()
            take(tokens)
            switch_ms.append((time.perf_counter() - started) * 1000)
            retired_at.append(time.perf_counter())

            def retired(older=tuple(weak_sources[:-1])):
                # Complete both native output transitions and then run the same
                # lifetime collector used after accepted presentation commits.
                capture(graph.program_source)
                capture(projection.transition_source)
                engine._collect_retired_presentations()
                # OBS may retain one completed origin, even after Cut. It loses
                # its final native reference on the next Take. Require every
                # older origin to expire; a growing pool is a lifetime failure.
                return all(lib.obs_weak_source_expired(source) for source in older)

            try:
                native._wait_for(retired, deadline)
            except AssertionError as error:
                raise AssertionError({
                    "epoch": epoch, "pool": list(engine._idle_presentations),
                    "expired": bool(lib.obs_weak_source_expired(weak)),
                    "native_decoders": native._native_decoder_count(),
                    "program_progress": graph.program_source.progress,
                    "projection_progress": projection.transition_source.progress,
                    "preview_contains": runtime.active_source_tree_contains(
                        engine._preview_egress.scene_source, previous),
                    "preview_active": engine._preview_egress.active,
                    "retired_scenes": [[(name, scene.as_source().showing)
                                        for name, scene in presentation.scenes.items()]
                                       for presentation in graph._retired_presentations],
                }) from error
            if len(retired_at) > 1:
                retirement_ms.append((time.perf_counter() - retired_at[-2]) * 1000)
            native._wait_for(lambda: native._native_decoder_count() <= 2, deadline)
            steady_decoders.append(native._native_decoder_count())
            assert len(engine._idle_presentations) <= 2

        engine._preview_egress.shutdown()
        engine._program_egress.shutdown()
        shutdown_readback()
        shutdown_counts = []
        shutdown_runtime = runtime.shutdown

        def audit_shutdown():
            # Native source enumeration needs a live OBS context. Observe after
            # sidecar-owned sources close, immediately before global shutdown.
            shutdown_counts.append(native._native_decoder_count())
            shutdown_runtime()

        patch.setattr(runtime, "shutdown", audit_shutdown)
        engine.shutdown()
        assert all(lib.obs_weak_source_expired(weak) for weak in weak_sources)
        assert shutdown_counts == [0], shutdown_counts

        def metrics(values):
            return {"p50_ms": round(statistics.median(values), 3),
                    "p95_ms": round(native._percentile(values, 0.95), 3),
                    "samples_ms": [round(value, 3) for value in values]}

        report = {
            "arrangement": arrangement, "samples": len(preparation_ms),
            "producer_only_preparation": metrics(baseline_preparation),
            "unified_return_preparation": metrics(preparation_ms),
            "unified_switch_three_buses": metrics(switch_ms),
            "retirement": metrics(retirement_ms),
            "peak_native_decoders": peak_decoders,
            "steady_native_decoders": steady_decoders,
            "retired_idle_owners": sum(bool(lib.obs_weak_source_expired(weak)) for weak in weak_sources),
            "native_decoders_before_runtime_shutdown": shutdown_counts[0],
            "retirement_metric": "Actual native expiry after the next Take releases OBS' completed origin",
            "comparison": "Same asset/runtime; producer-only preparation vs preparation of three output tokens",
        }
        (directory / "unified-metrics.json").write_text(json.dumps(report, indent=2), encoding="utf-8")


def test_native_readback_preserves_source_alpha_and_flattens_scene_background() -> None:
    _run_native_readback("_assert_native_readback_alpha")


@pytest.mark.parametrize("scenario", ["dissolve", "fade_to_black"])
def test_native_prepared_transition_composes_both_phases(scenario: str) -> None:
    _run_native_readback(f"_assert_native_{scenario}_phases")


def test_native_video_replacement_preserves_both_producers_during_dissolve() -> None:
    _run_native_readback("_assert_native_video_replacement_dissolve_phases")


def test_native_player_preview_keeps_video_when_media_windows_changes_scene() -> None:
    _run_native_readback("_assert_native_player_preview_keeps_video")


def _assert_native_dissolve_phases() -> None:
    _assert_native_transition_phases("dissolve")


def _assert_native_fade_to_black_phases() -> None:
    _assert_native_transition_phases("fade_to_black")


def _write_native_phase_clip(directory: Path, name: str, color: str) -> Path:
    path = directory / f"{name}.gif"
    images = [Image.new("RGB", (64, 64), color) for _ in range(8)]
    try:
        for index, image in enumerate(images):
            image.putpixel((0, 0), (index * 30,) * 3)
        images[0].save(path, save_all=True, append_images=images[1:], duration=200, loop=0)
    finally:
        for image in images:
            image.close()
    return path


def _assert_native_transition_phases(kind: str) -> None:
    """Qualify real prepared-source composition independently of output cadence."""
    from pylibobs._ffi import get_lib
    from solin.core.media.obs_runtime import ObsRuntime
    from solin.core.media.obs_source_render import shutdown
    from solin.core.scenes.libobs_media_source import LibobsMediaSource
    from solin.core.scenes.libobs_transitions import LibobsTransitionPool

    runtime = ObsRuntime()
    media = LibobsMediaSource(runtime)
    pool = LibobsTransitionPool(runtime, "phase-qualification")
    origin = transition = None
    showing = False
    directory = TemporaryDirectory()
    try:
        runtime.ensure_started(width=64, height=64)
        path = _write_native_phase_clip(Path(directory.name), "red", "#ff0000")
        assert media.open(str(path), autoplay=False)
        assert media.wait_for_video_frame(deadline=time.monotonic() + 4)
        origin = runtime.ob.Source.create("color_source_v3", "phase-origin", {
            "width": 64, "height": 64, "color": 0xFF00FF00,
        })
        pool.prepare_all()
        transition = pool.prepared(kind)
        transition.set_source(origin)
        get_lib().obs_source_inc_showing(transition._ptr)
        showing = True
        get_lib().obs_transition_set_manual_torque(transition._ptr, 0.0, 0.0)
        assert transition.start(media.source, 350, mode=runtime.ob.TransitionMode.MANUAL)
        _assert_native_transition_readback(runtime, transition, kind, outgoing_channel=1)
    finally:
        if showing:
            get_lib().obs_source_dec_showing(transition._ptr)
        pool.shutdown()
        media.close()
        if origin is not None:
            origin.release()
        shutdown()
        runtime.shutdown()
        directory.cleanup()


def _assert_native_transition_readback(
    runtime, transition, kind: str, *, outgoing_channel: int,
    after_phase: Callable[[float], None] | None = None,
) -> None:
    from pylibobs._ffi import get_lib
    from solin.core.media.obs_source_render import render_source_to_bgra

    requested_phase = 0.0
    captured = Event()
    captured.set()
    observations = SimpleQueue()

    def sample(_width, _height):
        if captured.is_set():
            return
        try:
            if abs(transition.progress - requested_phase) > 0.0001:
                return
            captured.set()
            frame = render_source_to_bgra(
                transition, 64, 64, canvas_width=64, canvas_height=64,
            )
            assert frame is not None
            pixels, stride = frame
            observations.put(pixels[32 * stride + 32 * 4:32 * stride + 33 * 4])
        except Exception as error:  # noqa: BLE001 - return native callback failures
            captured.set()
            observations.put(error)

    callback = None
    try:
        callback = runtime.ob.add_main_render_callback(sample)
        samples = []
        for phase in (0.0, 0.25, 0.5, 0.75, 1.0):
            requested_phase = phase
            captured.clear()
            if phase:
                get_lib().obs_transition_set_manual_time(transition._ptr, phase)
            pixel = observations.get(timeout=5)
            if isinstance(pixel, Exception):
                raise pixel
            samples.append(pixel)
            assert pixel[3] >= 249, (kind, phase, pixel)
            if after_phase is not None:
                after_phase(phase)
        origin = bytearray((0, 0, 0, 255))
        origin[outgoing_channel] = 255
        assert _program_pixel_matches(samples[0], bytes(origin)), samples
        assert _program_pixel_matches(samples[-1], bytes((0, 0, 255, 255))), samples
        if kind == "fade_to_black":
            assert 20 < samples[1][1] < 235 and max(samples[1][0], samples[1][2]) <= 6, samples
            assert _program_pixel_matches(samples[2], bytes((0, 0, 0, 255))), samples
            assert 20 < samples[3][2] < 235 and max(samples[3][0], samples[3][1]) <= 6, samples
        else:
            assert all(20 < p[outgoing_channel] < 235 and 20 < p[2] < 235
                       for p in samples[1:-1]), samples
            outgoing = [p[outgoing_channel] for p in samples[1:-1]]
            assert outgoing[0] > outgoing[1] > outgoing[2], samples
            assert samples[1][2] < samples[2][2] < samples[3][2], samples
            assert all(p[outgoing_channel] + p[2] >= 230 for p in samples), samples
    finally:
        if callback is not None:
            runtime.ob.remove_main_render_callback(callback)


def _assert_native_video_replacement_dissolve_phases() -> None:
    """Drive production presentation retirement while controlling native progress."""
    from unittest.mock import patch
    from pylibobs._ffi import ffi, get_lib
    from solin.core.media.obs_runtime import ObsRuntime
    from solin.core.media.obs_source_render import shutdown
    from solin.core.scenes.ipc_protocol import SceneIpcEnvelope
    from solin.core.scenes.libobs_sidecar import LibobsSidecarEngine

    runtime = ObsRuntime()

    def runtime_factory():
        runtime.ensure_started(width=64, height=64)
        return runtime

    engine = LibobsSidecarEngine(runtime_factory)
    sequence = 0
    lib = get_lib()
    get_weak = ffi.cast(
        "obs_weak_source_t *(*)(obs_source_t *)", lib.obs_source_get_weak_source,
    )
    outgoing_weak = None
    directory = TemporaryDirectory()

    def send(kind, payload=None):
        nonlocal sequence
        sequence += 1
        result = engine.handle(SceneIpcEnvelope(
            message_type=kind, request_id=f"video-phases-{sequence}",
            session_id="video-phases", process_generation="video-phases",
            sequence=sequence, document_revision=0,
            deadline_monotonic_ms=int(time.monotonic() * 1000) + 4000,
            payload=payload or {},
        ))
        assert result.message_type != "error", result
        assert result.payload.get("applied", True), result
        return result

    def prepare(epoch, kind):
        return send("prepare_scene", {
            "bus_id": "virtual_camera", "scene_id": "content",
            "content_media_epoch": epoch, "content_source_kind": "native_media",
            "transition": {"kind": kind, "duration_ms": 0 if kind == "cut" else 350},
        })

    def take(prepared):
        send("take_prepared", {
            "bus_id": "virtual_camera",
            "preparation_token": prepared.payload["preparation_token"],
        })

    def check_retirement(phase):
        send("ping")
        if phase < 1:
            assert not lib.obs_weak_source_expired(outgoing_weak), (
                "Outgoing video retired early", phase,
            )

    try:
        outgoing_path = _write_native_phase_clip(Path(directory.name), "blue", "#0000ff")
        incoming_path = _write_native_phase_clip(Path(directory.name), "red", "#ff0000")
        send("hello")
        send("hydrate", {"document": {
            "sources": [{"id": CONTENT_SOURCE_ID, "type": "solin_content",
                         "configuration": {"mode": "presentation"}}],
            "scenes": [{"id": "idle", "layers": []}, {"id": "content", "layers": [{
                "id": "picture", "source_id": CONTENT_SOURCE_ID,
            }]}],
        }, "active_scenes": dict.fromkeys((bus.value for bus in BusId), "idle")})
        send("open_media", {
            "source_id": uuid4().hex, "path": str(outgoing_path), "autoplay": False,
            "is_local_file": True, "content_media_epoch": 1,
        })
        take(prepare(1, "cut"))
        # A native weak reference observes ownership without keeping the decoder alive.
        outgoing_weak = get_weak(engine._media_source.source._ptr)
        assert outgoing_weak != ffi.NULL
        prepared = prepare(2, "dissolve")
        send("open_media", {
            "source_id": uuid4().hex, "path": str(incoming_path), "autoplay": False,
            "is_local_file": True, "content_media_epoch": 2,
        })
        transition = engine._scene_graph._transitions.prepared("dissolve")
        lib.obs_transition_set_manual_torque(transition._ptr, 0.0, 0.0)
        start = transition.start
        with patch.object(transition, "start", side_effect=lambda source, duration: start(
            source, duration, mode=runtime.ob.TransitionMode.MANUAL,
        )):
            take(prepared)
        assert engine._scene_graph.program_source is transition
        _assert_native_transition_readback(
            runtime, transition, "dissolve", outgoing_channel=0, after_phase=check_retirement,
        )
    finally:
        if outgoing_weak is not None:
            lib.obs_weak_source_release(outgoing_weak)
        shutdown()
        engine.shutdown()
        directory.cleanup()


def _assert_native_player_preview_keeps_video() -> None:
    from contextlib import ExitStack
    from shutil import copyfile
    from types import SimpleNamespace
    from unittest.mock import patch

    from pylibobs import display
    from solin.core.media.obs_runtime import ObsRuntime
    from solin.core.media.obs_source_render import render_source_to_bgra, shutdown
    from solin.core.scenes.engine import WindowOutputBus
    from solin.core.scenes.idle import IdleScreenState
    from solin.core.scenes.ipc_protocol import SceneIpcEnvelope
    from solin.core.scenes.libobs_media_source import STATE_PAUSED
    from solin.core.scenes.libobs_sidecar import LibobsSidecarEngine
    from solin.core.scenes.process_engine import _media_presentation_event_from_envelope

    width, height = 128, 64  # A square video should have black side margins.
    preview_handle, projection_handle = 1, 2
    blue = bytes((255, 0, 0, 255))
    red = bytes((0, 0, 255, 255))
    green = bytes((0, 255, 0, 255))
    yellow = bytes((0, 255, 255, 255))
    black = bytes((0, 0, 0, 255))
    runtime = ObsRuntime()

    def runtime_factory():
        runtime.ensure_started(width=width, height=height)
        return runtime

    engine = LibobsSidecarEngine(runtime_factory)
    events = SimpleQueue()
    engine.set_event_sink(events.put)
    sequence = 0

    def send(kind, payload=None):
        nonlocal sequence
        sequence += 1
        result = engine.handle(SceneIpcEnvelope(
            message_type=kind, request_id=f"player-preview-{sequence}",
            session_id="player-preview", process_generation="player-preview",
            sequence=sequence, document_revision=0,
            deadline_monotonic_ms=int(time.monotonic() * 1000) + 4000,
            payload=payload or {},
        ))
        assert result.message_type != "error", result
        assert result.payload.get("applied", True), result
        return result

    def open_media(path: Path, epoch: int) -> None:
        send("open_media", {
            "source_id": uuid4().hex, "path": str(path), "autoplay": False,
            "is_local_file": True, "content_media_epoch": epoch,
        })
    def publish_media(epoch: int, source_kind: str = "native_media") -> None:
        send("set_content_presentation", {
            "content_media_epoch": epoch, "content_source_kind": source_kind,
        })

    def assert_audio_ready(epoch: int) -> None:
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            try:
                event = events.get(timeout=max(0, deadline - time.monotonic()))
            except Empty:
                break
            if event.message_type != "media_presentation_ready":
                continue
            presentation = _media_presentation_event_from_envelope(event)
            if presentation.content_media_epoch == epoch:
                assert not presentation.has_video
                assert engine._media_source.source.media_state == STATE_PAUSED
                assert engine._media_source.source.volume > 0
                return
        pytest.fail("The paused audio-only MP4 never became ready for publication")

    draws = {}

    class HeadlessDisplay:
        def __init__(self, handle, _width, _height, _background):
            self.handle = handle

        def add_draw_callback(self, draw):
            draws[self.handle] = draw

        def release(self):
            del draws[self.handle]

    def assert_windows(expected_projection: bytes, expected_preview: bytes) -> None:
        drawn = []
        captured = Event()
        observations = SimpleQueue()

        def readback(pointer, canvas_width, canvas_height, display_width, display_height):
            frame = render_source_to_bgra(
                SimpleNamespace(_ptr=pointer), display_width, display_height,
                canvas_width=canvas_width, canvas_height=canvas_height, opaque_background=True,
            )
            assert frame is not None
            pixels, stride = frame
            row = (display_height // 2) * stride
            center = row + (display_width // 2) * 4
            drawn.append((pixels[center:center + 4], pixels[row + 4:row + 8]))

        def sample(_width, _height):
            if captured.is_set() or not output.hydrate_lock.acquire(blocking=False):
                return
            try:
                drawn.clear()
                draws[projection_handle](width, height)
                if not drawn or not _program_pixel_matches(drawn[0][0], expected_projection):
                    return
                draws[preview_handle](width, height)
                observations.put(tuple(drawn))
                captured.set()
            except Exception as error:  # noqa: BLE001 - propagate native callback failures
                observations.put(error)
                captured.set()
            finally:
                output.hydrate_lock.release()

        # Keep the real display routing and substitute readback for the final
        # draw into the platform window's swap chain.
        with patch.object(display, "render_source_letterboxed", readback):
            callback = runtime.ob.add_main_render_callback(sample)
            try:
                result = observations.get(timeout=5)
            except Empty:
                pytest.fail(f"Projection did not reach {expected_projection!r}: {tuple(drawn)!r}")
            finally:
                runtime.ob.remove_main_render_callback(callback)
        if isinstance(result, Exception):
            raise result
        assert len(result) == 2, "The Preview display did not render"
        preview_center, preview_margin = result[1]
        assert _program_pixel_matches(preview_center, expected_preview), (
            f"Expected video {expected_preview!r} in Preview with projection {expected_projection!r}, "
            f"got {preview_center!r}"
        )
        assert _program_pixel_matches(preview_margin, black), preview_margin

    with TemporaryDirectory() as directory, ExitStack() as stack:
        stack.callback(engine.shutdown)
        stack.callback(shutdown)
        first_clip = _write_native_phase_clip(Path(directory), "preview-blue", "#0000ff")
        second_clip = _write_native_phase_clip(Path(directory), "preview-red", "#ff0000")
        audio_clip = Path(directory) / "audio-only.mp4"
        copyfile(MEDIA_EXTRACT_FIXTURES / "audio-offset-silence.m4a", audio_clip)
        idle_image = Path(directory) / "idle.png"
        with Image.new("RGB", (width, height), "#ffff00") as image:
            image.save(idle_image)
        send("hello")
        graph = engine._scene_graph
        output = engine._window_output
        assert graph is not None and output is not None
        output._display_factory = HeadlessDisplay
        # Neither the current Program nor either projection scene references Solin Content.
        colors = {"red": "#ff0000", "green": "#00ff00"}
        send("hydrate", {
            "document": {
                "sources": [
                    {"id": name, "type": "color", "configuration": {"color": color}}
                    for name, color in colors.items()
                ] + [{"id": "content", "type": "solin_content", "configuration": {}}],
                "scenes": [
                    {"id": name, "layers": [{"id": "background", "source_id": name}]}
                    for name in colors
                ] + [{"id": "content-scene", "layers": [{"id": "media", "source_id": "content"}]}],
            },
            "active_scenes": dict.fromkeys((bus.value for bus in BusId), "red"),
            "idle_screen": IdleScreenState(1, str(idle_image), "", 0).to_record(),
        })
        open_media(first_clip, epoch=1)
        publish_media(epoch=1)
        assert graph.media_preview_source is None
        targets = [
            {"bus_id": bus.value, "native_handle": handle, "width": width, "height": height}
            for bus, handle in (
                (WindowOutputBus.PREVIEW, preview_handle), (BusId.MEDIA_WINDOWS, projection_handle),
            )
        ]
        send("set_window_targets", {"window_targets": targets})
        assert_windows(expected_projection=red, expected_preview=blue)

        prepared = send("prepare_scene", {
            "bus_id": BusId.MEDIA_WINDOWS.value, "scene_id": "green",
            "transition": {"kind": "cut", "duration_ms": 0},
        })
        send("take_prepared", {
            "bus_id": BusId.MEDIA_WINDOWS.value,
            "preparation_token": prepared.payload["preparation_token"],
        })
        assert_windows(expected_projection=green, expected_preview=blue)

        preview_draw = draws[preview_handle]
        open_media(audio_clip, epoch=2)
        assert_windows(expected_projection=green, expected_preview=blue)
        assert_audio_ready(epoch=2)
        publish_media(epoch=2, source_kind="idle")
        assert_windows(expected_projection=green, expected_preview=black)

        open_media(second_clip, epoch=3)
        publish_media(epoch=3)
        assert draws[preview_handle] is preview_draw
        assert_windows(expected_projection=green, expected_preview=red)

        open_media(audio_clip, epoch=4)
        assert_audio_ready(epoch=4)
        prepared = send("prepare_scene", {
            "bus_id": BusId.MEDIA_WINDOWS.value, "scene_id": "content-scene",
            "transition": {"kind": "cut", "duration_ms": 0},
            "content_media_epoch": 4, "content_source_kind": "idle",
        })
        send("take_prepared", {
            "bus_id": BusId.MEDIA_WINDOWS.value,
            "preparation_token": prepared.payload["preparation_token"],
        })
        assert draws[preview_handle] is preview_draw
        assert_windows(expected_projection=yellow, expected_preview=black)

        send("set_window_targets", {"window_targets": targets[1:]})
        assert set(draws) == {projection_handle}
        assert graph.media_preview_source is None
        open_media(audio_clip, epoch=5)
        assert_audio_ready(epoch=5)


def test_native_readiness_preserves_frames_queued_before_the_video_tick() -> None:
    _run_native_readback("_assert_native_readiness_preserves_queued_frames")


def test_native_audio_only_input_can_start_paused_without_a_video_frame() -> None:
    _run_native_readback("_assert_native_audio_only_initial_pause")


def _assert_native_audio_only_initial_pause() -> None:
    import wave

    from solin.core.media.obs_runtime import ObsRuntime
    from solin.core.scenes.libobs_media_source import LibobsMediaSource, STATE_PAUSED

    runtime = ObsRuntime()
    media = LibobsMediaSource(runtime)
    callback = None
    observations = SimpleQueue()
    directory = TemporaryDirectory()
    try:
        runtime.ensure_started(width=64, height=64)
        path = Path(directory.name) / "audio.wav"
        with wave.open(str(path), "wb") as output:
            output.setnchannels(1)
            output.setsampwidth(2)
            output.setframerate(44100)
            output.writeframes(b"\0\0" * 44100 * 6)
        assert media.open(str(path), autoplay=False)

        def paused():
            media.apply_startup_transport()
            return (
                media.source.media_state == STATE_PAUSED
                and media.state == STATE_PAUSED
                and media.position_ms == 0
            )

        assert _wait_for(paused), "Audio-only startup never applied its pause"
        assert media.source.width == media.source.height == 0

        def sample(_width, _height):
            observations.put((media.source.media_state, media.position_ms))

        callback = runtime.ob.add_main_render_callback(sample)
        samples = [observations.get(timeout=5) for _ in range(8)]
        assert all(state == STATE_PAUSED for state, _ in samples), samples
        assert len({position for _, position in samples}) == 1, samples
        runtime.ob.remove_main_render_callback(callback)
        callback = None
        position = media.position_ms
        media.play()
        assert _wait_for(lambda: media.position_ms > position)
        media.close()
    finally:
        if callback is not None:
            runtime.ob.remove_main_render_callback(callback)
        media.close()
        runtime.shutdown()
        directory.cleanup()


def _assert_native_readiness_preserves_queued_frames() -> None:
    from solin.core.media.obs_frame_source import create_frame_source
    from solin.core.media.obs_runtime import ObsRuntime
    from solin.core.media.obs_source_render import render_source_to_bgra, shutdown

    runtime = ObsRuntime()
    source = readiness = tick_callback = None
    tick_entered = Event()
    resume_tick = Event()

    def hold_tick(_seconds):
        if not tick_entered.is_set():
            tick_entered.set()
            assert resume_tick.wait(5), "The test never released the OBS tick"

    try:
        runtime.ensure_started(width=64, height=64)
        # Include a fully transparent valid frame: readiness is a native upload
        # acknowledgment and must not depend on pixel color or nonzero alpha.
        for pixel in (bytes((0, 0, 255, 255)), bytes((0, 0, 0, 0))):
            source = create_frame_source(runtime, "queued-readiness")
            assert source is not None
            readiness = runtime.watch_source_video(source.source)
            tick_entered.clear()
            resume_tick.clear()
            tick_callback = runtime.ob.add_tick_callback(hold_tick)
            assert tick_entered.wait(5), "OBS did not enter its video tick"
            assert source.push_bgra(pixel * 64 * 64, 64, 64, 256)
            # No selected frame exists yet; this check must preserve the queue.
            assert not runtime.prime_source_video(source.source)
            assert not readiness.ready
            resume_tick.set()
            assert _wait_for(lambda candidate=readiness: candidate.ready), "The queued frame was lost"
            frame = render_source_to_bgra(
                source.source, 64, 64, canvas_width=64, canvas_height=64,
            )
            assert frame is not None
            data, stride = frame
            assert data[32 * stride + 32 * 4:32 * stride + 33 * 4] == pixel
            runtime.ob.remove_tick_callback(tick_callback)
            tick_callback = None
            readiness.close()
            readiness = None
            source.release()
            source = None
    finally:
        resume_tick.set()
        if tick_callback is not None:
            runtime.ob.remove_tick_callback(tick_callback)
        if readiness is not None:
            readiness.close()
        if source is not None:
            source.release()
        shutdown()
        runtime.shutdown()


def _assert_native_readback_alpha() -> None:
    from solin.core.media.obs_runtime import ObsRuntime
    from solin.core.media.obs_source_render import (
        render_source_to_bgra, resolve_render_source_to_bgra, shutdown,
    )

    runtime = ObsRuntime()
    source = scene = None
    try:
        runtime.ensure_started(width=64, height=64)
        source = runtime.ob.Source.create("color_source_v3", "alpha-readback", {
            "width": 32, "height": 64, "color": 0x800000FF,
        })
        scene = runtime.ob.Scene.create("alpha-readback-scene")
        scene.add(source)

        def pixels(renderer, subject):
            frame = renderer(subject, 64, 64, canvas_width=64, canvas_height=64)
            assert frame is not None
            data, stride = frame
            return (data[32 * stride + 16 * 4:32 * stride + 17 * 4],
                    data[32 * stride + 48 * 4:32 * stride + 49 * 4])

        raw_center, raw_background = pixels(render_source_to_bgra, source)
        assert raw_center == bytes((0, 0, 255, 128))
        assert raw_background == bytes((0, 0, 0, 0))

        scene_source = scene.as_source()
        scene_center, scene_background = pixels(render_source_to_bgra, scene_source)
        assert scene_center[3] == 128
        assert scene_background == bytes((0, 0, 0, 0))

        opaque_renderer = resolve_render_source_to_bgra(opaque_background=True)
        opaque_center, opaque_background = pixels(opaque_renderer, scene_source)
        # Flatten the scene once: premultiplied color must not darken a second time.
        assert opaque_center[:3] == scene_center[:3]
        assert opaque_center[3] == 255
        assert opaque_background == bytes((0, 0, 0, 255))
    finally:
        if scene is not None:
            scene.release()
        if source is not None:
            source.release()
        shutdown()
        runtime.shutdown()


def test_native_bgra_frames_preserve_color_and_transparency_across_opacity_changes() -> None:
    _run_native_readback("_assert_native_bgra_opacity_changes")


def test_native_image_viewport_preserves_alpha_and_clips_before_layer_placement() -> None:
    _run_native_readback("_assert_native_image_viewport")


def test_native_image_viewport_supports_panoramas_larger_than_a_gpu_texture() -> None:
    _run_native_readback("_assert_native_image_panorama")


def _assert_native_image_panorama() -> None:
    from solin.core.media.obs_runtime import ObsRuntime
    from solin.core.media.obs_source_render import render_source_to_bgra, shutdown
    from solin.core.scenes.content_frame_channel import ContentImageFraming
    from solin.core.scenes.content_frame_consumer import ContentFrameConsumer

    runtime = ObsRuntime()
    publisher = SharedMemoryContentPublisher(64, 64)
    consumer = ContentFrameConsumer(runtime, {"handle_token": publisher.descriptor.handle_token,
                                              "width": 64, "height": 64})
    callback = None
    frames = SimpleQueue()
    try:
        runtime.ensure_started(width=64, height=64)
        assert consumer.start()
        width, height = 20_480, 192
        red, green = bytes((0, 0, 255, 255)), bytes((0, 255, 0, 255))
        row = red * 8192 + green * (width - 8192)
        publisher.set_image_framing(ContentImageFraming(1, 64, 64, ImageTransform(3, 0, 0), False))
        publisher.publish(row * height, frame_width=width, frame_height=height, media_epoch=1)
        assert consumer.wait_for_epoch(1, deadline=time.monotonic() + 5)
        source = consumer.source_for_epoch(1)
        assert source is not None

        def sample(_width, _height):
            frames.put(render_source_to_bgra(source, 64, 64, canvas_width=64, canvas_height=64))

        def pixels_at(*positions):
            result = frames.get(timeout=5)
            assert result is not None
            data, stride = result
            return tuple(data[32 * stride + x * 4:32 * stride + (x + 1) * 4] for x in positions)

        callback = runtime.ob.add_main_render_callback(sample)
        pixels = pixels_at(8, 32, 51, 56)
        assert all(_program_pixel_matches(actual, wanted)
                   for actual, wanted in zip(pixels, (red, green, green, green), strict=True)), pixels

        # An instant jump would skip this intermediate frame. Apply a new
        # target before the first pan finishes and observe the reverse motion.
        publisher.set_image_framing(ContentImageFraming(1, 64, 64, ImageTransform(3, 0.6, 0), True))
        assert _wait_for(lambda: pixels_at(24, 40) == (red, green), timeout=4)
        publisher.set_image_framing(ContentImageFraming(1, 64, 64, ImageTransform(3, 0, 0), True))
        assert _wait_for(lambda: pixels_at(8, 16) == (red, green), timeout=4)
    finally:
        if callback is not None:
            runtime.ob.remove_main_render_callback(callback)
        consumer.stop()
        publisher.close()
        shutdown()
        runtime.shutdown()


def _assert_native_image_viewport() -> None:
    from solin.core.media.obs_frame_source import create_frame_source
    from solin.core.media.obs_runtime import ObsRuntime
    from solin.core.media.obs_source_render import render_source_to_bgra, shutdown
    from solin.core.scenes.content_frame_channel import ContentImageFraming
    from solin.core.scenes.libobs_image_framing import ImageTexture, LibobsImageFraming

    runtime = ObsRuntime()
    raw = image = parent = item = callback = None
    frames = SimpleQueue()
    try:
        runtime.ensure_started(width=64, height=64)
        raw = create_frame_source(runtime, "viewport-input")
        assert raw is not None
        assert raw.push_bgra(bytes((32, 64, 224, 128)) * 32 * 64, 32, 64, 128, reset=True)
        image = LibobsImageFraming(
            runtime.ob, (ImageTexture(0, 0, raw),), "authored-viewport", 32, 64,
            ContentImageFraming(1, 64, 64, ImageTransform(2, 0, 0), True),
        )
        parent = runtime.ob.Scene.create_private("viewport-parent")
        item = parent.add(image.source)
        item.set_transform(runtime.ob.TransformInfo(pos=(16, 16), scale=(0.5, 0.5)))

        def sample(_width, _height):
            frames.put(render_source_to_bgra(
                parent.as_source(), 64, 64, canvas_width=64, canvas_height=64,
            ))

        callback = runtime.ob.add_main_render_callback(sample)
        expected = bytes((16, 32, 112, 128))
        clear = bytes(4)
        with_center = None

        def measure() -> bool:
            nonlocal with_center
            try:
                frame = frames.get_nowait()
            except Empty:
                return False
            if frame is None:
                return False
            data, stride = frame
            with_center = tuple(data[y * stride + x * 4:y * stride + (x + 1) * 4]
                                for x, y in ((32, 32), (32, 12), (32, 52), (24, 24)))
            return with_center[0] == expected

        assert _wait_for(measure), with_center
        assert with_center == (expected, clear, clear, expected)
    finally:
        if callback is not None:
            runtime.ob.remove_main_render_callback(callback)
        if item is not None:
            item.release()
        if parent is not None:
            parent.release()
        if image is not None:
            image.release()
        elif raw is not None:
            raw.release()
        shutdown()
        runtime.shutdown()


def _assert_native_bgra_opacity_changes() -> None:
    from solin.core.media.obs_frame_source import create_frame_source
    from solin.core.media.obs_runtime import ObsRuntime
    from solin.core.media.obs_source_render import (
        render_source_to_bgra, resolve_render_source_to_bgra, shutdown,
    )

    runtime = ObsRuntime()
    source = scene = callback = None
    samples = SimpleQueue()
    last_sample = None
    try:
        runtime.ensure_started(width=64, height=64)
        source = create_frame_source(runtime, "bgra-alpha-readback")
        assert source is not None
        scene = runtime.ob.Scene.create("bgra-alpha-readback-scene")
        scene.add(source.source)
        opaque_renderer = resolve_render_source_to_bgra(opaque_background=True)

        def pixels(renderer, subject):
            result = renderer(subject, 64, 64, canvas_width=64, canvas_height=64)
            assert result is not None
            data, stride = result
            return (data[32 * stride + 16 * 4:32 * stride + 17 * 4],
                    data[32 * stride + 48 * 4:32 * stride + 49 * 4])

        def sample_frame(_width, _height):
            # Async frames are selected during the video tick. Consume them in
            # that same thread's render phase, as the production egress does.
            try:
                samples.put((
                    pixels(render_source_to_bgra, source.source),
                    pixels(render_source_to_bgra, scene.as_source()),
                    pixels(opaque_renderer, scene.as_source()),
                ))
            except Exception as error:  # noqa: BLE001 - propagate callback failures to pytest
                samples.put(error)

        def next_frame_matches(expected):
            nonlocal last_sample
            try:
                last_sample = samples.get_nowait()
            except Empty:
                return False
            if isinstance(last_sample, Exception):
                raise last_sample
            return last_sample[0] == (expected, bytes((0, 0, 0, 0)))

        callback = runtime.ob.add_main_render_callback(sample_frame)
        # Reuse the same native source/texture so alpha metadata cannot leak
        # from an opaque frame into a transparent one or vice versa.
        for reset in (True, False):
            rgb = (32, 64, 224) if reset else (64, 32, 192)
            for alpha, composed in (
                (255, bytes((*rgb, 255))),
                (128, bytes((*(channel // 2 for channel in rgb), 128))),
                (0, bytes((0, 0, 0, 0))),
                (255, bytes((*rgb, 255))),
            ):
                original = bytes((*rgb, alpha))
                assert source.push_bgra(original * 32 * 64, 32, 64, 128, reset=reset)
                assert _wait_for(lambda expected=original: next_frame_matches(expected)), (
                    reset, alpha, last_sample,
                )
                assert last_sample[1] == (
                    composed, bytes((0, 0, 0, 0)),
                )
                assert last_sample[2] == (
                    composed[:3] + b"\xff", bytes((0, 0, 0, 255)),
                )
    finally:
        if callback is not None:
            runtime.ob.remove_main_render_callback(callback)
        if scene is not None:
            scene.release()
        if source is not None:
            source.release()
        shutdown()
        runtime.shutdown()


def _take_content_presentation(
    engine: SceneEngine, document: SceneDocument, scene: SceneDefinition, epoch: int,
) -> None:
    """Drive the explicit epoch handoff normally owned by SceneRuntimeController."""
    for index, bus in enumerate((BusId.VIRTUAL_CAMERA, BusId.MEDIA_WINDOWS, BusId.EDITOR)):
        sequence = epoch * 6 + index * 2 + 2
        prepared = engine.prepare_scene(
            bus, scene.id, transition=TransitionSpec(TransitionKind.CUT, 0),
            document_revision=document.revision, request_id=f"content-prepare-{epoch}-{bus}",
            sequence=sequence, deadline_ms=10_000, content_media_epoch=epoch,
        ).result(15)
        assert engine.take_prepared(
            prepared, request_id=f"content-take-{epoch}-{bus}", sequence=sequence + 1,
            deadline_ms=10_000,
        ).result(15).applied


def test_actual_size_content_reaches_composed_libobs_output() -> None:
    engine = create_libobs_scene_engine()

    ingress = ContentFrameIngressController(
        publisher_factory=SharedMemoryContentPublisher,
        maximum_fps=30,
        canvas_width=1920,
        canvas_height=1080,
    )
    egress = BgraEgress(1920, 1080, channel_id="solin-preview")
    program_egress = BgraEgress(1920, 1080, channel_id="solin-program")
    document, content_scene = _content_document()
    image = QImage(1280, 720, QImage.Format.Format_ARGB32)
    image.fill(QColor("#123456"))
    latest = None
    center_pixel = b""
    events: list[object] = []
    unsubscribe = engine.subscribe(events.append)

    try:
        capabilities = engine.start(
            session_id="libobs-content-smoke",
            deadline_ms=10_000,
        ).result(15)
        assert capabilities.hardware_compositing
        snapshot = SceneEngineSnapshot(
            session_id="libobs-content-smoke",
            sequence=1,
            document=document,
            active_scenes=tuple((bus_id, content_scene.id) for bus_id in BusId),
            render_enabled=(
                (BusId.MEDIA_WINDOWS, True),
                (BusId.VIRTUAL_CAMERA, True),
                (BusId.EDITOR, True),
            ),
            output_enabled=(
                (BusId.MEDIA_WINDOWS, True),
                (BusId.VIRTUAL_CAMERA, False),
                (BusId.EDITOR, False),
            ),
            content_ingress=ingress.descriptor,
            preview_egress=egress.descriptor,
            program_egress=program_egress.descriptor,
        )
        acknowledged = engine.hydrate(
            snapshot,
            request_id="libobs-content-smoke-hydrate",
            deadline_ms=10_000,
        ).result(15)
        assert acknowledged.applied

        ingress.begin_presentation(0)
        ingress.submit_frame(image)
        _take_content_presentation(engine, document, content_scene, 0)
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            ingress.submit_frame(image)
            try:
                candidate = egress.read_latest()
            except TimeoutError:
                candidate = None
            if candidate is not None:
                latest = candidate
                offset = ((candidate.height // 2) * candidate.width + candidate.width // 2) * 4
                center_pixel = candidate.pixels[offset : offset + 4]
                if center_pixel == bytes((0x56, 0x34, 0x12, 0xFF)):
                    break
            time.sleep(1 / 60)

        assert latest is not None, events
        assert (latest.width, latest.height) == (1920, 1080)
        assert center_pixel == bytes((0x56, 0x34, 0x12, 0xFF))

        program_frame = None
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            ingress.submit_frame(image)
            try:
                program_frame = program_egress.read_latest()
            except TimeoutError:
                program_frame = None
            if program_frame is not None and _program_pixel_matches(
                bgra_pixel(program_frame, 960, 540), bytes((0x56, 0x34, 0x12, 0xFF))
            ):
                break
            time.sleep(1 / 60)
        assert program_frame is not None
        assert program_frame.pixel_format is VideoPixelFormat.BGRA
        assert (program_frame.width, program_frame.height) == (1920, 1080)
        assert len(program_frame.pixels) == 1920 * 1080 * 4
        assert _program_pixel_matches(
            bgra_pixel(program_frame, 960, 540), bytes((0x56, 0x34, 0x12, 0xFF))
        )
        assert (
            _wait_for_pixel(
                egress,
                x=960,
                y=540,
                expected=bytes((0x56, 0x34, 0x12, 0xFF)),
            )
            is not None
        )

        four_by_three = QImage(800, 600, QImage.Format.Format_ARGB32)
        four_by_three.fill(QColor("#20d020"))
        ingress.submit_frame(four_by_three)
        latest = _wait_for_pixel(
            egress,
            x=960,
            y=540,
            expected=bytes((0x20, 0xD0, 0x20, 0xFF)),
        )
        publisher = ingress._publisher
        publisher_sequence = getattr(publisher, "_sequence", None)
        assert latest is not None, (publisher_sequence, events)
        assert bgra_pixel(latest, 239, 540) == bytes((0, 0, 0, 0xFF))
        assert bgra_pixel(latest, 240, 540) == bytes((0x20, 0xD0, 0x20, 0xFF))
        assert bgra_pixel(latest, 1679, 540) == bytes((0x20, 0xD0, 0x20, 0xFF))
        assert bgra_pixel(latest, 1680, 540) == bytes((0, 0, 0, 0xFF))

        sixteen_by_nine = QImage(1280, 720, QImage.Format.Format_ARGB32)
        sixteen_by_nine.fill(QColor("#d0d020"))
        green = bytes((0x20, 0xD0, 0x20, 0xFF))
        yellow = bytes((0x20, 0xD0, 0xD0, 0xFF))
        black = bytes((0, 0, 0, 0xFF))
        for cycle in range(8):
            ingress.submit_frame(sixteen_by_nine)
            latest = _wait_for_clean_aspect_transition(
                egress,
                ingress=ingress,
                engine=engine,
                stage=f"aspect cycle {cycle}: 4:3 to 16:9",
                previous_center=green,
                previous_edge=black,
                next_center=yellow,
                next_edge=yellow,
            )
            assert bgra_pixel(latest, 1919, 540) == yellow

            ingress.submit_frame(four_by_three)
            latest = _wait_for_clean_aspect_transition(
                egress,
                ingress=ingress,
                engine=engine,
                stage=f"aspect cycle {cycle}: 16:9 to 4:3",
                previous_center=yellow,
                previous_edge=yellow,
                next_center=green,
                next_edge=black,
            )
            assert bgra_pixel(latest, 240, 540) == green

        # Image framing is applied to the 4:3 source before the scene uses it. A 4:3
        # image normally has black side bars in the 16:9 scene; zooming it to
        # 2x must cover both edges in the composed output.
        ingress.begin_presentation(1)
        ingress.set_image_transform(
            ImageTransform(1.0, 0.0, 0.0),
            media_epoch=1,
            canvas_width=1920,
            canvas_height=1080,
            animate=False,
        )
        ingress.submit_frame(four_by_three)
        _take_content_presentation(engine, document, content_scene, 1)
        framed_identity = _wait_for_pixel(
            egress,
            x=0,
            y=540,
            expected=black,
            timeout=8.0,
        )
        assert framed_identity is not None

        # A future target is retained but cannot mutate the outgoing epoch.
        ingress.set_image_transform(
            ImageTransform(2.0, 0.0, 0.0),
            media_epoch=2,
            canvas_width=1920,
            canvas_height=1080,
            animate=False,
        )
        time.sleep(0.1)
        try:
            still_identity = egress.read_latest()
        except TimeoutError:
            still_identity = None
        if still_identity is not None:
            assert bgra_pixel(still_identity, 0, 540) == black

        ingress.begin_presentation(2)
        ingress.submit_frame(four_by_three)
        _take_content_presentation(engine, document, content_scene, 2)
        zoomed = _wait_for_pixel(
            egress,
            x=0,
            y=540,
            expected=green,
            timeout=8.0,
        )
        assert zoomed is not None
        assert bgra_pixel(zoomed, 1919, 540) == green

        # Arming a future presentation without supplying its first pixels must
        # preserve the currently published presentation. Identity becomes
        # visible atomically with a frame, so there is no black watchdog state
        # and no way to relabel the previous image as the future epoch.
        ingress.begin_presentation(3)
        time.sleep(0.25)
        try:
            still_preserved = egress.read_latest()
        except TimeoutError:
            still_preserved = None
        if still_preserved is not None:
            assert bgra_pixel(still_preserved, 960, 540) == green

        # The first frame makes the epoch ready; accepted Take commits it without
        # altering the preserved owner's texture while pixels are in transit.
        ingress.submit_frame(sixteen_by_nine)
        _take_content_presentation(engine, document, content_scene, 3)
        late = _wait_for_pixel(
            egress,
            x=960,
            y=540,
            expected=yellow,
            timeout=8.0,
        )
        assert late is not None
        assert late.sequence > zoomed.sequence

        # Recovery and deferred replay must leave the logical owner healthy so
        # another playback request can still complete normally.
        ingress.set_image_transform(
            ImageTransform(1.0, 0.0, 0.0),
            media_epoch=4,
            canvas_width=1920,
            canvas_height=1080,
            animate=False,
        )
        ingress.begin_presentation(4)
        ingress.submit_frame(four_by_three)
        _take_content_presentation(engine, document, content_scene, 4)
        resumed = _wait_for_pixel(
            egress,
            x=960,
            y=540,
            expected=green,
            timeout=8.0,
        )
        assert resumed is not None
        assert resumed.sequence > late.sequence

    finally:
        ingress.close()
        egress.close()
        program_egress.close()
        unsubscribe()
        engine.stop()


@pytest.mark.parametrize("dimensions", [(800, 600), (3840, 2880)], ids=["small", "oversized"])
def test_libobs_image_framing_preserves_aspect_and_normalized_pan(dimensions: tuple[int, int]) -> None:
    engine = create_libobs_scene_engine()

    ingress = ContentFrameIngressController(
        publisher_factory=SharedMemoryContentPublisher,
        maximum_fps=30,
        canvas_width=1920,
        canvas_height=1080,
    )
    egress = BgraEgress(1920, 1080, channel_id="solin-preview")
    document, content_scene = _content_document()
    try:
        capabilities = engine.start(
            session_id="libobs-image-framing",
            deadline_ms=10_000,
        ).result(15)
        assert capabilities.hardware_compositing
        acknowledged = engine.hydrate(
            SceneEngineSnapshot(
                session_id="libobs-image-framing",
                sequence=1,
                document=document,
                active_scenes=tuple((bus_id, content_scene.id) for bus_id in BusId),
                render_enabled=(
                    (BusId.MEDIA_WINDOWS, True),
                    (BusId.VIRTUAL_CAMERA, True),
                    (BusId.EDITOR, True),
                ),
                output_enabled=(
                    (BusId.MEDIA_WINDOWS, True),
                    (BusId.VIRTUAL_CAMERA, False),
                    (BusId.EDITOR, False),
                ),
                content_ingress=ingress.descriptor,
                preview_egress=egress.descriptor,
            ),
            request_id="libobs-image-framing-hydrate",
            deadline_ms=10_000,
        ).result(15)
        assert acknowledged.applied

        ingress.set_image_transform(
            ImageTransform(2.0, 0.25, 0.25),
            media_epoch=1,
            canvas_width=1920,
            canvas_height=1080,
            animate=False,
        )
        ingress.begin_presentation(1)
        quadrants = _quadrant_image(*dimensions)
        red = bytes((0x20, 0x20, 0xE0, 0xFF))
        green = bytes((0x20, 0xD0, 0x20, 0xFF))
        blue = bytes((0xE0, 0x40, 0x20, 0xFF))
        yellow = bytes((0x20, 0xD0, 0xE0, 0xFF))
        probe = PixelWaitProbe()
        output = None
        ingress.submit_frame(quadrants)
        _take_content_presentation(engine, document, content_scene, 1)
        deadline = time.monotonic() + 8.0
        while output is None and time.monotonic() < deadline:
            ingress.submit_frame(quadrants)
            output = _wait_for_pixel(
                egress,
                x=200,
                y=900,
                expected=blue,
                timeout=0.1,
                probe=probe,
            )

        assert output is not None, pformat({
            "expected_blue": blue.hex(),
            "egress": probe.observation(),
            "ingress": _image_framing_ingress_observation(ingress),
            "engine": _engine_observation(engine),
        }, width=120)
        samples = [
            (x, y, bgra_pixel(output, x, y))
            for y in (0, 100, 200, 400, 539, 540, 700, 900, 1079)
            for x in (0, 100, 200, 500, 959, 960, 1400, 1700, 1919)
        ]
        assert bgra_pixel(output, 200, 200) == red, samples
        assert bgra_pixel(output, 1700, 200) == green
        assert bgra_pixel(output, 200, 900) == blue
        assert bgra_pixel(output, 1700, 900) == yellow
        assert bgra_pixel(output, 1200, 700) == red

        # Retargeting the same retained image to a centered zoom exercises
        # negative X and Y simultaneously. It must crop proportionally instead
        # of stretching the bottom-right source edge over the destination.
        publisher = ingress._publisher
        assert isinstance(publisher, SharedMemoryContentPublisher)
        image_publications = publisher._sequence

        points = ((1200, 200), (1200, 700), (1200, 900), (980, 560),
                  (1198, 700), (1199, 700), (1201, 700), (1202, 700),
                  (1200, 698), (1200, 699), (1200, 701), (1200, 702))
        failures = []
        for iteration in range(12):
            ingress.set_image_transform(
                ImageTransform(2.0, 0.25, 0.25),
                media_epoch=1, canvas_width=1920, canvas_height=1080, animate=False,
            )
            assert _wait_for_pixel(egress, x=1200, y=700, expected=red, timeout=8.0) is not None
            started = time.monotonic()
            ingress.set_image_transform(
                ImageTransform(2.0, 0.0, 0.0),
                media_epoch=1, canvas_width=1920, canvas_height=1080, animate=True,
            )
            selected = False
            trace = []
            while time.monotonic() < started + 3.0:
                frame = egress.read_latest()
                if frame is None:
                    time.sleep(1 / 240)
                    continue
                pixels = tuple(bgra_pixel(frame, *point).hex() for point in points)
                if not trace or trace[-1][2] != pixels:
                    trace.append((round(time.monotonic() - started, 3), frame.sequence, pixels))
                if not selected and pixels[0] == green.hex():
                    selected = True
                    if pixels[1] != yellow.hex():
                        failures.append((iteration, trace[-1]))
            print(f"IMAGE_TRACE size={dimensions} iteration={iteration} {trace}", flush=True)
        assert not failures, failures
        return

        ingress.set_image_transform(
            ImageTransform(2.0, 0.0, 0.0),
            media_epoch=1,
            canvas_width=1920,
            canvas_height=1080,
            animate=True,
        )
        probe = PixelWaitProbe()
        centered = _wait_for_pixel(
            egress,
            x=1200,
            y=200,
            expected=green,
            timeout=8.0,
            probe=probe,
        )
        assert centered is not None, pformat({
            "stage": "centered zoom",
            "expected_green": green.hex(),
            "egress": probe.observation(),
            "ingress": _image_framing_ingress_observation(ingress),
            "engine": _engine_observation(engine),
        }, width=120)
        assert bgra_pixel(centered, 200, 200) == red
        assert bgra_pixel(centered, 200, 900) == blue
        assert bgra_pixel(centered, 1200, 700) == yellow
        assert bgra_pixel(centered, 1200, 900) == yellow
        black = bytes((0, 0, 0, 255))
        ingress.set_image_transform(
            ImageTransform(1.0, 0.0, 0.0),
            media_epoch=1,
            canvas_width=1920,
            canvas_height=1080,
            animate=True,
        )
        assert _wait_for_pixel(egress, x=50, y=540, expected=black, timeout=8.0) is not None
        assert publisher._sequence == image_publications
    finally:
        ingress.close()
        egress.close()
        engine.stop()
