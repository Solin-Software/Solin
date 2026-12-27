# pyright: strict
"""Journal compatibility at the editable tree boundary."""

from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pytest

from solin.core.linked_sync.discovery import (
    AUXILIARY,
    CONTENT,
    DISCOVERED,
    REPEATABLE,
    RESOURCE,
    SUPPRESSED,
    reconcile_discoveries,
    record_discovery_edits,
)
from solin.core.linked_sync.tree import flatten_nodes
from solin.core.media.framing import ImageTransform
from solin.features.linked_folders.codec import LinkedTree, decode_tree, encode_tree
from solin.features.media_tree.details import MediaDetails
from solin.features.media_tree.domain import Node, Tree


def test_main_playlist_projects_without_reauthoring_sparse_fields(tmp_path: Path) -> None:
    base = flatten_nodes(
        [
            {
                "id": "a",
                "type": "section",
                "name": "First",
                "color_hue": 135,
                "collapsed": True,
                "children": [
                    {
                        "id": "b",
                        "type": "subsection",
                        "name": "Part",
                        "children": [
                            {"id": "cue", "type": "marker", "text": "Go"},
                            {
                                "id": "v",
                                "type": "media",
                                "media_type": "video",
                                "url": "clips/talk.mp4",
                                RESOURCE: "clips/talk.mp4",
                                REPEATABLE: True,
                                "title": "Talk",
                                "track": "2",
                                "key_symbol": "pub",
                                "start_trim_ticks": 1,
                                "end_trim_ticks": 2,
                                "base_duration_ticks": 10000001,
                                "accuracy": 0,
                                "end_action": 0,
                                "extra": {"edition": 1},
                            },
                        ],
                    }
                ],
            }
        ]
    )
    base["$source:clips"] = {AUXILIARY: True, "entry": {"outputs": ["talk.mp4"]}}
    original = deepcopy(base)
    tree = decode_tree("playlist", tmp_path, base, current=(Node("a", "section", "First"),))
    group, sub, cue, video = tree.nodes
    assert not group.collapsed and group.title == "First"
    assert cue.parent == sub.id and cue.title == "Go"
    assert video.path == str(tmp_path / "clips" / "talk.mp4")
    assert video.details == MediaDetails(1, 2, 10000001, "pub", 2, accuracy=0, end_action=0)
    changed = replace(tree, nodes=(replace(group, collapsed=True), sub, cue, replace(video, title="Renamed")))
    edit = encode_tree("playlist", tmp_path, changed, base=base)
    assert edit.entities == {**base, "v": {**base["v"], "title": "Renamed"}}
    assert base == original


@pytest.mark.parametrize("namespace", ["meeting", "playlist"])
def test_local_folding_and_opt_in_shared_folding(namespace: str, tmp_path: Path) -> None:
    group = Node("group", "section", "A", collapsed=True)
    local = LinkedTree((group,))
    base = encode_tree(namespace, tmp_path, local).entities
    assert "collapsed" not in base[group.id]
    shared = encode_tree(namespace, tmp_path, local, base=base, local_collapse=False).entities
    assert shared[group.id]["collapsed"]
    expanded = (replace(group, collapsed=False),)
    assert not decode_tree(namespace, tmp_path, shared, current=expanded).nodes[0].collapsed
    assert decode_tree(namespace, tmp_path, shared, current=expanded, local_collapse=False).nodes[0].collapsed


@pytest.mark.parametrize("namespace", ["meeting", "playlist"])
def test_local_remote_pending_and_reset_media_fields(namespace: str, tmp_path: Path) -> None:
    image = Node(
        "i",
        "media",
        "Picture",
        path=str(tmp_path / ".solin_cache" / "i.png"),
        media_type="image",
        framing=ImageTransform(1.33333337, 0.2, -0.4),
    )
    clip = Node(
        "v",
        "media",
        "Clip",
        path="https://example.org/v.mp4",
        media_type="video",
        duration=2000,
        details=MediaDetails(1, 2, 20000000, doc_id=125, language="E"),
    )
    track = Node(
        "p",
        "media",
        "Song",
        path="pending:p",
        media_type="audio",
        details=MediaDetails(key_symbol="song", track=4),
    )
    nodes = (image, clip, track)
    base = encode_tree(namespace, tmp_path, LinkedTree(nodes)).entities
    assert base["i"][RESOURCE] == ".solin_cache/i.png"
    assert "pending:" not in str(base) and str(tmp_path) not in str(base)
    tree = decode_tree(namespace, tmp_path, base, current=nodes)
    assert tree.nodes == nodes
    reset = replace(
        tree,
        nodes=(
            replace(image, framing=ImageTransform()),
            replace(clip, details=replace(clip.details, start_trim_ticks=0, end_trim_ticks=0)),
            track,
        ),
    )
    edited = encode_tree(namespace, tmp_path, reset, base=base).entities
    assert "image_framing" not in edited["i"]
    assert decode_tree(namespace, tmp_path, edited).nodes == reset.nodes


