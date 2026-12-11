"""Replay the partial editor readback observed during image centering."""

from dataclasses import replace

import pytest


@pytest.fixture(autouse=True)
def replay_partial_frame(request, monkeypatch):
    module = request.module
    set_transform = module.ContentFrameIngressController.set_image_transform
    read_latest = module.BgraEgress.read_latest
    centering = False
    replayed = False
    green = bytes.fromhex("20d020ff")
    yellow = bytes.fromhex("20d0e0ff")
    black = bytes.fromhex("000000ff")

    def set_target(owner, transform, **kwargs):
        nonlocal centering
        result = set_transform(owner, transform, **kwargs)
        if transform == module.ImageTransform(2.0, 0.0, 0.0) and kwargs.get("animate"):
            centering = True
        return result

    def read(egress):
        nonlocal replayed
        frame = read_latest(egress)
        if not centering or replayed or frame is None:
            return frame
        if (
            module.bgra_pixel(frame, 1200, 200) != green
            or module.bgra_pixel(frame, 1200, 700) != yellow
            or module.bgra_pixel(frame, 980, 560) != yellow
        ):
            return None
        replayed = True
        pixels = bytearray(frame.pixels)
        half_width = frame.width // 2
        row = black * (frame.width - half_width)
        for y in range(frame.height // 2, frame.height):
            start = (y * frame.width + half_width) * 4
            pixels[start:start + len(row)] = row
        print("Replayed green probe with a black lower-right quadrant", flush=True)
        return replace(frame, pixels=bytes(pixels))

    monkeypatch.setattr(module.ContentFrameIngressController, "set_image_transform", set_target)
    monkeypatch.setattr(module.BgraEgress, "read_latest", read)
    yield
    assert replayed, "Diagnostic never delivered the partial frame"
