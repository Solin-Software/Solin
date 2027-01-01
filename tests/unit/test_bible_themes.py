"""Theme records and worker-side artwork, independent of platform fonts."""

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from pathlib import Path
from threading import Event

import pytest
from PySide6.QtCore import QRectF, QSize
from PySide6.QtGui import QColor, QImage, QPainter

from solin.core.media.managed_images import collect, digest, store_image
from solin.features.bible.projection.themes import THEMES, Theme, background, prepare_background

_SIZE = QSize(200, 200)


def test_builtin_defaults_and_personal_design_round_trip() -> None:
    night = THEMES["night"]
    assert night.vertical == "fixed" and night.divider == 3
    assert all(t.alignment == "center" for t in THEMES.values() if t.placement in ("center", "footer"))
    personal = replace(
        night,
        placement="end",
        vertical="body",
        alignment="end",
        family="游明朝",
        number="",
        margin_x=0.02,
        margin_y=0.18,
        split=0.45,
        gap=120,
        divider=12,
        size=160,
        title_size=40,
        image="f" * 64 + ".png",
        zoom=10,
        offset_x=-1,
        offset_y=1,
        blur=1,
        overlay_opacity=0,
    )
    for design in (*THEMES.values(), personal):
        assert Theme(**json.loads(json.dumps(asdict(design), allow_nan=False))) == design


def test_integral_slider_values_retain_fractional_precision_on_the_next_edit() -> None:
    theme = replace(THEMES["reading"], zoom=1, offset_y=-1, blur=0, overlay_opacity=1)
    record = asdict(theme)
    assert all(type(record[field]) is float for field in ("zoom", "offset_y", "blur", "overlay_opacity"))


@pytest.mark.parametrize(
    "patch",
    [
        {"placement": "left"},
        {"vertical": []},
        {"alignment": "right"},
        {"texture": ""},
        {"fit": "fill"},
        {"image": "../" + "a" * 64 + ".png"},
        {"image": None},
        {"text": None},
        {"number": False},
        {"background": "#abc"},
        {"overlay_color": "red"},
        {"band_color": "#GG0000"},
        {"divider_color": "#FFFFFF\n"},
        {"title": ""},
        {"family": "A\0B"},
        {"title_family": " "},
        {"family": "A" * 101},
        {"bold": 1},
        {"title_bold": None},
        {"serif": "false"},
        {"margin_x": 0.01},
        {"margin_y": 0.19},
        {"split": float("nan")},
        {"gap": 1.5},
        {"divider": True},
        {"size": 59},
        {"title_size": 121},
        {"zoom": float("inf")},
        {"offset_x": -1.01},
        {"offset_y": "0"},
        {"blur": False},
        {"overlay_opacity": 1.01},
    ],
)
def test_untrusted_design_is_rejected_before_painting(patch) -> None:
    with pytest.raises(ValueError):
        Theme(**(asdict(THEMES["night"]) | patch))


@pytest.fixture
def photo(tmp_path: Path) -> Theme:
    original = tmp_path / "panorama.png"
    image = QImage(400, 200, QImage.Format.Format_RGB32)
    with QPainter(image) as painter:
        for index, color in enumerate(("red", "white", "black", "blue")):
            painter.fillRect(100 * index, 0, 100, 200, QColor(color))
    assert image.save(str(original))
    name = store_image(original, tmp_path / "assets", Event())
    original.unlink()
    return replace(THEMES["reading"], image=name, background="#00FF00")


def _paint(theme: Theme, picture: QImage | None = None, rtl: bool = False) -> QImage:
    image = QImage(_SIZE, QImage.Format.Format_RGB32)
    with QPainter(image) as painter:
        background(painter, QRectF(image.rect()), theme, rtl, picture)
    return image


