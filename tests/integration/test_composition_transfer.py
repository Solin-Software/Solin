"""Composition interchange is independent of editor, session and profile lifetimes."""

import json
import stat
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from threading import Event
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo
from zlib import crc32

import pytest
from PySide6.QtGui import QColor, QImage

from solin.core.media import managed_images
from solin.features.compositions import transfer
from solin.features.compositions.model import Document, Layer, Preset
from solin.features.compositions.presets import builtins
from solin.features.compositions.transfer import export_preset, import_preset


def _picture(assets: Path, key: str, color: str) -> Layer:
    image = QImage(40, 24, QImage.Format.Format_ARGB32)
    image.fill(QColor(color))
    path = assets.parent / f"{key}.png"
    assert image.save(str(path))
    return Layer(key, "image", key, source=managed_images.store_image(path, assets, Event()))


def _preset(*layers: Layer) -> Preset:
    return Preset("original", "São Paulo", Document(layers, "#334455", 1080, 1920))


def test_v1_interchange_preserves_the_original_envelope_and_layer_defaults(tmp_path):
    path = tmp_path / "existing.solincomposition"
    assets = tmp_path / "unused"
    record = {
        "id": "previous",
        "name": "Welcome",
        "document": {"layers": [{"id": "intro", "kind": "text", "name": "Title", "text": "Hello"}]},
    }
    manifest = {"format": "com.solin.composition", "schema_version": 1, "preset": record}
    with ZipFile(path, "w") as archive:
        archive.writestr("mimetype", b"application/vnd.solin.composition+zip")
        archive.writestr("manifest.json", json.dumps(manifest))
    imported = import_preset(path, assets, Event())
    assert imported.id != record["id"]
    assert imported.document == Document((Layer("intro", "text", "Title", text="Hello"),))
    export_preset(imported, path, assets, Event())
    with ZipFile(path) as archive:
        assert json.loads(archive.read("manifest.json")) == {**manifest, "preset": imported.to_record()}


def test_front_first_round_trip_uses_only_visible_images_once(tmp_path):
    source = tmp_path / "original"
    visible = _picture(source, "sky", "blue")
    hidden = replace(_picture(source, "private", "red"), visible=False)
    text = Layer("title", "text", "Title", text="Hello\nWorld", locked=True)
    background = replace(visible, id="back", blur=0.5, zoom=1.25)
    preset = _preset(text, hidden, visible, Layer("secret", "text", "Private", visible=False), background)
    path = tmp_path / "file.solincomposition"
    export_preset(preset, path, source, Event())
    with ZipFile(path) as archive:
        assert set(archive.namelist()) == {"mimetype", "manifest.json", "assets/" + visible.source}
        assert hidden.source.encode() not in archive.read("manifest.json")
        assert b"secret" not in archive.read("manifest.json")
    target = tmp_path / "new"
    first = import_preset(path, target, Event())
    second = import_preset(path, target, Event())
    assert len({first.id, second.id, preset.id}) == 3
    assert first.name == preset.name
    assert first.document == second.document == _preset(text, visible, background).document
    assert list(target.iterdir()) == [target / visible.source]
    assert (target / visible.source).read_bytes() == (source / visible.source).read_bytes()
    assert len(preset.document.layers) == 5


def test_hidden_export_is_opt_in_and_does_not_require_invisible_files(tmp_path, monkeypatch):
    assets = tmp_path / "source"
    hidden = replace(_picture(assets, "private", "red"), visible=False)
    preset = _preset(hidden)
    path = tmp_path / "file.solincomposition"
    export_preset(preset, path, tmp_path / "missing", Event())
    assert import_preset(path, tmp_path / "new", Event()).document == _preset().document
    monkeypatch.setattr(transfer, "INCLUDE_HIDDEN_LAYERS", True)
    export_preset(preset, path, assets, Event())
    monkeypatch.setattr(transfer, "INCLUDE_HIDDEN_LAYERS", False)
    assert import_preset(path, tmp_path / "new", Event()).document == preset.document
    assert (tmp_path / "new" / hidden.source).is_file()


def test_builtins_travel_by_reference_without_profile_storage(tmp_path):
    assets = tmp_path / "absent"
    for preset in builtins():
        path = tmp_path / "file.solincomposition"
        export_preset(preset, path, assets, Event())
        with ZipFile(path) as archive:
            assert set(archive.namelist()) == {"mimetype", "manifest.json"}
        assert import_preset(path, assets, Event()).document == preset.document
    assert not assets.exists()


