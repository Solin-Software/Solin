"""Opt-in conversion of saved talk themes. Drafts and editor selection are transient."""

import json
import re
import sqlite3
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from uuid import uuid4

from solin.core.media.managed_images import check_directory, publish_image, store_image

from .model import BUILTIN_IMAGES, MAX_PRESETS, Document, Layer, Preset
from .repository import PALETTE_SIZE, SWATCH, Library, asset_directory, encode

_NAMES = {"label": "Public talk", "title": "Title", "speaker": "Speaker", "congregation": "Congregation"}
_TEXT_FIELDS = ("font_family", "font_weight", "color", "alignment", "visible", "letter_spacing")
_EFFECTS = ("overlay_color", "overlay_opacity", "zoom", "blur")


def palette(values: dict[str, object]) -> tuple[str, ...]:
    raw = values.get("talk_theme/custom_colors")
    if raw is None:
        raw = values.get("talk_theme/custom_text_colors")
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (tuple, list)):
        return ()
    colors: list[str] = []
    for value in raw:
        if not isinstance(value, str) or not SWATCH.fullmatch(value.strip()):
            continue
        color = "#" + value.strip()[-6:].upper()
        if color != "#FFFFFF" and color not in colors:
            colors.append(color)
            if len(colors) == PALETTE_SIZE:
                break
    return tuple(colors)


def _text(raw: dict) -> Layer:
    key = raw.get("template_key", raw.get("content_key", ""))
    return Layer(
        raw.get("id") or str(uuid4()),
        "text",
        raw.get("name") or _NAMES.get(key, "Text"),
        text=raw.get("text", "PUBLIC TALK" if key == "label" else ""),
        x=raw.get("x", 0.1),
        y=raw.get("y", 0.1),
        width=raw.get("width", 0.8),
        font_size=raw.get("font_size", 0.08),
        line_height=raw.get("line_height", 1.05),
        **{field: raw[field] for field in _TEXT_FIELDS if field in raw},
    )


def _document(raw: dict, folder: Path, stage: Path, imported: dict[str, str]) -> Document:
    records = raw.get("layers")
    background = raw.get("background", {})
    if (
        not isinstance(background, dict)
        or not isinstance(records, list)
        or not all(isinstance(r, dict) for r in records)
    ):
        raise ValueError("Invalid legacy composition")
    if len(records) > 32:
        raise ValueError("Too many legacy composition text layers")
    layers = [_text(record) for record in records]
    color = background.get("base_color", "#11182A")
    if isinstance(color, str) and re.fullmatch(r"#[0-9a-fA-F]{8}", color):
        color = "#" + color[-6:]
    kind = background.get("kind", "builtin")
    source = background.get("source", BUILTIN_IMAGES["botanical"])
    if kind == "none" or source == "":
        return Document(tuple(layers), color)
    if kind == "asset":
        if not isinstance(source, str) or not re.fullmatch(r"[a-f0-9]{64}\.(?:png|jpg)", source):
            raise ValueError("Invalid legacy composition asset")
        if source not in imported:
            check_directory(folder)
            path = folder / source
            if not path.is_file(follow_symlinks=False):
                raise ValueError("Missing legacy composition asset")
            imported[source] = store_image(path, stage, Event())
        source = imported[source]
    elif kind != "builtin" or source not in BUILTIN_IMAGES.values():
        raise ValueError("Unsupported legacy composition background")
    layers.append(
        Layer(
            str(uuid4()),
            "image",
            "Background",
            source=source,
            locked=True,
            fit=background.get("fill_mode", "cover"),
            offset_x=background.get("norm_x", 0.0),
            offset_y=background.get("norm_y", 0.0),
            **{field: background[field] for field in _EFFECTS if field in background},
        )
    )
    return Document(tuple(layers), color)


@dataclass(frozen=True, slots=True)
class StagedLibrary:
    payload: str
    stage: Path | None
    assets: Path

    def apply(self, db: sqlite3.Connection, profile_id: str, rollback: ExitStack) -> None:
        result = db.execute(
            "INSERT INTO composition_libraries(profile_id,revision,library) VALUES (?,1,?) "
            "ON CONFLICT(profile_id) DO NOTHING",
            (profile_id, self.payload),
        )
        if not result.rowcount or self.stage is None:
            return
        check_directory(self.assets)
        self.assets.mkdir(parents=True, exist_ok=True)
        for image in self.stage.iterdir():
            target = self.assets / image.name
            if publish_image(image, target):
                rollback.callback(target.unlink, missing_ok=True)


def stage_library(
    db: sqlite3.Connection,
    database: Path,
    destination: str,
    root: Path,
    colors: tuple[str, ...],
    automatic: bool,
    staging: ExitStack,
) -> StagedLibrary | None:
    if db.execute("SELECT 1 FROM composition_libraries WHERE profile_id=?", (destination,)).fetchone():
        return None
    check_directory(root)
    path = root / "talk_theme.json"
    if path.is_symlink() or path.is_junction():
        raise ValueError("Unsafe legacy composition library")
    try:
        with path.open("rb") as stream:
            limit = 128 * 1024 * 1024
            payload = stream.read(limit + 1)
        if len(payload) > limit:
            raise ValueError("Oversized legacy composition library")
        data = json.loads(payload)
    except FileNotFoundError:
        if not colors and automatic:
            return None
        data = {}
    if (
        not isinstance(data, dict)
        or type(version := data.get("version", 1)) is not int
        or version not in (1, 2)
    ):
        raise ValueError("Unsupported legacy composition library")
    records = data.get("user_presets" if version == 2 else "presets", [])
    if not isinstance(records, list) or len(records) > MAX_PRESETS:
        raise ValueError("Invalid legacy composition presets")
    stage = None
    presets: list[Preset] = []
    imported: dict[str, str] = {}
    if records:
        stage = Path(staging.enter_context(TemporaryDirectory(dir=database.parent)))
        for record in records:
            if not isinstance(record, dict) or not isinstance(
                raw := record.get("document" if version == 2 else "appearance"), dict
            ):
                raise ValueError("Invalid legacy composition preset")
            document = _document(raw, root / "talk_theme_assets", stage, imported)
            presets.append(
                Preset(
                    record.get("id") or str(uuid4()),
                    record.get("name") or f"Preset {len(presets) + 1}",
                    document,
                )
            )
    last = data.get("last_saved_preset_id") if version == 2 else None
    library = Library(
        tuple(presets),
        last if isinstance(last, str) and any(p.id == last for p in presets) else "",
        automatic=automatic,
        palette=colors,
    )
    return StagedLibrary(encode(library), stage if imported else None, asset_directory(database, destination))
