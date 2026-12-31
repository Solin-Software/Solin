"""Capture only a disposable test window, including after its process exits."""

import os
import subprocess
import sys
from contextlib import ExitStack, contextmanager
from importlib import import_module
from threading import Event
from time import monotonic
from uuid import uuid4

import pytest

from solin.core.media.paths import runtime_root
from solin.core.media.sidecar.graph import Graph
from solin.core.media.sidecar.runtime import Runtime
from solin.core.media.sidecar.window_capture import discover, platform_name
from solin.features.scenes.commands import edit, fresh


@pytest.mark.parametrize(
    "method",
    ["auto", "wgc"] if sys.platform == "win32" and sys.getwindowsversion().build >= 18362 else ["auto"],
)
@pytest.mark.skipif(
    os.getenv("SOLIN_TEST_GPU") != "1" or not platform_name() or not (runtime_root() / "pylibobs").is_dir(),
    reason="Requires a prepared native runtime and a visible capture desktop",
)
def test_window_capture_reconnects(method):
    if sys.platform == "darwin" and not import_module("Quartz").CGPreflightScreenCaptureAccess():
        pytest.skip("Requires existing macOS Screen Recording access for the test runner")
    subprocess.run([sys.executable, "-m", __name__, method], check=True, timeout=40)


def _show(title: str, color: str) -> None:
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QWidget

    app = QApplication([])
    window = QWidget()
    window.setWindowTitle(title)
    window.setStyleSheet(f"background-color: {color}")
    window.resize(240, 150)
    window.show()
    # Cocoa publishes the native window asynchronously after show().
    assert QTest.qWaitForWindowExposed(window)
    window.repaint()
    print("ready", flush=True)

    app.exec()


@contextmanager
def _window(title: str, color: str):
    with subprocess.Popen(
        [sys.executable, "-m", "tests.integration.test_window_capture", title, color],
        stdout=subprocess.PIPE,
    ) as process:
        try:
            assert process.stdout and process.stdout.readline().strip() == b"ready"
            yield
        finally:
            # A process dying without notice must invalidate the original handle.
            process.kill()


def _exercise(method: str):
    title = f"Solin capture test {uuid4().hex}"
    with ExitStack() as stack:
        runtime = Runtime()
        runtime.start()
        stack.callback(runtime.close)
        graph = Graph(runtime)
        stack.callback(graph.shutdown)
        tick = Event()
        ob = runtime.ob
        handle = ob.add_main_render_callback(lambda *_: tick.set())
        stack.callback(ob.remove_main_render_callback, handle)
        editor = graph.add(96, 54, pytest.fail, editor=True)
        stack.callback(graph.remove, editor)

        def expect(color: str):
            deadline = monotonic() + 7
            while True:
                tick.clear()
                assert tick.wait(deadline - monotonic()), color
                with runtime.graphics():
                    source, _ = graph.program_frame(editor)
                    pixels, stride = ob.render_source_to_bgra(source, *editor.size)
                offset = stride * 27 + 48 * 4
                b, g, r = pixels[offset : offset + 3]
                missing = graph.status()["missingWindowLayerIds"]
                if not color and max(b, g, r) < 40 and missing == [layer_id]:
                    return
                if not missing and color == "red" and r > 170 and max(b, g) < 70:
                    return
                if not missing and color == "blue" and b > 170 and max(r, g) < 70:
                    return

        with _window(title, "red"):
            windows, wgc = discover(runtime)
            assert method != "wgc" or wgc
            (selected,) = [row for row in windows if title in row["label"]]
            if sys.platform == "darwin":
                with _window(title, "green"):
                    assert selected not in discover(runtime)[0], "Duplicate titles must not be selectable"
            assert runtime.lib.obs_get_module(b"win-capture") == runtime.ffi.NULL
            settings = dict(
                selected,
                platform=platform_name(),
                priority="title",
                method=method,
                cursor=False,
                clientArea=True,
            )
            doc = fresh(("Default", "Media", "Capture"), [])
            target = doc["scenes"][1]
            edit({}, doc, "addLayer", dict(sceneId=target["id"], kind="window", name="Test", window=settings))
            layer_id = target["layers"][0]["id"]
            graph.configure(
                dict(
                    document=dict(doc, cameras=[]),
                    profileId="profile",
                    sceneId=target["id"],
                    layerId="",
                    liveId="",
                )
            )
            expect("red")
        expect("")
        with _window(title, "blue"):
            expect("blue")


if __name__ == "__main__":
    if len(sys.argv) == 3:
        _show(*sys.argv[1:])
    else:
        _exercise(sys.argv[1])