def test_framing_uses_frame_relative_offsets_after_fit_and_zoom(tmp_path: Path, photo: Theme) -> None:
    assets = tmp_path / "assets"
    cover = prepare_background(photo, assets, _SIZE)
    assert cover and cover.pixelColor(20, 100) == QColor("white")
    assert cover.pixelColor(180, 100) == QColor("black")
    fit = replace(photo, fit="contain")
    contained = prepare_background(fit, assets, _SIZE)
    assert contained and contained.pixelColor(20, 10) == QColor(photo.background)
    assert contained.pixelColor(20, 100) == QColor("red")
    assert contained.pixelColor(180, 100) == QColor("blue")
    moved = prepare_background(replace(fit, zoom=2, offset_x=-0.5, offset_y=0.25), assets, _SIZE)
    assert moved and moved.pixelColor(180, 100) == QColor("blue")
    assert moved.pixelColor(20, 100) == QColor("black")
    assert moved.pixelColor(20, 25) == QColor(photo.background)


def test_prepared_picture_survives_cleanup_and_replays_with_tint(tmp_path: Path, photo: Theme) -> None:
    assets = tmp_path / "assets"
    design = replace(photo, overlay_color="#FF0000", overlay_opacity=0.5)
    with ThreadPoolExecutor(max_workers=1) as worker:
        picture = worker.submit(prepare_background, design, assets, _SIZE).result()
    collect(assets, set())
    assert picture and not (assets / photo.image).exists()
    first = _paint(design, picture)
    tint = first.pixelColor(150, 100)
    assert 126 <= tint.red() <= 129 and tint.green() == tint.blue() == 0
    assert first == _paint(design, picture)
    with pytest.raises(ValueError):
        prepare_background(design, assets, _SIZE)


def test_blur_softens_contrast_without_shifting_the_crop(tmp_path: Path, photo: Theme) -> None:
    picture = prepare_background(replace(photo, blur=1), tmp_path / "assets", _SIZE)
    assert picture and picture.size() == _SIZE
    assert picture.pixelColor(20, 100).lightness() > 245
    assert 0 < picture.pixelColor(100, 100).lightness() < 255
    assert picture.pixelColor(180, 100).lightness() < 10


def test_reducing_a_fine_pattern_averages_neighboring_pixels(tmp_path: Path) -> None:
    path = tmp_path / "stripes.png"
    stripes = QImage(320, 160, QImage.Format.Format_RGB32)
    stripes.fill(QColor("black"))
    with QPainter(stripes) as painter:
        for x in range(0, stripes.width(), 8):
            painter.fillRect(x, 0, 4, stripes.height(), QColor("white"))
    assert stripes.save(str(path))
    theme = replace(THEMES["reading"], image=store_image(path, tmp_path, Event()))
    picture = prepare_background(theme, tmp_path, QSize(32, 16))
    assert picture
    assert all(95 < picture.pixelColor(x, 8).red() < 160 for x in range(32))


@pytest.mark.parametrize(
    ("placement", "rtl", "left"),
    [
        ("side", False, True),
        ("side", True, False),
        ("end", False, False),
        ("end", True, True),
    ],
)
@pytest.mark.parametrize("key", ["blue", "paper"])
def test_band_mirrors_over_textures(key, placement, rtl, left) -> None:
    theme = replace(THEMES[key], placement=placement, split=0.4, band_color="#FF00FF")
    assert prepare_background(theme, None, _SIZE) is None
    frame = _paint(theme, rtl=rtl)
    band = QColor(theme.band_color)
    assert frame.pixelColor(79 if left else 120, 100) == band
    assert frame.pixelColor(80 if left else 119, 100) != band
    assert frame.pixelColor(100, 0) != frame.pixelColor(100, 100)


def test_managed_photo_requires_matching_digest_and_valid_pixels(tmp_path: Path, photo: Theme) -> None:
    assets = tmp_path / "assets"
    with pytest.raises(ValueError):
        prepare_background(photo, None, _SIZE)
    path = assets / photo.image
    path.write_bytes(b"not PNG data")
    with pytest.raises(ValueError):
        prepare_background(photo, assets, _SIZE)
    damaged = replace(photo, image=digest(path) + ".png")
    path.rename(assets / damaged.image)
    with pytest.raises(ValueError):
        prepare_background(damaged, assets, _SIZE)
