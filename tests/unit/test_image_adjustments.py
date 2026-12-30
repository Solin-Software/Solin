"""Image controls use the same integer limits for editing and storage."""

import pytest

from solin.core.media.image_adjustments import RANGES, normalize_image


def test_neutral_defaults_are_complete_and_independent():
    neutral = normalize_image({})
    assert neutral == dict(enabled=True, brightness=0, gamma=0, saturation=0, contrast=0, hue=0, sharpness=0)
    assert neutral.keys() == RANGES.keys() | {"enabled"}
    image = normalize_image({"enabled": False, "saturation": 50})
    assert image == neutral | {"enabled": False, "saturation": 50}
    assert normalize_image(image) == image
    image["brightness"] = -10
    assert neutral == normalize_image({})


@pytest.mark.parametrize(("key", "bounds"), RANGES.items())
def test_image_controls_accept_inclusive_limits_and_reject_coercion(key, bounds):
    low, high = bounds
    for amount in (low, high):
        assert normalize_image({key: amount})[key] == amount
    for invalid in (low - 1, high + 1, False, True, 0.0, "0", None):
        with pytest.raises(ValueError):
            normalize_image({key: invalid})


@pytest.mark.parametrize("value", [None, [], 0, "", {"enabled": 1}, {"enabled": None}, {"extra": 0}])
def test_image_requires_an_object_with_known_controls(value):
    with pytest.raises(ValueError):
        normalize_image(value)
