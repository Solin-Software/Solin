"""Exercise real OBS scene and transition pixels in a disposable process."""

import os
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path
from queue import SimpleQueue
from threading import Event
from time import monotonic
from unittest.mock import patch

import pytest

from solin.core.media.paths import runtime_root
from solin.core.media.sidecar.graph import View
from solin.core.media.sidecar.player import Player
from solin.core.media.sidecar.runtime import Runtime
from solin.core.scenes.room import ROOM_SCENE_PREFIX


def _camera_image(runtime: Runtime, player: Player, tick: Event, layer: dict) -> None:
    """Render a private draft and the live image from one synthetic camera."""
    ob, graph = runtime.ob, player.graph
    camera = dict(id="camera", kind="local", deviceId="synthetic", mode={})
    scene = dict(
        id="stage", transition=None, layers=[layer | dict(kind="camera", sourceId="camera", crop={})]
    )
    target = "@feed:image"
    config = dict(
        document=dict(scenes=[scene], cameras=[camera], transition=dict(kind="cut", duration=0)),
        sceneId="",
        layerId="",
        liveId="stage",
        profileId="test",
        feeds={target: "@camera:camera"},
        imageDrafts={target: {}},
    )
    with ExitStack() as stack:
        local = stack.enter_context(
            patch("solin.core.cameras.settings.local", return_value=(ob.FRAME_SOURCE_ID, {}))
        )
        live = graph.add(160, 90, pytest.fail, audience=True)
        preview = graph.add(160, 90, pytest.fail, feed=target)
        stack.callback(graph.remove, live)
        stack.callback(graph.remove, preview)
        assert graph.configure(config)["imageAdjustmentsAvailable"]
        assert graph._selection
        raw = graph._selection.camera_sources["camera"]
        # A single gray detail against a darker patch makes sharpening observable.
        row = bytes((90, 90, 90, 255)) * 40 + bytes((20, 130, 250, 255)) * 120
        center = (45 * 160 + 20) * 4
        pixels = row * 90
        pixels = pixels[:center] + bytes((140, 140, 140, 255)) + pixels[center + 4 :]

        def sample(view: View) -> str:
            with runtime.graphics():
                source, _ = graph.program_frame(view)
                if source is None:
                    return ""
                data, stride = ob.render_source_to_bgra(source, *view.size)
            offset = 45 * stride + 80 * 4
            b, g, r = data[offset : offset + 3]
            if data[45 * stride + 20 * 4] > 180:
                return "sharp"
            if min(b, g, r) > 70 and max(b, g, r) - min(b, g, r) < 5:
                return "gray"
            return "color" if r > 180 and b < 50 else ""

        def expect(pair: tuple[str, str]) -> None:
            deadline = monotonic() + 3
            while True:
                tick.clear()
                ob.push_video_frame(raw, pixels, 160, 90)
                assert tick.wait(deadline - monotonic())
                actual = sample(live), sample(preview)
                if actual == pair:
                    return
                assert monotonic() < deadline, (pair, actual)

        expect(("color", "color"))
        graph.image_draft({target: dict(sharpness=50)})
        expect(("color", "sharp"))
        gray = dict(saturation=-100)
        graph.image_draft({target: gray})
        expect(("color", "gray"))
        graph.image_draft({target: {}})
        expect(("color", "color"))
        camera["image"] = gray
        graph.configure(config)
        expect(("gray", "color"))
        camera["image"] = gray | dict(enabled=False)
        graph.configure(config)
        expect(("color", "color"))
        local.assert_called_once()
        graph.shutdown()


