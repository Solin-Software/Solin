"""Normalized still-image placement shared by operator and projection renderers."""

from dataclasses import dataclass
from math import isfinite
from typing import Self


@dataclass(frozen=True, slots=True)
class ImageTransform:
    zoom: float = 1.0
    norm_x: float = 0.0
    norm_y: float = 0.0

    def __post_init__(self) -> None:
        if not all(type(v) in (int, float) and isfinite(v) for v in (self.zoom, self.norm_x, self.norm_y)):
            raise ValueError("Invalid framing coordinates")
        if not 0.1 <= self.zoom <= 10:
            raise ValueError("Invalid framing zoom")

    @classmethod
    def from_record(cls, record: object) -> Self:
        """Read version 1 of the optional publication/legacy field."""
        if not isinstance(record, dict) or record.get("version") != 1:
            return cls()
        try:
            raw = (record["zoom"], record["norm_x"], record["norm_y"])
            if any(type(v) not in (str, int, float) for v in raw):
                return cls()
            zoom, x, y = map(float, raw)
            if not isfinite(zoom):
                return cls()
            value = cls(max(0.1, min(10.0, zoom)), x, y)
        except (KeyError, ValueError, OverflowError):
            return cls()
        return cls() if value.equivalent(IDENTITY_IMAGE_TRANSFORM) else value

    def to_record(self) -> dict[str, float] | None:
        if self.equivalent(IDENTITY_IMAGE_TRANSFORM):
            return None
        return dict(
            version=1, zoom=round(self.zoom, 6), norm_x=round(self.norm_x, 6), norm_y=round(self.norm_y, 6)
        )

    def equivalent(self, other: "ImageTransform") -> bool:
        return (
            abs(self.zoom - other.zoom) <= 1e-6
            and abs(self.norm_x - other.norm_x) <= 1e-6
            and abs(self.norm_y - other.norm_y) <= 1e-6
        )

    def placement(self, image: tuple[int, int], frame: tuple[float, float]) -> tuple[float, float, float]:
        """Return center and uniform scale in the target's coordinates."""
        width, height = frame
        scale = min(width / image[0], height / image[1]) * self.zoom
        return (0.5 + self.norm_x) * width, (0.5 + self.norm_y) * height, scale

    def adjusted(
        self,
        image: tuple[int, int],
        aspect: float,
        *,
        factor: float = 1,
        dx: float = 0,
        dy: float = 0,
        constrain: bool,
    ) -> "ImageTransform":
        zoom = max(0.1, min(10.0, self.zoom * factor))
        x, y = self.norm_x + dx, self.norm_y + dy
        if constrain:
            ratio = image[0] / image[1] / aspect
            if abs(zoom - 1) <= 1e-6:
                zoom = 1.0
            cover = max(ratio, 1 / ratio)
            if self.zoom < cover < zoom:
                zoom = cover
            limit_x = max(0.0, (min(1.0, ratio) * zoom - 1) / 2)
            limit_y = max(0.0, (min(1.0, 1 / ratio) * zoom - 1) / 2)
            x = max(-limit_x, min(limit_x, x))
            y = max(-limit_y, min(limit_y, y))
        return ImageTransform(zoom, x, y)


IDENTITY_IMAGE_TRANSFORM = ImageTransform()
