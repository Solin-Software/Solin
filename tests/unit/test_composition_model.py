"""Composition snapshots, packaged templates and the storage boundary."""

import json
from dataclasses import replace

import pytest

from solin.core.media.managed_images import is_asset
from solin.features.compositions import presets
from solin.features.compositions.model import MAX_LAYERS, Document, Layer, Preset

_MANAGED = "0123456789abcdef" * 4 + ".png"


def test_preset_round_trip_keeps_front_to_back_order_and_detaches_records() -> None:
    caption = Layer(
        "title",
        "text",
        "Title",
        text="First line\nSecond line",
        font_family="Lato",
        font_weight="medium",
        alignment="right",
        color="#70c0ffee",
        font_size=0.08,
        x=0.25,
        y=0.1,
        width=0.5,
        letter_spacing=-1,
        line_height=1.25,
    )
    photo = Layer(
        "photo",
        "image",
        "Photo",
        source=_MANAGED,
        locked=True,
        visible=False,
        opacity=0.5,
        fit="contain",
        zoom=1.5,
        offset_x=-0.2,
        offset_y=0.1,
        height=0.8,
        blur=0.6,
        overlay_color="#abcdEf",
        overlay_opacity=0.3,
    )
    preset = Preset("mine", "Example", Document((caption, photo), "#010203", 720, 1280))
    raw = json.loads(json.dumps(preset.to_record(), allow_nan=False))
    assert [entry["id"] for entry in raw["document"]["layers"]] == [caption.id, photo.id]
    restored = Preset.from_record(raw)
    raw["document"]["layers"][0]["text"] = "Edited"
    assert restored == preset
    assert is_asset(photo.source)
    assert presets.asset_path(photo.source) is None


def test_builtins_have_stable_ids_and_locked_full_canvas_artwork() -> None:
    templates = presets.builtins()
    assert [item.id for item in templates] == ["botanical", "classic-blue", "soft-photo"]
    assert templates == presets.builtins()
    for item in templates:
        assert Preset.from_record(item.to_record()) == item
        *labels, background = item.document.layers
        assert labels and all(layer.kind == "text" and layer.text for layer in labels)
        assert background.kind == "image" and background.locked and background.visible
        assert (background.x, background.y, background.width, background.height) == (0, 0, 1, 1)
        assert not is_asset(background.source)
        path = presets.asset_path(background.source)
        assert path and path.is_file() and path.name == background.source
    photo = templates[-1].document
    assert photo.layers[-1].overlay_color == photo.color == "#0B1733"
    assert photo.layers[-1].overlay_opacity == 0.54


def test_language_changes_only_affect_template_labels_and_example_content(monkeypatch) -> None:
    original = presets.builtins()
    saved = original[0].to_record()

    class Translator:
        @staticmethod
        def translate(context: str, source: str) -> str:
            return f"{context}: {source}"

    monkeypatch.setattr(presets, "QCoreApplication", Translator)
    for before, after in zip(original, presets.builtins(), strict=True):
        assert before.id == after.id and before.name != after.name
        for old, new in zip(before.document.layers, after.document.layers, strict=True):
            assert old.name != new.name
            if old.kind == "text":
                assert old.text != new.text
            assert replace(new, name=old.name, text=old.text) == old
    assert Preset.from_record(saved) == original[0]


@pytest.mark.parametrize(
    "source",
    [
        "",
        "../talk_theme_botanical.svg",
        r"..\talk_theme_classic_blue.png",
        "other.png",
        "file:///image.png",
        "https://example.org/" + _MANAGED,
        "/" + _MANAGED,
        _MANAGED.upper(),
        _MANAGED[1:],
        "0" + _MANAGED,
        "g" + _MANAGED[1:],
        _MANAGED + "\n",
        _MANAGED[:-4] + ".jpg",
    ],
)
def test_images_accept_only_exact_managed_or_packaged_basenames(source: str) -> None:
    assert not is_asset(source)
    assert presets.asset_path(source) is None
    with pytest.raises(ValueError):
        Layer.from_record({"id": "photo", "kind": "image", "name": "Photo", "source": source})


@pytest.mark.parametrize(
    "patch",
    [
        {"id": ""},
        {"kind": "video"},
        {"name": " "},
        {"visible": "false"},
        {"locked": 1},
        {"x": True},
        {"y": float("nan")},
        {"width": 0},
        {"height": 1.2},
        {"font_size": 0},
        {"opacity": -0.01},
        {"overlay_opacity": float("inf")},
        {"blur": 2},
        {"offset_y": -2},
        {"zoom": 0},
        {"fit": "tile"},
        {"color": "#123456789"},
        {"overlay_color": "red"},
        {"font_weight": 700},
        {"alignment": []},
        {"letter_spacing": "1"},
        {"line_height": None},
        {"source": _MANAGED},
        {"text": "\udfff"},
        {"text": "x" * 4001},
        {"unknown": 1},
    ],
)
def test_invalid_layer_edits_are_rejected(patch) -> None:
    layer = Layer("label", "text", "Label")
    with pytest.raises(ValueError):
        Layer.from_record(layer.to_record() | patch)


def test_image_draft_needs_a_source_before_joining_a_document() -> None:
    draft = Layer("image", "image", "Photo")
    with pytest.raises(ValueError):
        Document((draft,))
    assert Document((replace(draft, source=_MANAGED),)).layers[0].source == _MANAGED


def test_layer_limits_and_duplicate_ids_are_checked_without_dropping_content() -> None:
    assert Document.from_record({"layers": []}) == Document(())
    rows = [Layer(str(index), "text", "Title").to_record() for index in range(MAX_LAYERS)]
    assert len(Document.from_record({"layers": rows}).layers) == MAX_LAYERS
    with pytest.raises(ValueError):
        Document.from_record({"layers": [*rows, rows[0] | {"id": "extra"}]})
    with pytest.raises(ValueError):
        Document.from_record({"layers": [rows[0], rows[0]]})


@pytest.mark.parametrize(
    "document",
    [
        None,
        {},
        {"layers": "invalid"},
        {"layers": [None]},
        {"layers": [], "color": "#123"},
        {"layers": [], "width": True},
        {"layers": [], "height": 0},
        {"layers": [], "width": 10**12},
    ],
)
def test_malformed_documents_reject_the_entire_preset(document) -> None:
    with pytest.raises(ValueError):
        Preset.from_record({"id": "item", "name": "Saved", "document": document})


@pytest.mark.parametrize("patch", [{"id": None}, {"name": " "}, {"name": "x" * 121}, {"extra": 0}])
def test_preset_rejects_invalid_metadata(patch) -> None:
    with pytest.raises(ValueError):
        Preset.from_record({"id": "id", "name": "Title", "document": {"layers": []}} | patch)
