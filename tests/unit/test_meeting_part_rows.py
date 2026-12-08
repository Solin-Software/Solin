"""Part rows in meeting playlists: a scene (or the next participants) instead of a file."""

from __future__ import annotations

import json
from pathlib import Path

from solin.core.media.identity import partition_media_items
from solin.core.meetings.media_nodes import create_part_media_node, playlist_item_from_meeting_node
from solin.core.playlists.part_items import part_url
from tests.unit.test_meeting_linked_folder_sync import _identity, _linked_folder_sync


def test_part_row_keeps_its_target_and_copies_to_a_playlist_as_a_part():
    node = create_part_media_node("Bible reading", "speaker")
    assert (node["type"], node["media_type"], node["media_ref"]["file_path"]) == (
        "media", "part", part_url("speaker"))
    item = playlist_item_from_meeting_node(node, url="")
    assert (item["type"], item["url"], item["title"]) == ("part", part_url("speaker"), "Bible reading")


def test_several_parts_with_the_same_target_are_not_duplicates():
    first = create_part_media_node("Talk")["media_ref"]
    second = create_part_media_node("Comments")["media_ref"]
    partition = partition_media_items([first], [second])
    assert partition.duplicate_items == () and len(partition.unique_items) == 1


def test_linked_folder_sync_keeps_part_rows_without_treating_them_as_files(tmp_path: Path):
    service = _linked_folder_sync()
    folder = tmp_path / "2026-05-25 MW"
    folder.mkdir()
    media = folder / "talk.mp4"
    media.write_bytes(b"video")
    nodes = [
        {"id": "m", "type": "media", "title": "Talk", "children": [],
         "media_ref": {"file_path": str(media), "mime_type": "video/mp4"}},
        create_part_media_node("Comments"),
        create_part_media_node("Reading", "speaker"),
    ]

    materialized, linked = service.materialize_tree_files(nodes, folder, generated_roots=[])
    assert [n["media_ref"]["file_path"] for n in materialized[1:]] == [
        "solin-part:participants", "solin-part:scene/speaker"]
    assert set(linked) == {str(media)}
    assert sorted(p.name for p in folder.iterdir() if not p.name.startswith(".")) == ["talk.mp4"]

    service.save_tree(
        folder, _identity("mwb"), nodes=materialized, deleted_source_keys=set(),
        linked_folder_files=linked, meeting_folder_imports={}, expected_revision=0, enable=True,
        canonical_reset_generation=0, hidden_canonical_media={},
    )
    saved = json.loads((folder / ".solin_sync" / "meeting" / "snapshot.json").read_text(encoding="utf-8"))
    assert "solin-part:scene/speaker" in json.dumps(saved)

    loaded = service.load_tree(str(tmp_path), _identity("mwb"))
    assert loaded is not None
    assert [(n["title"], n["media_ref"]["file_path"]) for n in loaded.nodes] == [
        ("Talk", str(media)),
        ("Comments", "solin-part:participants"),
        ("Reading", "solin-part:scene/speaker"),
    ]


def test_meeting_controller_adds_a_part_row_and_keeps_repeated_parts():
    from types import SimpleNamespace

    from solin.widgets.meetings.tree_controller import (
        MeetingTreeController,
        _partition_meeting_media_nodes,
    )

    captured = []
    fake = SimpleNamespace(_insert_nodes=lambda *args: captured.append(args) or True)
    assert MeetingTreeController.add_part(fake, "Comments", list_id="section:living", insert_index=1)
    list_id, index, nodes = captured[0]
    assert (list_id, index, nodes[0]["title"], nodes[0]["media_ref"]["file_path"]) == (
        "section:living", 1, "Comments", "solin-part:participants")

    existing = [nodes[0]["media_ref"]]
    accepted, duplicates = _partition_meeting_media_nodes(existing, [create_part_media_node("Other")])
    assert len(accepted) == 1 and duplicates == []


def test_part_rows_are_presented_in_meeting_and_playlist_trees():
    from solin.core.playlists.part_items import create_part_item
    from solin.ui.qml.media_tree.meeting_presenter import MeetingTreePresenter
    from solin.ui.qml.media_tree.playlist_presenter import PlaylistTreePresenter

    meeting = MeetingTreePresenter(lambda media_type: media_type).build(
        "mwb:test", [create_part_media_node("Comments")], revision=1)
    assert [(n.thawed_roles()["title"], n.thawed_roles()["mediaType"]) for n in meeting.roots] == [("Comments", "part")]

    item = create_part_item("Reading", "speaker")
    playlist = PlaylistTreePresenter().build(
        {"id": "pl", "name": "List", "items": [item], "sections": []}, revision=1)
    assert [n.thawed_roles()["mediaType"] for n in playlist.roots] == ["part"]