@pytest.mark.parametrize("namespace", ["meeting", "playlist"])
@pytest.mark.parametrize("remote", [True, False])
def test_chapter_copies_survive_individual_removal(namespace: str, remote: bool, tmp_path: Path) -> None:
    path = "https://example.invalid/chapter.mp3" if remote else str(tmp_path / "chapter.mp3")
    details = MediaDetails(
        key_symbol="nwt",
        language="T",
        book_number=43,
        track=3,
        checksum="a" * 32,
        requested_verses=((16, 18), (20, 22)),
    ).cut(10_000_000, 20_000_000, 600_000_000)
    a = Node("a", "media", "A", path=path, media_type="audio", duration=60000, details=details)
    b = replace(a, id="b", title="B")
    base = encode_tree(namespace, tmp_path, LinkedTree((a, b))).entities
    tree = decode_tree(namespace, tmp_path, base)
    assert tree.nodes == (a, b)
    edited = encode_tree(namespace, tmp_path, replace(tree, nodes=(b,)), base=base)
    assert decode_tree(namespace, tmp_path, edited.entities).nodes == (b,)


def test_meeting_hidden_media_and_explicit_restore_keep_identity(tmp_path: Path) -> None:
    key = "media:talk:2"
    ref = {"file_path": "folder/slide.png", "mime_type": "image/png", "custom": True}
    raw = {
        "id": "x",
        "type": "media",
        "title": "Slide",
        "media_ref": ref,
        "meeting_generated": True,
        "meeting_source_key": key,
        RESOURCE: "folder/slide.png",
        CONTENT: {"size": 3, "sha256": "a" * 64},
        "__sync_canonical_generation": 1,
        "image_framing": ImageTransform(2).to_record(),
    }
    base = flatten_nodes([raw])
    base["$meeting"] = {
        AUXILIARY: True,
        "tree_key": "mwb:week",
        "canonical_reset_generation": 1,
        "meeting_folder_imports:folder/slide.png": {"path": "folder/slide.png"},
    }
    base["$canonical:1"] = {AUXILIARY: True, "generation": 1, "future": 1}
    tree = decode_tree("meeting", tmp_path, base)
    assert tree.nodes[0].path == str(tmp_path / "folder" / "slide.png")
    assert tree.origins["x"]["media_ref"]["custom"]
    assert encode_tree("meeting", tmp_path, tree, base=base).entities == base
    hidden = replace(
        tree,
        nodes=(),
        deleted_source_keys={key},
        hidden_canonical_media={key: {**raw, "media_ref": dict(ref, file_path=tree.nodes[0].path)}},
    )
    removed = encode_tree("meeting", tmp_path, hidden, base=base).entities
    assert "x" not in removed
    assert any(r.get(SUPPRESSED) and r.get("occurrence_id") == "x" for r in removed.values())
    assert removed["$canonical:1"]["hidden_canonical_media:" + key]["media_ref"] == ref
    assert removed["$canonical:1"]["future"] == 1
    reopened = decode_tree("meeting", tmp_path, removed)
    assert reopened.deleted_source_keys == {key}
    assert reopened.hidden_canonical_media == hidden.hidden_canonical_media
    restored = encode_tree("meeting", tmp_path, replace(tree, canonical_reset_generation=2), base=removed)
    assert restored.restore_ids == {"x"}
    assert restored.entities["$meeting"]["tree_key"] == "mwb:week"
    assert restored.entities["x"]["__sync_canonical_generation"] == 2
    after = decode_tree("meeting", tmp_path, restored.entities)
    assert not after.deleted_source_keys and not after.hidden_canonical_media
    assert after.nodes == tree.nodes
    assert not encode_tree("meeting", tmp_path, after, base=restored.entities).restore_ids


