import pytest

from solin.core.media.framing import ImageTransform
from solin.core.media.sidecar.transform_animation import ProjectionTransformAnimation


@pytest.mark.parametrize("size", [(800, 600), (600, 800), (1920, 800)])
def test_zoom_crossing_cover_snaps_once_and_pan_cannot_reveal_a_gap(size):
    aspect = 16 / 9
    ratio = size[0] / size[1] / aspect
    cover = max(ratio, 1 / ratio)
    fit = ImageTransform()
    snapped = fit.adjusted(size, aspect, factor=cover + 0.1, constrain=True)
    assert snapped.zoom == pytest.approx(cover)
    panned = snapped.adjusted(size, aspect, dx=-5, dy=10, constrain=True)
    assert panned.zoom == snapped.zoom
    for width, height in ((1920, 1080), (640, 360)):
        x, y, scale = panned.placement(size, (width, height))
        assert max(x, width - x) <= size[0] * scale / 2 + 1e-6
        assert max(y, height - y) <= size[1] * scale / 2 + 1e-6
    assert panned.adjusted(size, aspect, factor=0.01, constrain=True) == ImageTransform(0.1)


def test_retarget_during_projection_preserves_the_current_position_then_goes_idle():
    now = 0.0
    animation = ProjectionTransformAnimation(clock=lambda: now)
    animation.set_target(ImageTransform(3, 0.5, -0.2), animate=True)
    now = 0.76
    current = animation.sample()
    assert 1 < current.zoom < 3
    animation.set_target(ImageTransform(), animate=True)
    assert animation.sample() == current
    now += 3
    assert animation.sample() == ImageTransform()
    assert not animation.is_active
    animation.set_target(ImageTransform(2), animate=False)
    assert animation.sample() == ImageTransform(2)
    assert not animation.is_active


def test_projection_finishes_at_exact_minimum_zoom_from_maximum():
    now = 0.0
    animation = ProjectionTransformAnimation(clock=lambda: now)
    animation.set_target(ImageTransform(10), animate=False)
    animation.set_target(ImageTransform(0.1), animate=True)
    now = 3.0
    assert animation.sample() == ImageTransform(0.1)
    assert not animation.is_active
