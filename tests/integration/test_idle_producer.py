"""Exercise the real idle sources and read pixels in an isolated OBS process."""

import os
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path
from queue import Queue
from threading import Event
from time import monotonic
from typing import Any

import pytest

from solin.core.media.paths import runtime_root
from solin.core.media.sidecar.idle import IdleProducer
from solin.core.media.sidecar.runtime import Runtime


@pytest.mark.skipif(not (runtime_root() / "pylibobs").is_dir(), reason="Requires prepared OBS runtime")
@pytest.mark.skipif(sys.platform.startswith("linux") and not os.getenv("DISPLAY"), reason="Requires X11 EGL")
def test_native_idle_producer(tmp_path: Path) -> None:
    from PySide6.QtGui import QImage

    image = QImage(32, 24, QImage.Format.Format_RGB32)
    image.fill(0xFF0000FF)
    assert image.save(str(tmp_path / "anual.png"))

    def phase(y: int, u: int, v: int) -> bytes:
        planes = bytes([y]) * 768 + bytes([u]) * 192 + bytes([v]) * 192
        return (b"FRAME\n" + planes) * 10

    (tmp_path / "vídeo.y4m").write_bytes(
        b"YUV4MPEG2 W32 H24 F20:1 Ip A1:1 C420jpeg\n" + phase(81, 90, 240) + phase(41, 240, 110)
    )
    subprocess.run([sys.executable, "-m", __name__, str(tmp_path)], check=True, timeout=30)


def _decoder(runtime: Runtime) -> Any:
    # Borrow only while the producer owns the current decoder. Releasing an
    # owning Source wrapper would mark the input removed in libobs.
    decoders = []

    @runtime.ffi.callback("obs_enum_source_cb_t")
    def collect(_data: Any, pointer: Any) -> bool:
        source = runtime.ob.Source.borrow(pointer)
        if source.id == "ffmpeg_source":
            decoders.append(source)
        return True

    runtime.lib.obs_enum_all_sources(collect, runtime.ffi.NULL)
    (decoder,) = decoders
    assert decoder.muted and decoder.volume == 0
    assert not decoder.monitoring_enabled and not decoder.audio_mixers
    settings = decoder.get_settings()
    try:
        assert settings.get_int("speed_percent") == 100
        assert settings.get_bool("looping")
    finally:
        settings.release()
    return decoder


def _exercise(folder: Path) -> None:
    with ExitStack() as stack:
        runtime = Runtime()
        runtime.start()
        stack.callback(runtime.close)
        ob = runtime.ob

        def color(source: Any) -> str:
            assert (source.width, source.height) == (32, 24)
            data, stride = ob.render_source_to_bgra(source, 32, 24)
            # A matching output aspect should fill the left edge, too.
            blue, green, red = data[12 * stride + 4 : 12 * stride + 7]
            assert green < 50 and max(blue, red) > 200, (blue, green, red)
            return "red" if red > blue else "blue"

        image = IdleProducer(runtime, str(folder / "anual.png"), "image")
        stack.callback(image.close)
        image.prepare(Event())
        assert color(image.source) == "blue"
        image.close()

        video = IdleProducer(runtime, str(folder / "vídeo.y4m"), "video")
        stack.callback(video.close)
        errors: Queue[str] = Queue()
        video.on_error = errors.put
        video.prepare(Event())
        scene = video.source
        tick = Event()
        handle = ob.add_main_render_callback(lambda *_: tick.set())
        stack.callback(ob.remove_main_render_callback, handle)

        def expect(expected: str) -> None:
            deadline = monotonic() + 5
            while color(scene) != expected:
                tick.clear()
                assert tick.wait(deadline - monotonic()), f"Missing {expected} frame"

        initial = _decoder(runtime).uuid
        assert color(scene) == "red"
        video.set_live(True)
        expect("blue")
        video.set_live(True)
        expect("red")
        expect("blue")
        assert _decoder(runtime).uuid == initial
        video.set_live(False)
        assert color(scene) == "red"
        video.set_live(True)
        assert color(scene) == "red"
        expect("blue")
        assert video.source is scene
        replacement = _decoder(runtime)
        assert replacement.uuid != initial
        assert errors.empty()
        # A looping source reaching EOF is an asynchronous transport failure.
        runtime.lib.obs_source_media_ended(replacement._ptr)
        assert errors.get(timeout=5) == "idle_unavailable"
        assert color(scene) == "red"


if __name__ == "__main__":
    _exercise(Path(sys.argv[1]))