def test_absorbed_discovery_does_not_overwrite_claim(tmp_path: Path) -> None:
    item = {"type": "media", "title": "Photo", "media_type": "image", "url": "p.jpg", RESOURCE: "p.jpg"}
    fallback = flatten_nodes([{**item, "id": "auto", DISCOVERED: True}])
    base = record_discovery_edits(fallback, {"auto": {**fallback["auto"], "title": "Custom"}})
    base.update(flatten_nodes([{**item, "id": "claim"}]))
    tree = decode_tree("playlist", tmp_path, base)
    assert [(n.id, n.title) for n in tree.nodes] == [("claim", "Custom")]
    assert encode_tree("playlist", tmp_path, tree, base=base).entities == base
    edited = replace(tree, nodes=Tree(tree.nodes).edit("claim", "Changed", ""))
    updated = encode_tree("playlist", tmp_path, edited, base=base).entities
    assert updated["claim"]["title"] == "Photo"
    assert reconcile_discoveries(updated)["claim"]["title"] == "Changed"


@pytest.mark.parametrize(
    "path",
    ["../outside.mp4", "..\\outside.mp4", "/etc/item", "C:/elsewhere.mp4", ".solin_sync/file.mp4", "CON.mp4"],
)
def test_rejects_nonportable_media_on_read_and_write(tmp_path: Path, path: str) -> None:
    base = flatten_nodes([{"id": "a", "type": "media", "media_type": "video", "url": path}])
    with pytest.raises(ValueError):
        decode_tree("playlist", tmp_path, base)
    with pytest.raises(ValueError):
        encode_tree(
            "meeting", tmp_path, LinkedTree((Node("a", "media", "A", path=path, media_type="video"),))
        )


def test_materialized_image_uses_adopted_path_and_detaches_when_relinked(tmp_path: Path) -> None:
    folder = tmp_path / "linked"
    key = "media:illustration"
    picture = Node(
        "img", "media", "Image", path=str(folder / ".solin_cache" / "copy.jpg"), media_type="image"
    )
    tree = LinkedTree(
        (picture,),
        {
            "img": {
                "meeting_generated": True,
                "meeting_source_key": key,
                "media_ref": {"file_path": str(tmp_path / "assets" / "local.jpg"), "asset_hash": "a" * 64},
            }
        },
    )
    base = encode_tree("meeting", folder, tree).entities
    assert base["img"]["media_ref"]["file_path"] == ".solin_cache/copy.jpg"
    assert tree.origins["img"]["media_ref"]["file_path"].endswith("local.jpg")
    base["img"][CONTENT] = {"size": 30, "sha256": "b" * 64}
    changed = replace(picture, path=str(folder / "other.jpg"))
    edited = encode_tree("meeting", folder, LinkedTree((changed,), {}, {key}), base=base).entities
    assert not edited["img"].get("meeting_generated")
    assert "asset_hash" not in edited["img"]["media_ref"] and CONTENT not in edited["img"]
    assert edited["$canonical:0"]["hidden_canonical_media:" + key][CONTENT] == base["img"][CONTENT]


def test_restoring_from_database_recovers_hidden_extension_fields(tmp_path: Path) -> None:
    photo = Node("p", "media", "Photo", path=str(tmp_path / "p.jpg"), media_type="image")
    key = "media:photo"
    ready = LinkedTree((photo,), {"p": {"meeting_generated": True, "meeting_source_key": key}})
    base = encode_tree("meeting", tmp_path, ready).entities
    base["p"]["extension"] = {"important": True}
    base["p"][CONTENT] = {"size": 30, "sha256": "b" * 64}
    deleted = encode_tree("meeting", tmp_path, LinkedTree((), {}, {key}), base=base).entities
    edit = encode_tree("meeting", tmp_path, ready, base=deleted, restore=True)
    assert edit.restore_ids == {"p"}
    assert edit.entities["p"]["extension"] == base["p"]["extension"]
    assert edit.entities["p"][CONTENT] == base["p"][CONTENT]
    assert decode_tree("meeting", tmp_path, edit.entities).nodes == (photo,)


