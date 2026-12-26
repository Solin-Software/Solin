# pyright: strict
"""Portable tree projection and immutable file publication."""

from pathlib import Path

import pytest

from solin.core.linked_sync.binary_files import publish_bytes_immutable
from solin.core.linked_sync.materialization import portable_playlist_url
from solin.core.linked_sync.tree import ANCESTORS, PARENT, POSITION, flatten_nodes, rebuild_nodes
from solin.core.linked_sync.wire import Record


def media(key: str) -> Record:
    return {"id": key, "type": "media", "children": []}


def test_tied_positions_roundtrip_and_allow_an_insertion() -> None:
    flat = flatten_nodes([media("a"), media("b")])
    flat["b"][POSITION] = flat["a"][POSITION]
    assert flatten_nodes(rebuild_nodes(flat), flat) == flat
    desired = [media("a"), media("inserted"), media("b")]
    assert rebuild_nodes(flatten_nodes(desired, flat)) == desired


def test_cycle_and_lost_parent_resolve_independently_of_delivery_order() -> None:
    flat = flatten_nodes(
        [{"id": "a", "type": "section", "children": [{"id": "b", "type": "section"}]}, media("image")]
    )
    flat["a"][PARENT] = "b"
    flat["image"][PARENT] = "gone"
    flat["image"][ANCESTORS] = ["gone", "a"]
    tree = rebuild_nodes(flat)
    assert tree == rebuild_nodes(dict(reversed(list(flat.items()))))
    assert len(tree) == 1
    assert {child["id"] for child in tree[0]["children"]} == {"b", "image"}
    with pytest.raises(ValueError):
        flatten_nodes([media("same"), media("same")])


def test_immutable_publication_reuses_identical_bytes_and_refuses_conflicts(tmp_path: Path) -> None:
    path = tmp_path / "folder" / "object"
    assert publish_bytes_immutable(path, b"first")
    assert not publish_bytes_immutable(path, b"first")
    with pytest.raises(FileExistsError):
        publish_bytes_immutable(path, b"second")
    assert path.read_bytes() == b"first"
    assert list(path.parent.iterdir()) == [path]


def test_adoption_reuses_identical_external_bytes_and_keeps_unavailable_keys(tmp_path: Path) -> None:
    folder = tmp_path / "linked"
    folder.mkdir()
    source = tmp_path / "image.jpg"
    key, path = portable_playlist_url(str(source), folder)
    assert key == ".solin_cache/image.jpg" and path == str(folder / key)
    assert not (folder / key).exists()
    source.write_bytes(b"first")
    assert portable_playlist_url(str(source), folder) == (key, path)
    assert portable_playlist_url(str(folder / key), folder) == (key, None)
    source.write_bytes(b"second")
    second = portable_playlist_url(str(source), folder)
    assert second == portable_playlist_url(str(source), folder)
    assert (folder / key).read_bytes() == b"first"
    assert (folder / second[0]).read_bytes() == b"second"
    assert not list(folder.rglob("*.solin-stage"))
    url = "https://example.org/file.jpg"
    assert portable_playlist_url(url, folder) == (url, None)
