"""Composition storage and migration use disposable profile databases and image files."""

import json
import sqlite3
import struct
import zlib
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from threading import Event

import pytest
from PySide6.QtGui import QColor, QImage

from solin.core.media import managed_images
from solin.core.media.managed_images import store_image
from solin.features.compositions.model import Document, Layer, Preset
from solin.features.compositions.repository import Library, Repository
from solin.features.profiles.legacy import LegacySource
from solin.features.profiles.repository import ProfileRepository


@pytest.fixture
def database(tmp_path: Path):
    return tmp_path / "solin.sqlite3"


@pytest.fixture
def profiles(database: Path):
    with closing(ProfileRepository(database)) as store:
        yield store


def picture(path: Path, width: int = 24) -> None:
    image = QImage(width, 12, QImage.Format.Format_ARGB32)
    image.fill(QColor(10, 20, 30, 80))
    assert image.save(str(path))


def test_normalization_deduplicates_preserves_alpha_and_limits_resolution(tmp_path: Path):
    path = tmp_path / "source.png"
    assets = tmp_path / "assets"
    picture(path, 8192)
    name = store_image(path, assets, Event())
    target = assets / name
    assert name == sha256(target.read_bytes()).hexdigest() + ".png"
    image = QImage(str(target))
    assert (image.width(), image.height()) == (4096, 6)
    assert image.pixelColor(0, 0).alpha() == 80
    assert store_image(path, assets, Event()) == name
    assert list(assets.iterdir()) == [target]


def test_cancellation_and_invalid_images_publish_nothing(tmp_path: Path):
    path = tmp_path / "source.png"
    assets = tmp_path / "assets"
    picture(path)
    stop = Event()
    stop.set()
    with pytest.raises(InterruptedError):
        store_image(path, assets, stop)
    path.write_bytes(b"invalid")
    with pytest.raises(ValueError):
        store_image(path, assets, Event())
    assert not assets.exists()


def test_reject_animation_even_when_qt_decodes_the_default_frame(tmp_path):
    path = tmp_path / "source.png"
    picture(path)
    raw = path.read_bytes()
    # APNG animation control goes immediately after IHDR.
    control = b"acTL" + struct.pack(">II", 2, 0)
    chunk = struct.pack(">I", 8) + control + struct.pack(">I", zlib.crc32(control))
    path.write_bytes(raw[:33] + chunk + raw[33:])
    with pytest.raises(ValueError):
        store_image(path, tmp_path / "assets", Event())


def test_cancel_before_publish_and_reject_conflicting_contents(tmp_path, monkeypatch):
    path = tmp_path / "source.png"
    picture(path)
    assets = tmp_path / "assets"
    stop = Event()
    digest = managed_images.digest

    def cancel(path):
        result = digest(path)
        stop.set()
        return result

    with monkeypatch.context() as patch:
        patch.setattr(managed_images, "digest", cancel)
        with pytest.raises(InterruptedError):
            store_image(path, assets, stop)
    assert not list(assets.iterdir())
    target = assets / store_image(path, assets, Event())
    target.write_bytes(b"unrelated")
    with pytest.raises(ValueError):
        store_image(path, assets, Event())
    assert target.read_bytes() == b"unrelated"


def test_reopen_preserves_snapshot_and_collects_only_retired_images(database, profiles):
    first = profiles.create("A")
    other = profiles.create("B")
    store = Repository(database, first)
    assert store.load() == Library()
    path = database.parent / "picture.png"
    picture(path)
    name = store_image(path, store.assets, Event())
    (store.assets / "notes.txt").write_text("unmanaged")
    layer = Layer("photo", "image", "Photo", source=name)
    preset = Preset("id", "One", Document((layer,)))
    saved = Library((preset,), preset.id, True, False, ("#ABCDEF",))
    store.save(saved)
    assert Repository(database, other).load() == Library()
    assert Repository(database, first).load() == saved
    store.save(Library())
    assert store.load() == Library()
    assert (store.assets / name).exists()
    assert Repository(database, first).load() == Library()
    assert not (store.assets / name).exists()
    assert (store.assets / "notes.txt").exists()


def test_invalid_snapshot_does_not_trigger_cleanup(database, profiles):
    key = profiles.create("A")
    store = Repository(database, key)
    picture(database.parent / "picture.png")
    image = store.assets / store_image(database.parent / "picture.png", store.assets, Event())
    store.save(Library())
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("UPDATE composition_libraries SET library='{}'")
    with pytest.raises(ValueError):
        Repository(database, key).load()
    assert image.exists()


def test_schema_upgrade_and_stale_writes(database, profiles):
    key = profiles.create("A")
    profiles.close()
    with closing(sqlite3.connect(database)) as db:
        db.execute("DROP TABLE composition_libraries")
        db.execute("PRAGMA user_version=28")
    assert profiles.load_catalog() == {key: "A"}
    first = Repository(database, key)
    other = Repository(database, key)
    assert first.load() == other.load() == Library()
    first.save(Library(confirm=True))
    with pytest.raises(ValueError):
        other.save(Library(automatic=False))
    assert other.load() == Library(confirm=True)
    profiles.remove(key)
    with pytest.raises(KeyError):
        other.load()
    with closing(sqlite3.connect(database)) as db:
        assert not db.execute("SELECT 1 FROM composition_libraries").fetchall()