def test_main_meeting_cached_video_with_reference_keeps_its_local_source(tmp_path: Path) -> None:
    base = flatten_nodes(
        [
            {
                "id": "v",
                "type": "media",
                "media_type": "video",
                "title": "Clip",
                "media_ref": {"key_symbol": "pub", "track": 3, "file_path": ".solin_cache/a.mp4"},
                RESOURCE: ".solin_cache/a.mp4",
                "start_trim_ticks": 4,
            }
        ]
    )
    base["$meeting"] = {AUXILIARY: True, "canonical_reset_generation": None}
    base["$canonical:0"] = {AUXILIARY: True, "generation": 0}
    tree = decode_tree("meeting", tmp_path, base)
    assert tree.nodes[0].path == str(tmp_path / ".solin_cache" / "a.mp4")
    assert encode_tree("meeting", tmp_path, tree, base=base).entities == base


def test_reset_does_not_resurrect_old_generations_or_suppress_their_media(tmp_path: Path) -> None:
    base = flatten_nodes(
        [
            {
                "id": "stale",
                "type": "media",
                "title": "X",
                "media_type": "image",
                "meeting_generated": True,
                RESOURCE: "a.jpg",
                "__sync_canonical_generation": 1,
            }
        ]
    )
    base["$meeting"] = {AUXILIARY: True, "canonical_reset_generation": 2}
    base["$canonical:1"] = {AUXILIARY: True, "generation": 1, "deleted:old": True}
    base["$canonical:2"] = {AUXILIARY: True, "generation": 2}
    tree = decode_tree("meeting", tmp_path, base)
    assert not tree.nodes and not tree.deleted_source_keys
    assert encode_tree("meeting", tmp_path, tree, base=base).entities == base


def test_canonical_reset_clears_title_override_and_keeps_unknown_fields(tmp_path: Path) -> None:
    item = Node("s", "section", "Custom", color="#4586ce")
    key = "section:midweek:lac"
    modified = LinkedTree(
        (item,),
        {
            "s": {
                "meeting_generated": True,
                "meeting_source_key": key,
                "user_title_override": True,
                "custom": 41,
            }
        },
    )
    base = encode_tree("meeting", tmp_path, modified).entities
    restored = LinkedTree(
        (replace(item, title="Original"),), {"s": {"meeting_generated": True, "meeting_source_key": key}}
    )
    reset = encode_tree("meeting", tmp_path, restored, base=base, restore=True)
    assert not reset.entities["s"].get("user_title_override")
    assert reset.entities["s"]["custom"] == 41


def test_resolved_only_cache_and_nested_trim_do_not_create_phantom_changes(tmp_path: Path) -> None:
    base = flatten_nodes(
        [
            {
                "id": "video",
                "type": "media",
                "title": "Clip",
                "media_type": "video",
                "resolved_url": "clips/clip.mp4",
                "media_ref": {"start_trim_ticks": 348, "label": "C"},
            }
        ]
    )
    base["$meeting"] = {AUXILIARY: True, "canonical_reset_generation": 0}
    base["$canonical:0"] = {AUXILIARY: True, "generation": 0}
    tree = decode_tree("meeting", tmp_path, base)
    assert tree.nodes[0].path == str(tmp_path / "clips" / "clip.mp4")
    assert tree.nodes[0].details.start_trim_ticks == 348
    assert encode_tree("meeting", tmp_path, tree, base=base).entities == base
    cleared = replace(tree, nodes=(replace(tree.nodes[0], details=MediaDetails()),))
    edited = encode_tree("meeting", tmp_path, cleared, base=base).entities
    assert not decode_tree("meeting", tmp_path, edited).nodes[0].details.trimmed


def test_resolved_only_media_remains_sparse(tmp_path: Path) -> None:
    base = flatten_nodes(
        [{"id": "x", "type": "media", "title": "X", "media_type": "video", "resolved_url": "x.mp4"}]
    )
    tree = decode_tree("meeting", tmp_path, base)
    assert encode_tree("meeting", tmp_path, tree, base=base).entities["x"] == base["x"]


@pytest.mark.parametrize("reference", [42, {"file_path": 45}])
def test_invalid_reference_is_a_document_error(tmp_path: Path, reference: object) -> None:
    base = flatten_nodes([{"id": "x", "type": "media", "title": "X", "media_ref": reference}])
    with pytest.raises(ValueError):
        decode_tree("meeting", tmp_path, base)
