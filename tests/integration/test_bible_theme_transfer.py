"""Portable themes carry one design and only its referenced background."""

import json
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from threading import Event
from uuid import uuid4
from zipfile import ZIP_STORED, ZipFile

import pytest
from PySide6.QtGui import QColor, QImage

from solin.core.media import managed_images
from solin.features.bible.projection.storage import PersonalTheme
from solin.features.bible.projection.themes import THEMES
from solin.features.bible.projection.transfer import export_theme, import_theme
from solin.features.compositions.model import Document, Preset
from solin.features.compositions.transfer import export_preset, import_preset


@pytest.fixture
def theme(tmp_path: Path) -> PersonalTheme:
    source = tmp_path / "sky.png"
    image = QImage(32, 24, QImage.Format.Format_RGB32)
    image.fill(QColor("#315070"))
    assert image.save(str(source))
    name = managed_images.store_image(source, tmp_path / "source", Event())
    design = replace(THEMES["night"], image=name, family="游明朝", zoom=1.5, overlay_opacity=0.25)
    return PersonalTheme(uuid4().hex, "Céu", design)


@pytest.fixture
def package(tmp_path: Path, theme: PersonalTheme) -> Path:
    path = tmp_path / "sky.solinbibletheme"
    export_theme(theme, path, tmp_path / "source", Event())
    return path


def test_portable_background_and_fresh_identity(tmp_path, theme, package):
    image = theme.design.image
    original = (tmp_path / "source" / image).read_bytes()
    with ZipFile(package) as archive:
        marker = archive.infolist()[0]
        assert marker.filename == "mimetype" and marker.header_offset == 0
        assert marker.compress_type == ZIP_STORED
        assert archive.read(marker) == b"application/vnd.solin.bible-theme+zip"
        assert set(archive.namelist()) == {"mimetype", "manifest.json", "assets/" + image}
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["format"] == "com.solin.bible-theme"
        assert manifest["schema_version"] == 1
        assert manifest["theme"].keys() == {"name", "design"}
        assert archive.read("assets/" + image) == original
    target = tmp_path / "target"
    first = import_theme(package, target, Event())
    second = import_theme(package, target, Event())
    assert len({first.key, second.key, theme.key}) == 3
    assert replace(first, key=theme.key) == replace(second, key=theme.key) == theme
    assert list(target.iterdir()) == [target / image]
    assert (target / image).read_bytes() == original


def test_texture_only_needs_no_storage_and_formats_are_distinct(tmp_path):
    assets = tmp_path / "absent"
    path = tmp_path / "model.solinbibletheme"
    theme = PersonalTheme(uuid4().hex, "Paper", THEMES["paper"])
    export_theme(theme, path, assets, Event())
    assert replace(import_theme(path, assets, Event()), key=theme.key) == theme
    with pytest.raises(ValueError):
        import_preset(path, assets, Event())
    export_preset(Preset("test", "Sample", Document(())), path, assets, Event())
    with pytest.raises(ValueError):
        import_theme(path, assets, Event())
    assert not assets.exists()


@pytest.mark.parametrize("defect", ["duplicate", "truncated", "prefixed"])
def test_ambiguous_or_incomplete_archive_is_rejected(tmp_path, package, defect):
    if defect == "duplicate":
        with ZipFile(package, "a") as archive, pytest.warns(UserWarning):
            archive.writestr("manifest.json", archive.read("manifest.json"))
    elif defect == "truncated":
        package.write_bytes(package.read_bytes()[:-1])
    else:
        package.write_bytes(b"prefix" + package.read_bytes())
    target = tmp_path / "target"
    with pytest.raises(ValueError):
        import_theme(package, target, Event())
    assert not target.exists()


@pytest.mark.parametrize(
    "defect",
    [
        "format",
        "version",
        "boolean",
        "duplicate-key",
        "key",
        "name",
        "blank",
        "collection",
        "unknown",
        "incomplete",
        "option",
        "nonfinite",
        "path",
        "missing",
        "unreferenced",
        "checksum",
        "not-png",
        "oversized-manifest",
    ],
)
def test_invalid_theme_never_installs_artwork(tmp_path, package, theme, defect):
    with ZipFile(package) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    manifest = json.loads(entries["manifest.json"])
    item = manifest["theme"]
    design = item["design"]
    key = "assets/" + theme.design.image
    match defect:
        case "format":
            manifest["format"] = "com.solin.composition"
        case "version":
            manifest["schema_version"] = 2
        case "boolean":
            manifest["schema_version"] = True
        case "key":
            item["key"] = uuid4().hex
        case "name":
            item["name"] = 42
        case "blank":
            item["name"] = " "
        case "collection":
            manifest["theme"] = [item]
        case "unknown":
            design["extra"] = True
        case "incomplete":
            del design["zoom"]
        case "option":
            design["alignment"] = "invalid"
        case "nonfinite":
            design["blur"] = float("nan")
        case "path":
            design["image"] = "../unsafe.png"
            entries["assets/../unsafe.png"] = entries.pop(key)
        case "missing":
            del entries[key]
        case "unreferenced":
            design["image"] = ""
        case "checksum":
            entries[key] += b"changed"
        case "not-png":
            del entries[key]
            design["image"] = sha256(b"invalid").hexdigest() + ".png"
            entries["assets/" + design["image"]] = b"invalid"
    data = json.dumps(manifest).encode()
    if defect == "duplicate-key":
        data = data.replace(b'"design":', b'"design": {}, "design":')
    if defect == "oversized-manifest":
        data += b" " * 65536
    entries["manifest.json"] = data
    with ZipFile(package, "w") as archive:
        for name, payload in entries.items():
            archive.writestr(name, payload)
    target = tmp_path / "target"
    with pytest.raises(ValueError):
        import_theme(package, target, Event())
    assert not list(target.glob("*"))
    assert not (tmp_path / "unsafe.png").exists()


def test_collision_and_failed_export_preserve_files(tmp_path, theme, package):
    assets = tmp_path / "source"
    artwork = assets / theme.design.image
    original = artwork.read_bytes()
    with pytest.raises(ValueError):
        export_theme(theme, artwork, assets, Event())
    assert artwork.read_bytes() == original
    previous = package.read_bytes()
    artwork.write_bytes(b"keep")
    with pytest.raises(ValueError):
        import_theme(package, assets, Event())
    with pytest.raises(ValueError):
        export_theme(theme, package, assets, Event())
    assert artwork.read_bytes() == b"keep"
    assert list(assets.iterdir()) == [artwork]
    assert package.read_bytes() == previous and not list(tmp_path.glob("*.part"))


@pytest.mark.parametrize("existing", [False, True])
def test_late_cancellation_only_rolls_back_new_artwork(tmp_path, package, theme, monkeypatch, existing):
    target = tmp_path / "source" if existing else tmp_path / "target"
    artwork = target / theme.design.image
    stop = Event()
    publish = managed_images.publish_image

    def cancel(staged, destination):
        created = publish(staged, destination)
        stop.set()
        return created

    monkeypatch.setattr(managed_images, "publish_image", cancel)
    with pytest.raises(InterruptedError):
        import_theme(package, target, stop)
    assert list(target.iterdir()) == ([artwork] if existing else [])
    with pytest.raises(InterruptedError):
        import_theme(tmp_path / "missing", target, stop)
    with pytest.raises(InterruptedError):
        export_theme(theme, tmp_path / "cancelled", tmp_path / "missing", stop)
    assert not (tmp_path / "cancelled").exists()