@pytest.mark.parametrize(
    "defect",
    [
        "version",
        "boolean",
        "format",
        "duplicate-key",
        "unsafe-path",
        "invalid-layer",
        "missing",
        "extra",
        "compressed",
        "marker",
        "checksum",
        "non-image",
        "symlink",
        "truncated",
        "corrupt-pixels",
        "animated",
    ],
)
def test_malformed_packages_publish_nothing(tmp_path, defect):
    assets = tmp_path / "source"
    first = _picture(assets, "first", "red")
    last = _picture(assets, "last", "blue")
    path = tmp_path / "bad.solincomposition"
    export_preset(_preset(first, last), path, assets, Event())
    with ZipFile(path) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    manifest = json.loads(entries["manifest.json"])
    layer = manifest["preset"]["document"]["layers"][1]
    key = "assets/" + last.source
    match defect:
        case "version":
            manifest["schema_version"] = 2
        case "boolean":
            manifest["schema_version"] = True
        case "format":
            manifest["format"] = "com.solin.playlist"
        case "unsafe-path":
            layer["source"] = "../escaped.png"
            entries["../escaped.png"] = entries.pop(key)
        case "invalid-layer":
            layer["width"] = -1
        case "missing":
            del entries[key]
        case "extra":
            entries["secret"] = b"data"
        case "marker":
            entries["mimetype"] = b"invalid"
        case "checksum":
            entries[key] = entries["assets/" + first.source]
        case "non-image" | "truncated" | "corrupt-pixels" | "animated":
            payload = entries.pop(key)
            if defect == "truncated":
                payload = payload[:-12]
            elif defect == "corrupt-pixels":
                start = payload.index(b"IDAT") + 4
                payload = payload[:start] + b"\0\0" + payload[start + 2 :]
            elif defect == "animated":
                control = b"acTL" + (2).to_bytes(4) + bytes(4)
                payload = payload[:33] + (8).to_bytes(4) + control + crc32(control).to_bytes(4) + payload[33:]
            else:
                payload = b"fake PNG"
            layer["source"] = sha256(payload).hexdigest() + ".png"
            entries["assets/" + layer["source"]] = payload
    entries["manifest.json"] = json.dumps(manifest).encode()
    if defect == "duplicate-key":
        entries["manifest.json"] = b'{"schema_version":1,' + entries["manifest.json"][1:]
    with ZipFile(path, "w") as archive:
        for name, data in entries.items():
            info = ZipInfo(name)
            if defect == "symlink" and name == key:
                info.external_attr = stat.S_IFLNK << 16
            info.compress_type = ZIP_DEFLATED if defect == "compressed" and name == key else ZIP_STORED
            archive.writestr(info, data)
    target = tmp_path / "new"
    with pytest.raises(ValueError):
        import_preset(path, target, Event())
    assert not list(target.glob("*"))
    assert not (tmp_path / "escaped.png").exists()


def test_existing_image_collision_preserves_storage(tmp_path):
    source = tmp_path / "assets"
    image = _picture(source, "one", "red")
    target = tmp_path / "target"
    target.mkdir()
    existing = target / image.source
    existing.write_bytes(b"keep")
    path = tmp_path / "file.solincomposition"
    export_preset(_preset(image), path, source, Event())
    with pytest.raises(ValueError):
        import_preset(path, target, Event())
    assert list(target.iterdir()) == [existing]
    assert existing.read_bytes() == b"keep"


def test_cancellation_after_decoding_never_publishes(tmp_path, monkeypatch):
    assets = tmp_path / "assets"
    preset = _preset(_picture(assets, "one", "blue"))
    path = tmp_path / "file.solincomposition"
    export_preset(preset, path, assets, Event())
    previous = path.read_bytes()
    stop = Event()
    validate = managed_images.read_png

    def cancel_after_decode(path):
        validate(path)
        stop.set()

    monkeypatch.setattr(managed_images, "read_png", cancel_after_decode)
    with pytest.raises(InterruptedError):
        export_preset(replace(preset, name="Changed"), path, assets, stop)
    assert path.read_bytes() == previous and not list(tmp_path.glob("*.part"))
    stop.clear()
    target = tmp_path / "target"
    with pytest.raises(InterruptedError):
        import_preset(path, target, stop)
    assert not list(target.glob("*"))
    with pytest.raises(InterruptedError):
        import_preset(tmp_path / "absent", target, stop)


@pytest.mark.parametrize("limit", ["max_manifest", "MAX_IMAGE_BYTES", "max_package"])
def test_bounds_apply_both_ways(tmp_path, monkeypatch, limit):
    assets = tmp_path / "assets"
    preset = _preset(_picture(assets, "one", "red"))
    path = tmp_path / "file.solincomposition"
    export_preset(preset, path, assets, Event())
    previous = path.read_bytes()
    if limit == "MAX_IMAGE_BYTES":
        monkeypatch.setattr(managed_images, limit, 32)
    else:
        monkeypatch.setattr(transfer, "_PACKAGE", replace(transfer._PACKAGE, **{limit: 32}))
    with pytest.raises(ValueError):
        export_preset(preset, path, assets, Event())
    assert path.read_bytes() == previous
    target = tmp_path / "new"
    with pytest.raises(ValueError):
        import_preset(path, target, Event())
    assert not list(target.glob("*"))


@pytest.mark.parametrize("visible", [True, False])
def test_export_cannot_replace_a_managed_source(tmp_path, visible):
    assets = tmp_path / "assets"
    image = replace(_picture(assets, "one", "red"), visible=visible)
    path = assets / image.source
    previous = path.read_bytes()
    with pytest.raises(ValueError):
        export_preset(_preset(image), path, assets, Event())
    assert path.read_bytes() == previous


@pytest.mark.parametrize("cancel", [True, False])
def test_failure_publishing_last_asset_rolls_back_new_files_only(tmp_path, monkeypatch, cancel):
    source = tmp_path / "assets"
    images = [_picture(source, color, color) for color in ("red", "green", "blue")]
    path = tmp_path / "file.solincomposition"
    export_preset(_preset(*images), path, source, Event())
    target = tmp_path / "target"
    target.mkdir()
    existing = target / images[0].source
    existing.write_bytes((source / existing.name).read_bytes())
    publish = managed_images.publish_image

    stop = Event()

    def fail_last(local, destination):
        if destination == target / images[-1].source:
            if not cancel:
                raise PermissionError("Read-only target")
            stop.set()
        return publish(local, destination)

    monkeypatch.setattr(managed_images, "publish_image", fail_last)
    with pytest.raises(InterruptedError if cancel else PermissionError):
        import_preset(path, target, stop)
    assert list(target.iterdir()) == [existing]
    assert existing.read_bytes() == (source / existing.name).read_bytes()
