"""Pixel coverage for the player Preview's fit against its fullscreen surface."""

from __future__ import annotations

import subprocess
import sys

from tests._paths import REPO_ROOT, checkout_python_env


def test_native_player_preview_fits_portrait_and_landscape_destinations():
    result = subprocess.run(
        [sys.executable, "-m", __name__], cwd=REPO_ROOT, env=checkout_python_env(),
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _check_preview_pixels():
    from contextlib import ExitStack
    from types import SimpleNamespace
    from unittest.mock import patch

    from pylibobs import display

    from solin.core.media.obs_runtime import ObsRuntime
    from solin.core.media.obs_source_render import render_source_to_bgra, shutdown
    from solin.core.scenes.ipc_protocol import SceneIpcEnvelope
    from solin.core.scenes.libobs_sidecar import LibobsSidecarEngine

    runtime = ObsRuntime()

    def start_runtime():
        runtime.ensure_started(width=160, height=90)
        return runtime

    class Display:
        def __init__(self, _handle, width, height, _background):
            self.resize(width, height)

        def resize(self, width, height):
            self.size = width, height

        def add_draw_callback(self, draw):
            self.draw = draw

        def release(self):
            pass

    engine = LibobsSidecarEngine(start_runtime)
    with ExitStack() as stack:
        stack.callback(engine.shutdown)
        stack.callback(shutdown)
        engine.handle(SceneIpcEnvelope(
            message_type="hello", request_id="preview-fit", session_id="preview-fit",
            process_generation="preview-fit", sequence=1, document_revision=0,
            deadline_monotonic_ms=2**63 - 1, payload={},
        ))
        graph, output = engine._scene_graph, engine._window_output
        assert graph is not None and output is not None
        displays = []

        def create_display(*args):
            target = Display(*args)
            displays.append(target)
            return target

        output._display_factory = create_display

        def render(width, height, dpr=1):
            output.set_targets([{
                "bus_id": "preview", "native_handle": 1, "width": width, "height": height,
                "device_pixel_ratio": dpr,
            }])
            rendered = []

            def readback(pointer, canvas_w, canvas_h, target_w, target_h):
                viewport = display._letterbox_viewport(canvas_w, canvas_h, target_w, target_h)
                assert viewport is not None
                left, top, viewport_w, viewport_h = viewport
                frame = render_source_to_bgra(
                    SimpleNamespace(_ptr=pointer), viewport_w, viewport_h,
                    canvas_width=canvas_w, canvas_height=canvas_h, opaque_background=True,
                )
                assert frame is not None
                pixels, stride = frame

                def lit(x, y):
                    if not (left <= x < left + viewport_w and top <= y < top + viewport_h):
                        return False
                    return pixels[(y - top) * stride + (x - left) * 4] > 200

                rendered.append((
                    lit(target_w // 2, target_h // 2), lit(4, target_h // 2),
                    lit(target_w // 2, 4), lit(target_w // 2, target_h - 5),
                ))

            with patch.object(display, "render_source_letterboxed", readback):
                assert len(displays) == 1
                displays[0].draw(*displays[0].size)
            return rendered

        for content_width, content_height in ((64, 96), (96, 64)):
            source = runtime.ob.Source.create_private("color_source_v3", "preview-fit-content", {
                "color": 0xFFFFFFFF, "width": content_width, "height": content_height,
            })
            stack.callback(source.release)
            with output.hydrate_lock, graph.content_presentation(source, media_only_source=source) as presentation:
                presentation.commit()
                graph.set_media_preview_enabled(True)

            if content_height > content_width:
                assert render(32, 48, dpr=2) == [(True, True, True, True)], "portrait should fill portrait fullscreen"
                assert render(96, 64) == [(True, False, True, True)], "portrait should pillarbox in landscape"
            else:
                assert render(96, 64) == [(True, True, True, True)], "landscape should fill landscape fullscreen"
                assert render(32, 48, dpr=2) == [(True, True, False, False)], "landscape should letterbox in portrait"


if __name__ == "__main__":
    _check_preview_pixels()
