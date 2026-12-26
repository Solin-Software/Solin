"""Immutable composition snapshots and their JSON representation."""

import re
from dataclasses import dataclass, fields
from types import MappingProxyType
from typing import Any, Self

MAX_LAYERS = 64
MAX_PRESETS = 100
BUILTIN_IMAGES = MappingProxyType(
    {
        "botanical": "talk_theme_botanical.svg",
        "classic-blue": "talk_theme_classic_blue.png",
        "soft-photo": "talk_theme_soft_photo.jpg",
    }
)

_ASSET = re.compile(r"[0-9a-f]{64}\.png")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_COLOR = re.compile(r"#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff]")


def is_asset(source: str) -> bool:
    """Only content-addressed user images belong to managed storage."""
    return isinstance(source, str) and _ASSET.fullmatch(source) is not None


def _label(value: str, limit: int = 120) -> None:
    if not isinstance(value, str) or len(value) > limit or not value.strip() or not value.isprintable():
        raise ValueError("Invalid label")


def _identity(key: str, name: str) -> None:
    if not isinstance(key, str) or not _ID.fullmatch(key):
        raise ValueError("Invalid identifier")
    _label(name)


def _color(value: str) -> None:
    if not isinstance(value, str) or not _COLOR.fullmatch(value):
        raise ValueError("Invalid color")


def _number(value: float, low: float = 0, high: float = 1) -> None:
    if type(value) not in (float, int) or not low <= value <= high:
        raise ValueError("Invalid numeric value")


@dataclass(frozen=True, slots=True)
class Layer:
    """Geometry is relative to the canvas. Text uses its painted height.

    An image draft can start empty. Documents and external records require its source.
    """

    id: str
    kind: str
    name: str
    x: float = 0.0
    y: float = 0.0
    width: float = 1.0
    height: float = 1.0
    visible: bool = True
    locked: bool = False
    opacity: float = 1.0
    text: str = ""
    font_family: str = "Arial"
    font_weight: str = "normal"
    font_size: float = 0.06
    color: str = "#FFFFFFFF"
    alignment: str = "left"
    letter_spacing: float = 0.0
    line_height: float = 1.0
    source: str = ""
    fit: str = "cover"
    zoom: float = 1.0
    offset_x: float = 0.0
    offset_y: float = 0.0
    overlay_color: str = "#000000"
    overlay_opacity: float = 0.0
    blur: float = 0.0

    def __post_init__(self) -> None:
        _identity(self.id, self.name)
        if self.kind not in ("text", "image"):
            raise ValueError("Invalid layer kind")
        if not isinstance(self.visible, bool) or not isinstance(self.locked, bool):
            raise ValueError("Invalid layer flags")
        for value in (
            self.x,
            self.y,
            self.width,
            self.height,
            self.opacity,
            self.font_size,
            self.overlay_opacity,
            self.blur,
        ):
            _number(value)
        if not self.width or not self.font_size or (self.kind == "image" and not self.height):
            raise ValueError("Invalid layer size")

        if not isinstance(self.text, str) or len(self.text) > 4000 or _CONTROL.search(self.text):
            raise ValueError("Invalid layer text")
        _label(self.font_family, 100)
        if self.font_weight not in ("normal", "medium", "semibold", "bold"):
            raise ValueError("Invalid font weight")
        if self.alignment not in ("left", "center", "right"):
            raise ValueError("Invalid alignment")
        _color(self.color)
        _number(self.letter_spacing, -5, 30)
        _number(self.line_height, 0.75, 2)

        if self.source != "" and (
            self.kind != "image" or not (is_asset(self.source) or self.source in BUILTIN_IMAGES.values())
        ):
            raise ValueError("Invalid image source")
        if self.fit not in ("cover", "contain"):
            raise ValueError("Invalid image fit")
        _number(self.zoom, 0.1, 10)
        _number(self.offset_x, -1, 1)
        _number(self.offset_y, -1, 1)
        _color(self.overlay_color)

    def _require_source(self) -> None:
        if self.kind == "image" and not self.source:
            raise ValueError("Missing image source")

    def to_record(self) -> dict[str, Any]:
        return {key: getattr(self, key) for key in _LAYER_KEYS}

    @classmethod
    def from_record(cls, raw: object) -> Self:
        if not isinstance(raw, dict) or not {"id", "kind", "name"} <= raw.keys() <= _LAYER_FIELDS:
            raise ValueError("Invalid layer record")
        layer = cls(**raw)
        layer._require_source()
        return layer


_LAYER_KEYS = tuple(field.name for field in fields(Layer))
_LAYER_FIELDS = frozenset(_LAYER_KEYS)


@dataclass(frozen=True, slots=True)
class Document:
    """Layers are stored front first, including any full-canvas image at the back."""

    layers: tuple[Layer, ...]
    color: str = "#000000"
    width: int = 1920
    height: int = 1080

    def __post_init__(self) -> None:
        _color(self.color)
        for side in (self.width, self.height):
            if type(side) is not int or not 1 <= side <= 8192:
                raise ValueError("Invalid canvas dimensions")
        if not isinstance(self.layers, tuple) or len(self.layers) > MAX_LAYERS:
            raise ValueError("Invalid layer stack")
        seen: set[str] = set()
        for layer in self.layers:
            if not isinstance(layer, Layer) or layer.id in seen:
                raise ValueError("Invalid or duplicate layer")
            layer._require_source()
            seen.add(layer.id)

    def to_record(self) -> dict[str, Any]:
        return {
            "layers": [layer.to_record() for layer in self.layers],
            "color": self.color,
            "width": self.width,
            "height": self.height,
        }

    @classmethod
    def from_record(cls, raw: object) -> Self:
        if not isinstance(raw, dict) or raw.keys() - {"layers", "color", "width", "height"}:
            raise ValueError("Invalid document record")
        layers = raw.get("layers")
        if not isinstance(layers, list) or len(layers) > MAX_LAYERS:
            raise ValueError("Invalid layer stack")
        return cls(**{**raw, "layers": tuple(Layer.from_record(layer) for layer in layers)})


@dataclass(frozen=True, slots=True)
class Preset:
    id: str
    name: str
    document: Document

    def __post_init__(self) -> None:
        _identity(self.id, self.name)
        if not isinstance(self.document, Document):
            raise ValueError("Invalid preset document")

    def to_record(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "document": self.document.to_record()}

    @classmethod
    def from_record(cls, raw: object) -> Self:
        if not isinstance(raw, dict) or raw.keys() != {"id", "name", "document"}:
            raise ValueError("Invalid preset record")
        return cls(raw["id"], raw["name"], Document.from_record(raw["document"]))
