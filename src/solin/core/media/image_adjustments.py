"""Integer image controls shared by video sources and their editors."""

RANGES: dict[str, tuple[int, int]] = {
    "brightness": (-100, 100),
    "gamma": (-300, 300),
    "saturation": (-100, 500),
    "contrast": (-400, 400),
    "hue": (-180, 180),
    "sharpness": (0, 100),
}
_FIELDS = RANGES.keys() | {"enabled"}


def normalize_image(value: object) -> dict:
    """Fill omitted controls with neutral values and retain settings when disabled."""
    if not isinstance(value, dict) or not value.keys() <= _FIELDS:
        raise ValueError("invalid")
    enabled = value.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ValueError("invalid")
    image: dict[str, int | bool] = {"enabled": enabled}
    for key, (low, high) in RANGES.items():
        amount = value.get(key, 0)
        if type(amount) is not int or not low <= amount <= high:
            raise ValueError("invalid")
        image[key] = amount
    return image