def _four_videos(runtime: Runtime, player: Player, tick: Event, media: dict) -> None:
    """Drive four real asynchronous OBS sources without opening a camera or RTP port."""
    ob, graph = runtime.ob, player.graph
    grid, full, pip = (ROOM_SCENE_PREFIX + key for key in ("grid", "full", "pip"))
    tiles = media | dict(id=grid, kind="participants", sourceId="participants", crop={})
    scenes = [
        dict(id="app", layers=[media]),
        dict(id=grid, layers=[tiles]),
        dict(id=full, layers=[media | dict(id=full)]),
        dict(
            id=pip,
            layers=[
                media | dict(id=pip),
                tiles
                | dict(id=pip + "-grid", kind="scene", sourceId=grid, x=0.5, y=0.5, width=0.5, height=0.5),
            ],
        ),
    ]
    cut = dict(kind="cut", duration=0)
    routes: dict = dict(
        document=dict(scenes=[dict(scene, transition=cut) for scene in scenes], cameras=[]),
        sceneId="",
        layerId="",
        profileId="p",
        liveId="app",
        programId="app",
        virtualCamera=False,
        feeds={"@feed:monitor": "@program"},
    )
    room = "@room:part"
    feeds = routes["feeds"] | {"@feed:private": room, "@feed:thumbnail:pip": pip}
    prepared = routes | dict(roomId=room, roomSlots=[1, 2, 3, 4], feeds=feeds)
    with ExitStack() as stack:
        stack.enter_context(patch("solin.core.media.sidecar.cameras.MEDIA_SOURCE_ID", ob.FRAME_SOURCE_ID))
        opened = stack.enter_context(
            patch("solin.core.hosted_meeting.participant_video.ensure_sdp_file", return_value=Path("test"))
        )
        clock = stack.enter_context(patch("solin.core.cameras.frames.monotonic", return_value=0.0))
        live = graph.add(160, 90, pytest.fail, audience=True)
        program = graph.add(160, 90, pytest.fail, feed="@feed:monitor")
        stack.callback(graph.remove, live)
        stack.callback(graph.remove, program)
        private = graph.add(320, 180, pytest.fail, feed="@feed:private")
        card = graph.add(320, 180, pytest.fail, feed="@feed:thumbnail:pip")
        stack.callback(graph.remove, private)
        stack.callback(graph.remove, card)

        def check_icons(view: View, slots: tuple[int, ...], *, inset: bool = False) -> None:
            with runtime.graphics():
                source, _ = graph.program_frame(view)
                assert source is not None
                pixels, stride = ob.render_source_to_bgra(source, *view.size)
            w, h = view.size
            if inset:
                w, h = w // 2, h // 2
            for slot in slots:
                row, col = divmod(slot - 1, 2)
                x = (w if inset else 0) + col * w // 2 + w // 4
                y = (h if inset else 0) + row * h // 2

                def light(dx: int, dy: float, x: int = x, y: int = y) -> bool:
                    offset = round(y + dy * h / 2) * stride + (x + dx) * 4
                    return min(pixels[offset : offset + 3]) > 160

                # A round head, a gap, wider shoulders and a contrasting background.
                shoulder = round(0.08 * w / 2)
                assert light(0, 0.38) and not light(shoulder, 0.38), (view.feed, slot, "head")
                assert not light(0, 0.52) and light(shoulder, 0.61), (view.feed, slot, "body")
                assert not light(0, 0.84)

        graph.configure(routes)
        silent = prepared | dict(roomVideoSlots=())
        assert graph.configure(silent)["roomReady"]
        all_slots = (1, 2, 3, 4)
        check_icons(private, all_slots)
        check_icons(card, all_slots, inset=True)
        assert graph.configure(silent | dict(liveId=grid, programId=grid))["roomReady"]
        for view in (live, program):
            check_icons(view, all_slots)
        opened.assert_not_called()
        assert graph.configure(prepared)["roomReady"]
        check_icons(private, all_slots)
        assert graph._captures
        inputs = tuple(entry.source for entry in graph._captures._sources.values())
        assert len(inputs) == 4
        corners = ((40, 22), (120, 22), (40, 67), (130, 74))
        inset = ((100, 56), (140, 56), (100, 79), (140, 79))

        def sample(view: View) -> tuple[int, ...]:
            with runtime.graphics():
                source, _ = graph.program_frame(view)
                data, stride = ob.render_source_to_bgra(source, *view.size)

            def color(offset: int) -> int:
                blue, _, red = data[offset : offset + 3]
                return -1 if red > 200 else round(blue / 60)

            return tuple(color(y * stride + x * 4) for x, y in (*corners, *inset))

        colors = (1, 2, 3, 4)

        def expect(expected: tuple[int, ...]) -> None:
            deadline = monotonic() + 3
            while True:
                tick.clear()
                for source, color in zip(inputs, colors, strict=True):
                    ob.push_video_frame(source, bytes((color * 60, 0, 0, 255)) * (64 * 36), 64, 36)
                assert tick.wait(deadline - monotonic())
                frames = (sample(live), sample(program))
                if graph.status()["roomReady"] and frames == (expected, expected):
                    return
                assert monotonic() < deadline, (expected, frames)

        background = (-1,) * 8
        expect(background)
        for destination in (grid, full, pip, grid):
            result = graph.configure(prepared | dict(liveId=destination, programId=destination))
            assert result["roomReady"] and not result["virtualCamera"]
            if destination == full:
                colors = colors[::-1]
                expect(background)
            elif destination == pip:
                expect((*background[:3], colors[3], *colors))
            else:
                expect(colors + (colors[3],) * 4)
        assert opened.call_count == 4
        take = prepared | dict(liveId=grid, programId=grid)
        partial = take | dict(roomVideoSlots=(1, 3, 4))
        assert graph.configure(partial)["roomReady"]
        for view in (private, live, program):
            check_icons(view, (2,))
        check_icons(card, (2,), inset=True)
        assert sample(live)[0:4:2] == colors[0:4:2]
        # Slot 1 cycled off/on while the sender was busy. Only 1 and 2 may restart.
        resumed = take | dict(roomVideoGenerations={"1": 2, "2": 1})
        assert graph.configure(resumed)["roomReady"]
        for view in (private, live, program):
            check_icons(view, (1, 2))
        assert opened.call_count == 6
        by_id = {key[2]: entry.source for key, entry in graph._captures._sources.items()}
        following = tuple(by_id[f"{room}:{slot}"] for slot in all_slots)
        assert following[2:] == inputs[2:]
        inputs = following
        colors = (2, 1, 2, 1)
        expect(colors + (colors[3],) * 4)

        # Let the observer clock expire independently of the last native texture.
        deadline = monotonic() + 3
        while not all(entry.frames.issue() for entry in graph._captures._sources.values()):
            clock.return_value += 6
            tick.clear()
            assert tick.wait(deadline - monotonic())
        tick.clear()
        assert tick.wait(deadline - monotonic())
        assert graph.status()["roomReady"]
        for view in (live, program, private):
            check_icons(view, all_slots)
        colors = (1, 2, 3, 4)
        expect(colors + (colors[3],) * 4)
        # Expired seats disappear without moving the remaining RTP stream to another slot.
        solo = take | dict(roomSlots=[3])
        assert graph.configure(solo)["roomReady"]
        assert [entry.source for entry in graph._captures._sources.values()] == [inputs[2]]
        inputs, colors = (inputs[2],), (colors[2],)
        expect(colors * 8)
        assert opened.call_count == 6
        assert not graph.configure(routes)["roomReady"]
        assert graph.program_frame(private) == (None, private)
        assert sample(program) == sample(live) == background
        graph.shutdown()


