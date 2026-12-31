"""Project an authored layer onto its input pixels, in local axes before mirror and rotation."""

from dataclasses import dataclass

type Size = tuple[int, int]
type Crop = tuple[int, int, int, int]


@dataclass(frozen=True, slots=True)
class Frame:
    """Visible input pixels and their drawing size and offset from the layer center."""

    crop: Crop
    dx: float
    dy: float
    width: float
    height: float


def pixel_crop(crop: dict, size: Size) -> Crop:
    width, height = size

    def edge(side: str, extent: int, used: int = 0) -> int:
        return max(0, min(round(crop.get(side, 0) * extent), extent - used - 1))

    left, top = edge("left", width), edge("top", height)
    return left, top, edge("right", width, left), edge("bottom", height, top)


def _clip_axis(
    pixels: int, scale: float, extent: float, start: float, end: float, first: int, last: int
) -> tuple[int, int, float, float]:
    """Intersect the fitted image with a local viewport, before mirroring or rotation."""
    origin = start + (end - start - (pixels - first - last) * scale) / 2 - first * scale
    # Expanding past an earlier source crop can reveal those pixels again.
    start_px = max(first - max(0, start / scale), -origin / scale, 0)
    end_px = min(pixels - last + max(0, (extent - end) / scale), (extent - origin) / scale, pixels)
    if start_px >= end_px:
        return 0, 0, 0, 0
    low, high = round(start_px), round(end_px)
    if low == high:
        # A nonempty viewport can cover less than one input pixel at high zoom.
        low = int((start_px + end_px) / 2)
        high = low + 1
    # Use the same integer texel boundaries for the draw rectangle and OBS crop.
    size = (high - low) * scale
    return low, pixels - high, origin + low * scale + (size - extent) / 2, size


def fitted_frame(layer: dict, size: Size, width: float, height: float) -> Frame | None:
    """Recover the box before the Alt gesture and fit exactly once at the current input size."""
    crop = layer["crop"]
    basis = crop.get("beforeFit", crop)
    if layer["fit"] == "stretch":
        return Frame(pixel_crop(crop, size), 0, 0, width, height)
    left, top, right, bottom = pixel_crop(basis, size)
    # Both crops use the same normalized footprint. Their edge differences
    # locate the original fit box relative to the current handle rectangle.
    full_w = width / (1 - (crop["left"] + crop["right"]))
    full_h = height / (1 - (crop["top"] + crop["bottom"]))
    x = (basis["left"] - crop["left"]) * full_w
    y = (basis["top"] - crop["top"]) * full_h
    w = full_w * (1 - (basis["left"] + basis["right"]))
    h = full_h * (1 - (basis["top"] + basis["bottom"]))
    fit = min if layer["fit"] == "contain" else max
    scale = fit(w / (size[0] - left - right), h / (size[1] - top - bottom))
    left, right, dx, w = _clip_axis(size[0], scale, width, x, x + w, left, right)
    top, bottom, dy, h = _clip_axis(size[1], scale, height, y, y + h, top, bottom)
    if w <= 0 or h <= 0:
        return None
    return Frame((left, top, right, bottom), dx, dy, w, h)
