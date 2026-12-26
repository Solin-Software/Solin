"""Localized templates and packaged artwork for compositions."""

from pathlib import Path
from uuid import UUID, uuid5

from PySide6.QtCore import QCoreApplication

from .model import BUILTIN_IMAGES, Document, Layer, Preset

_ASSETS = Path(__file__).resolve().parents[2] / "ui" / "compositions" / "assets"
_NAMESPACE = UUID("db411d35-6ae1-4fb2-b042-f3818f130ac3")


def asset_path(source: str) -> Path | None:
    """Resolve only packaged basenames, never user files or URLs."""
    return _ASSETS / source if source in BUILTIN_IMAGES.values() else None


def _layer_id(preset: str, role: str) -> str:
    return str(uuid5(_NAMESPACE, f"builtin:{preset}:{role}"))


def _background(preset: str, *, overlay_color: str = "#000000", overlay_opacity: float = 0.0) -> Layer:
    return Layer(
        _layer_id(preset, "background"),
        "image",
        QCoreApplication.translate("Compositions", "Background"),
        locked=True,
        source=BUILTIN_IMAGES[preset],
        overlay_color=overlay_color,
        overlay_opacity=overlay_opacity,
    )


def builtins() -> tuple[Preset, ...]:
    """Read translations at construction time, leaving saved content untouched."""
    title = QCoreApplication.translate("Compositions", "Talk title")
    example = QCoreApplication.translate("Compositions", "Imitate Jehovah's mercy")
    speaker = QCoreApplication.translate("Compositions", "Speaker")
    name = QCoreApplication.translate("Compositions", "Name")
    congregation = QCoreApplication.translate("Compositions", "Congregation")

    botanical = "botanical"
    botanical_layers = (
        Layer(
            _layer_id(botanical, "title"),
            "text",
            title,
            text=example,
            x=0.155,
            y=0.30,
            width=0.72,
            font_size=144 / 1080,
            font_weight="bold",
            color="#FF3A4E42",
        ),
        Layer(
            _layer_id(botanical, "label"),
            "text",
            QCoreApplication.translate("Compositions", "Public talk"),
            text=QCoreApplication.translate("Compositions", "PUBLIC TALK"),
            x=0.155,
            y=0.645,
            width=0.72,
            font_size=0.05,
            color="#FF5A7A62",
            letter_spacing=2.5,
        ),
        _background(botanical),
    )

    blue = "classic-blue"
    blue_layers = (
        Layer(
            _layer_id(blue, "title"),
            "text",
            title,
            text=example,
            x=0.1,
            y=0.195,
            width=0.8,
            font_size=150 / 1080,
            font_family="Lato",
            line_height=1.2,
        ),
        Layer(
            _layer_id(blue, "speaker"),
            "text",
            speaker,
            text=name,
            x=184.80676 / 1920,
            y=(899.1012 - 80) / 1080,
            width=0.8,
            font_size=80 / 1080,
            font_family="Lato",
        ),
        Layer(
            _layer_id(blue, "congregation"),
            "text",
            congregation,
            text=congregation,
            x=184.80676 / 1920,
            y=0.854,
            width=0.8,
            font_size=52 / 1080,
            font_family="Lato",
        ),
        _background(blue),
    )

    photo = "soft-photo"
    photo_layers = (
        Layer(
            _layer_id(photo, "title"),
            "text",
            title,
            text=example,
            x=0.10,
            y=0.245,
            width=0.76,
            font_size=132 / 1080,
            font_family="Lato",
            font_weight="bold",
            color="#D2FFE6C9",
            line_height=1.03,
        ),
        Layer(
            _layer_id(photo, "speaker"),
            "text",
            speaker,
            text=name,
            x=0.10,
            y=0.735,
            width=0.65,
            font_size=68 / 1080,
            font_family="Lato",
            font_weight="semibold",
            color="#D2FFE6C9",
        ),
        Layer(
            _layer_id(photo, "congregation"),
            "text",
            congregation,
            text=congregation,
            x=0.10,
            y=0.820,
            width=0.65,
            font_size=48 / 1080,
            font_family="Lato",
            color="#D2FFE6C9",
        ),
        _background(photo, overlay_color="#0B1733", overlay_opacity=0.54),
    )

    return (
        Preset(
            botanical,
            QCoreApplication.translate("Compositions", "Botanical"),
            Document(botanical_layers, "#11182A"),
        ),
        Preset(blue, QCoreApplication.translate("Compositions", "Classic blue"), Document(blue_layers)),
        Preset(
            photo,
            QCoreApplication.translate("Compositions", "Soft photographic"),
            Document(photo_layers, "#0B1733"),
        ),
    )