@pytest.mark.skipif(
    os.getenv("SOLIN_TEST_GPU") != "1" or not (runtime_root() / "pylibobs").is_dir(),
    reason="Requires the native GPU runtime",
)
def test_scene_compositor(tmp_path: Path) -> None:
    from PySide6.QtGui import QImage

    image = QImage(64, 32, QImage.Format.Format_RGB32)
    image.fill(0xFFFF0000)
    for x in range(32, 64):
        for y in range(32):
            image.setPixel(x, y, 0xFF0000FF)
    assert image.save(str(tmp_path / "split.png"))
    image.fill(0xFF0000FF)
    assert image.save(str(tmp_path / "participant.png"))
    subprocess.run([sys.executable, "-m", __name__, str(tmp_path / "split.png")], check=True, timeout=30)


def _exercise(path: str) -> None:
    with ExitStack() as stack:
        runtime = Runtime()
        runtime.start()
        stack.callback(runtime.close)
        ob = runtime.ob
        source = ob.Source.create_private("image_source", "split", {"file": path, "unload": False})
        stack.callback(source.release)
        participant = ob.Source.create_private(
            "image_source", "participant", {"file": str(Path(path).with_name("participant.png"))}
        )
        stack.callback(participant.release)
        player = Player(runtime)
        graph = player.graph
        stack.callback(graph.shutdown)
        stack.callback(player.close)
        errors: list[str] = []
        graph.replace_idle(source, static=True)
        tick = Event()
        handle = ob.add_main_render_callback(lambda *_: tick.set())
        stack.callback(ob.remove_main_render_callback, handle)

        def pixels(view: View, samples: tuple[int, ...] = (20, 80, 140)) -> tuple[str, ...]:
            with runtime.graphics():
                rendered, _ = graph.program_frame(view)
                data, stride = ob.render_source_to_bgra(rendered, *view.size)

            def sample(x: int) -> str:
                b, _, r = data[40 * stride + x * 4 : 40 * stride + x * 4 + 3]
                if max(b, r) < 45:
                    return "black"
                if min(b, r) > 45:
                    return "mix"
                return "red" if r > b else "blue"

            return tuple(map(sample, samples))

        def expect(pattern: tuple[str, ...]) -> None:
            deadline = monotonic() + 3
            while (actual := pixels(live)) != pattern:
                tick.clear()
                assert tick.wait(deadline - monotonic()), (pattern, actual)

        crop = dict(left=0, top=0, right=0, bottom=0)
        layer = dict(
            id="a",
            sourceId="content",
            kind="content",
            x=0,
            y=0,
            width=1,
            height=1,
            fit="stretch",
            visible=True,
            rotation=0,
            mirror=False,
            crop=crop | {"right": 0.5},
        )
        red = ("red",) * 3
        assert ob.register_frame_source()
        _four_videos(runtime, player, tick, layer)
        _camera_image(runtime, player, tick, layer)
        blue = ("blue",) * 3
        left = ("red", "black", "black")
        right = left[::-1]

        def scene(key: str, item: dict) -> dict:
            return dict(id=key, layers=[item | {"id": key}], transition=None)

        scenes = [
            scene("red", layer),
            scene("blue", layer | {"mirror": True, "crop": crop | {"left": 0.5}}),
            scene("left", layer | {"width": 0.25}),
            scene("right", layer | {"x": 0.75, "width": 0.25}),
            scene("child", layer | {"kind": "scene", "sourceId": "blue", "crop": crop}),
            scene("mixed", layer | {"width": 0.25}),
            scene("flip", layer | {"crop": crop, "mirror": True}),
            scene("rotated", layer | {"crop": crop, "rotation": 180}),
            scene("overflow", layer | {"width": 2}),
            scene("clipped", layer | {"kind": "scene", "sourceId": "overflow", "crop": crop, "width": 0.4}),
        ]

        mixed = next(item for item in scenes if item["id"] == "mixed")
        mixed["layers"].append(layer | dict(id="cover", kind="scene", sourceId="blue", crop=crop, width=0.25))
        mixed["transition"] = dict(kind="merge", duration=700)

        def select(live_id: str, kind: str = "cut", full: str = "") -> None:
            document = dict(
                scenes=scenes, cameras=[], transition=dict(kind=kind, duration=0 if kind == "cut" else 1000)
            )
            status = graph.configure(
                dict(document=document, liveId=live_id, sceneId="red", profileId="p", layerId=full)
            )
            assert not status["errors"]
            assert status["sizes"]["red"] == dict(width=64, height=32)

        # Read a small conversion of the actual main mix, without activating a platform sink.
        frames: SimpleQueue[str] = SimpleQueue()

        def receive(planes, strides, width, height, _format, _time):
            offset = (height // 2) * strides[0] + (width // 2) * 4
            b, _, r = planes[0][offset : offset + 3]
            frames.put("black" if max(r, b) < 45 else "mix" if min(r, b) > 45 else "red" if r > b else "blue")

        def expect_mix(color: str) -> None:
            deadline = monotonic() + 3
            while frames.get(timeout=max(0, deadline - monotonic())) != color:
                assert monotonic() < deadline, color

        config = dict(
            document=dict(scenes=scenes, cameras=[], transition=dict(kind="dissolve", duration=700)),
            sceneId="",
            liveId="",
            layerId="",
            profileId="p",
        )
        with ExitStack() as monitor:
            handle = ob.add_raw_video_callback(receive, format=int(ob.VideoFormat.BGRA), width=160, height=90)
            monitor.callback(ob.remove_raw_video_callback, handle)
            program = graph.add(160, 90, errors.append, feed="@feed:monitor")
            monitor.callback(graph.remove, program)
            preview = config | dict(feeds={"@feed:monitor": "@program"}, virtualCamera=False)
            graph.configure(preview | dict(programId="blue"))
            expect_mix("blue")
            assert pixels(program) == blue
            graph.configure(preview | dict(programId="red"))
            expect_mix("mix")
            assert pixels(program) == ("mix",) * 3
            expect_mix("red")
            deadline = monotonic() + 3
            while graph.status()["outgoingIds"]:
                tick.clear()
                assert tick.wait(deadline - monotonic())

            assert pixels(program) == red

            # Exercise the real channel and projection without a camera or RTP listener.
            captures = monitor.enter_context(patch("solin.core.media.sidecar.graph.Captures")).return_value
            captures.get.return_value = participant
            captures.issue.return_value = None
            captures.decoded.return_value = True
            live = graph.add(160, 80, errors.append, audience=True)
            room = "@room:synthetic"
            routes = preview | dict(programId="red", liveId="red")
            grid = ROOM_SCENE_PREFIX + "participants"
            scenes.append(scene(grid, layer | dict(kind="participants", sourceId="participants", crop={})))
            prepared = routes | dict(roomId=room, roomSlots=[1])
            try:
                graph.configure(routes)
                assert graph.configure(prepared)["roomReady"]
                assert pixels(program) == pixels(live) == red
                take = prepared | dict(liveId=grid, programId=grid)
                for message, destination in ((take, blue), (prepared, red)):
                    graph.configure(message)
                    expect(("mix",) * 3)
                    expect_mix("mix")
                    expect(destination)
                    expect_mix(destination[0])
                graph.configure(routes)
                captures.retain.assert_called_with(set())
            finally:
                graph.remove(live)

            # Pause a hidden decoder and attach Program twice with no operator surface.
            graph.configure(config)
            expect_mix("black")
            video = Path(__file__).parents[1] / "fixtures/media_extract/video.mp4"
            player.command(dict(type="open", path=str(video), volume=0, rate=1))
            player.command(dict(type="pause"))
            deadline = monotonic() + 6
            while player.snapshot(1)["state"] != "paused":
                tick.clear()
                assert tick.wait(deadline - monotonic())
                player.sample()
            graph.route(False)
            for _ in range(2):
                graph.configure(config | dict(programId="blue"))
                player.set_rendering(graph.rendering)
                expect_mix("red")
                graph.configure(config)
                player.set_rendering(graph.rendering)
                expect_mix("black")
            paused = player.snapshot(1)["position"]
            media = ROOM_SCENE_PREFIX + "media"
            scenes.append(scene(media, layer | dict(crop={})))
            session = prepared | dict(liveId="", programId="blue")
            for route in (session, session | dict(programId=media), session, config | dict(programId="blue")):
                graph.configure(route)
                player.set_rendering(graph.rendering)
                expect_mix("red")
                player.sample()
                state = player.snapshot(1)
                assert state["state"] == "paused" and state["position"] == paused
            player.close()
            graph.route(True)

            live = graph.add(160, 80, errors.append, audience=True)
            editor = graph.add(160, 80, errors.append, editor=True)
            operator = graph.add(160, 80, errors.append)
            for target in (live, editor, operator):
                stack.callback(graph.remove, target)
            feed = graph.add(160, 80, errors.append, feed="tile")
            monitor.callback(graph.remove, feed)
            graph.configure(
                config | dict(programId="blue", liveId="red", sceneId="left", feeds={"tile": "right"})
            )
            expect_mix("blue")
            assert pixels(live) == red and pixels(editor) == left and pixels(feed) == right
            select("red")
            expect_mix("black")
        expect(red)
        graph.draft(layer | {"id": "red", "width": 0.25})
        assert pixels(editor) == left and pixels(live) == red
        graph.draft({})
        assert pixels(editor) == red
        select("child", full="red")
        expect(blue)
        assert pixels(editor)[::2] == ("red", "blue")
        graph.attach(source)
        graph.route(False)
        assert pixels(operator)[::2] == ("red", "blue")
        select("red", "dissolve")
        expect(("mix",) * 3)
        expect(red)
        select("blue", "fade_to_black")
        expect(("black",) * 3)
        expect(blue)
        select("left")
        expect(left)
        select("right", "merge")
        expect(("black", "red", "black"))
        expect(right)
        select("mixed")
        expect(("blue", "red", "black"))
        expect(("blue", "black", "black"))
        select("flip", "merge")
        select("rotated")
        assert pixels(live)[::2] == ("blue", "red")
        select("clipped")
        expect(left)
        select("flip")
        assert pixels(live)[::2] == ("blue", "red")
        select("right")
        graph.close()
        # An interior seek retires the decoder before its replacement is ready.
        assert graph.program_frame(live) == (None, None)
        graph.route(True)
        expect(right)

        # Only substitute the platform input. Exercise the private scene items and actual GPU pixels.
        key = "a" * 32
        settings = dict(
            platform="windows",
            target="test:class:app",
            label="Test",
            priority="title",
            method="auto",
            cursor=False,
            clientArea=True,
        )
        capture = layer | dict(kind="window", sourceId=key, window=settings, crop=crop | {"left": 0.5})
        scenes.append(scene(key, capture))
        with patch(
            "solin.core.media.sidecar.window_capture.create_source",
            side_effect=lambda *_: ob.Source.create_private("image_source", "test-window", {"file": path}),
        ) as opened:
            graph.configure(config | dict(liveId=key, sceneId=key, layerId=key))
            expect(blue)
            assert pixels(editor)[::2] == ("red", "blue")
            graph.configure(config | dict(liveId=key, sceneId=key))
            graph.draft(capture | dict(id=key, crop=crop | {"right": 0.5}))
            assert pixels(editor) == red and pixels(live) == blue
            # A 2:1 window in a 160x40 box spans x=40..120. Trimming the
            # margin and then the image must keep its red/blue boundary at 80.
            box = capture | dict(id=key, y=0.25, height=0.5, fit="contain", crop=crop)
            samples = (44, 76, 84, 116, 124)
            for cut in (0.0, 0.125, 0.375):
                edges = crop | dict(left=cut, beforeFit=crop) if cut else crop
                graph.draft(box | dict(x=cut, width=1 - cut, crop=edges))
                expected = "black" if cut > 0.25 else "red"
                assert pixels(editor, samples) == (expected, "red", "blue", "blue", "black")
                assert pixels(live) == blue
            # At 2.5x magnification the requested edge falls inside a source
            # pixel. Keep both sides of the cut exact and the split stationary.
            full = box | dict(y=0, height=1)
            for edge in (46, 50, 49, 51, 48):
                cut = edge / 160
                edges = crop | dict(left=cut, beforeFit=crop)
                graph.draft(full | dict(x=cut, width=1 - cut, crop=edges))
                # OBS reuses an item's rendered texture until the next video tick.
                tick.clear()
                assert tick.wait(2)
                actual = pixels(editor, (edge - 1, edge, 76, 84))
                assert actual == ("black", "red", "red", "blue"), (edge, actual)
                assert pixels(live) == blue
            # Mirroring moves the same source cut to the opposite edge.
            graph.draft(full | dict(width=0.7, mirror=True, crop=crop | dict(left=0.3, beforeFit=crop)))
            tick.clear()
            assert tick.wait(2)
            assert pixels(editor, (76, 84, 111, 112)) == ("blue", "red", "red", "black")
            graph.draft({})
            assert pixels(editor) == blue
            opened.assert_called_once()
        assert not errors


if __name__ == "__main__":
    _exercise(sys.argv[1])
