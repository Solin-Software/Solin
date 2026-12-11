"""Hold the finished black Program frame without interrupting the renderer."""

from textwrap import dedent

import pytest


@pytest.fixture(autouse=True)
def hold_program_destination(request, monkeypatch, tmp_path):
    module = request.module
    create_engine = module._create_native_transition_engine
    wait_for = module._wait_for
    blocked = tmp_path / "black-frame-blocked"
    released = tmp_path / "black-frame-released"

    def create(path, **kwargs):
        engine = create_engine(path, **kwargs)
        script = path / "native_transition_engine.py"
        hook = dedent(f"""
            from pathlib import Path
            from solin.core.scenes.libobs_program_egress import LibobsProgramEgress

            blocked = Path({str(blocked)!r})
            released = Path({str(released)!r})
            on_frame = LibobsProgramEgress._on_frame
            green_seen = False

            def gated(self, planes, linesizes, width, height, fmt, timestamp):
                global green_seen
                if planes and linesizes and width and height:
                    offset = (height // 2) * linesizes[0] + (width // 2) * 4
                    pixel = planes[0][offset:offset + 4]
                    if len(pixel) == 4:
                        green_seen |= pixel[1] >= 240
                        if green_seen and max(pixel[:3]) <= 6 and not released.exists():
                            if not blocked.exists():
                                blocked.touch()
                            return
                on_frame(self, planes, linesizes, width, height, fmt, timestamp)

            LibobsProgramEgress._on_frame = gated
        """)
        script.write_text(hook + script.read_text(encoding="utf-8"), encoding="utf-8")
        return engine

    def wait(predicate, **kwargs):
        if predicate.__name__ == "returned_to_base":
            assert wait_for(blocked.exists, **kwargs), "Renderer never produced its destination"
            assert not predicate(), "Destination was visible while publication was held"
            released.touch()
            print("Released Program egress while the test was waiting for the destination", flush=True)
        return wait_for(predicate, **kwargs)

    monkeypatch.setattr(module, "_create_native_transition_engine", create)
    monkeypatch.setattr(module, "_wait_for", wait)
    yield
    assert blocked.exists(), "The diagnostic never withheld a black Program frame"
    if not released.exists():
        print("Terminal Program frame was withheld through the legacy assertion", flush=True)