@pytest.fixture
def source(database: Path):
    registry = database.with_name("profiles.json")
    registry.write_text('{"profiles":[{"id":"east","name":"East"}]}', encoding="utf-8")
    root = database.parent / "profiles" / "east"
    root.mkdir(parents=True)
    settings = {
        "talk_theme/custom_colors": ["#ffffff", "#88aa1122", "#aa1122", "#334455"],
        "talk_theme/follow_output_aspect": False,
    }
    return LegacySource(lambda: registry, lambda *_: settings).read(), root


def test_revision_16_import_is_atomic_and_retryable(database, profiles, source):
    registry, root = source
    key = profiles.create("Local")
    store = Repository(database, key)
    folder = root / "talk_theme_assets"
    folder.mkdir()
    path = folder / "old.jpg"
    picture(path)
    data = path.read_bytes()
    image = path.rename(folder / (sha256(data).hexdigest() + ".jpg"))
    document = {
        "layers": [
            {"id": "title", "name": "Title", "text": "Saved", "visible": False, "font_size": 0.123},
            {"id": "speaker", "text": "Name", "alignment": "right"},
        ],
        "background": {
            "kind": "asset",
            "source": image.name,
            "fill_mode": "contain",
            "zoom": 2,
            "norm_x": -0.2,
            "norm_y": 0.5,
            "overlay_opacity": 0.35,
            "blur": 0.4,
            "base_color": "#AB123456",
        },
    }
    raw = {
        "version": 2,
        "last_saved_preset_id": "mine",
        "user_presets": [{"id": "mine", "name": "Custom", "document": document}],
    }
    library = root / "talk_theme.json"
    library.write_text(json.dumps(raw), encoding="utf-8")
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("INSERT INTO legacy_profiles VALUES (?,?,15)", (registry[0].source_id, key))
        db.execute("""CREATE TRIGGER reject BEFORE UPDATE ON legacy_profiles
                      BEGIN SELECT RAISE(ABORT,'failed'); END""")
    assert store.load() == Library()
    with pytest.raises(sqlite3.IntegrityError):
        profiles.import_profiles(registry)
    assert not list(store.assets.glob("*.png"))
    assert store.load() == Library()
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT revision FROM legacy_profiles").fetchone() == (15,)
        db.execute("DROP TRIGGER reject")
    profiles.import_profiles(registry)
    saved = store.load()
    assert saved.palette == ("#AA1122", "#334455")
    assert not saved.automatic and not saved.confirm
    (preset,) = saved.presets
    assert preset.id == saved.last == "mine"
    title, speaker, photo = preset.document.layers
    assert title.text == "Saved" and title.font_size == 0.123 and not title.visible
    assert speaker.alignment == "right"
    assert preset.document.color == "#123456"
    assert (photo.fit, photo.offset_x, photo.offset_y, photo.zoom) == ("contain", -0.2, 0.5, 2)
    assert (photo.blur, photo.overlay_opacity) == (0.4, 0.35)
    target = store.assets / photo.source
    assert target.suffix == ".png" and target.read_bytes().startswith(b"\x89PNG")
    assert image.read_bytes() == data
    assert json.loads(library.read_text(encoding="utf-8")) == raw
    library.write_text("broken")
    profiles.import_profiles(registry)
    assert store.load() == saved
    profiles.remove(key)
    assert not target.exists()
    profiles.import_profiles(registry)
    assert not profiles.load_catalog()


def test_preferences_import_without_a_preset_file(database, profiles, source):
    registry, _ = source
    profiles.import_profiles(registry)
    (key,) = profiles.load_catalog()
    store = Repository(database, key)
    assert store.load() == Library(automatic=False, palette=("#AA1122", "#334455"))
    assert not store.assets.exists()


def test_local_library_wins_even_if_empty(database, profiles, source):
    registry, root = source
    key = profiles.create("Local")
    store = Repository(database, key)
    store.save(Library())
    (root / "talk_theme.json").write_text("broken")
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("INSERT INTO legacy_profiles VALUES (?,?,15)", (registry[0].source_id, key))
    profiles.import_profiles(registry)
    assert store.load() == Library()


def test_legacy_appearance_import_excludes_drafts(database, profiles, source):
    registry, root = source
    appearance = {
        "layers": [{"content_key": "title"}],
        "background": {"kind": "builtin", "source": "talk_theme_botanical.svg"},
    }
    record = {
        "version": 1,
        "draft": {"content": {"title": "Unsaved"}},
        "presets": [{"name": "Custom", "appearance": appearance}],
    }
    (root / "talk_theme.json").write_text(json.dumps(record), encoding="utf-8")
    profiles.import_profiles(registry)
    (key,) = profiles.load_catalog()
    saved = Repository(database, key).load()
    (preset,) = saved.presets
    title, image = preset.document.layers
    assert not title.text and not saved.last
    assert image.source == "talk_theme_botanical.svg"


@pytest.mark.parametrize(
    "background",
    [
        {"kind": "asset", "source": "../escape.jpg"},
        {"kind": "asset", "source": "b" * 64 + ".png"},
        {"kind": "builtin", "source": "missing.svg"},
    ],
)
def test_unavailable_legacy_asset_does_not_consume_revision(profiles, source, background):
    registry, root = source
    record = {"version": 2, "user_presets": [{"document": {"layers": [], "background": background}}]}
    (root / "talk_theme.json").write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(ValueError):
        profiles.import_profiles(registry)
    assert profiles.load_catalog() == {}
