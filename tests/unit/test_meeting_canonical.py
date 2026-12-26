"""Official meeting layout and operator content across a restore."""

from copy import deepcopy

import pytest

from solin.features.media_tree.domain import Tree
from solin.features.meetings.canonical import changed, restore
from solin.features.meetings.mapping import flatten, nested
from solin.features.meetings.publication_models import MeetingMedia, MeetingPublicationRef, WeekData
from solin.features.meetings.tree_builder import MeetingTreeBuilder
from solin.features.meetings.tree_types import Node, iter_nodes


def _stored(nodes: list[Node]) -> list[Node]:
    flat = list(flatten(nodes))
    tree = Tree(tuple(node for node, _ in flat))
    return nested(tree.nodes, {node.id: meta for node, meta in flat})


def _official() -> list[Node]:
    article = MeetingPublicationRef(
        section="tgw",
        pub="book",
        publication_title="Book",
        caption="Article",
        meps_doc_id=8,
        items=[MeetingMedia(multimedia_id=1, key_symbol="book", track=1)],
    )
    return MeetingTreeBuilder().build_midweek(WeekData(mwb_publication_refs=[article]))


def _local(key: str) -> Node:
    return {
        "id": key,
        "type": "media",
        "title": key,
        "media_ref": {"file_path": f"{key}.mp4"},
        "children": [],
    }


def test_no_baseline_leaves_current_tree_intact() -> None:
    current = _official()
    assert not changed([], current, {"obsolete"})
    result = restore([], current)
    assert result == current
    result[0]["children"].clear()
    assert current[0]["children"]


def test_diff_ignores_manual_content_fold_state_and_media_enrichment() -> None:
    canonical = _official()
    current = _stored(canonical)
    current.insert(0, _local("opening"))
    section = current[1]
    section.update(collapsed=True, color=section["color"].upper())
    group = section["children"][0]
    group["children"].insert(1, _local("cue"))
    video = group["children"][-1]
    video.update(
        id="saved",
        title="Resolved",
        auto_title=False,
        resolved_url="https://example.org/v",
        start_trim_ticks=10,
        image_framing={"scale": 2},
    )
    assert not changed(canonical, current, {"obsolete"})
    assert changed(canonical, current, {video["meeting_source_key"]})
    restored = restore(canonical, current)
    assert restored[0]["id"] == "opening"
    assert next(n for n in iter_nodes(restored) if n["id"] == "saved")["title"] == "Resolved"


@pytest.mark.parametrize(
    ("kind", "edit"),
    [
        ("section", {"user_title_override": True}),
        ("section", {"color": "#112233"}),
        ("subsection", {"title": "Notes"}),
        ("marker", {"text": "Cue"}),
        ("media", {"user_title_override": True}),
        ("media", {"meeting_source_key": "replacement"}),
    ],
)
def test_detects_and_resets_individual_official_edits(kind: str, edit: dict) -> None:
    canonical = _stored(_official())
    current = deepcopy(canonical)
    next(node for node in iter_nodes(current) if node["type"] == kind).update(edit)
    assert changed(canonical, current, set())
    assert restore(canonical, current) == canonical


def test_restores_official_parent_even_when_preorder_is_unchanged() -> None:
    canonical = _stored(_official())
    current = deepcopy(canonical)
    section = current[0]
    group = section["children"][0]
    group.update(id="saved-group", collapsed=False)
    video = group["children"].pop()
    video.update(
        id="saved-video",
        title="Custom",
        user_title_override=True,
        start_trim_ticks=45,
        end_trim_ticks=75,
        image_framing={"scale": 2},
    )
    manual = {"type": "subsection", "id": "manual", "title": "Notes", "children": [_local("extra"), video]}
    section["children"].append(manual)
    original = deepcopy((canonical, current))
    assert changed(canonical, current, set())

    result = restore(canonical, current)
    restored, notes = result[0]["children"]
    assert restored["id"] == group["id"] and not restored["collapsed"]
    assert notes["children"] == [_local("extra")]
    media = restored["children"][-1]
    assert media["title"] == "Media" and not media.get("user_title_override")
    for field in ("id", "start_trim_ticks", "end_trim_ticks", "image_framing"):
        assert media[field] == video[field]
    assert not changed(canonical, _stored(result), set())
    assert restore(canonical, result) == result
    media["image_framing"].clear()
    notes["children"][0]["media_ref"].clear()
    assert (canonical, current) == original


def test_hidden_occurrence_with_relinked_id_keeps_both_assets() -> None:
    canonical = _stored(_official())
    hidden = canonical[0]["children"][0]["children"][-1]
    hidden.update(title="Resolved", auto_title=False, resolved_url="https://example.org/original")
    current = deepcopy(canonical)
    children = current[0]["children"][0]["children"]
    children[-1] = _local(hidden["id"])
    assert changed(canonical, current, set())

    result = _stored(restore(canonical, current))
    _, local, official = result[0]["children"][0]["children"]
    assert local["id"] == hidden["id"] and local["media_ref"] == children[-1]["media_ref"]
    assert official["id"] != local["id"]
    assert official["resolved_url"] == hidden["resolved_url"] and official["title"] == hidden["title"]
    assert not changed(canonical, result, set())
    assert restore(canonical, result) == result
    assert restore(canonical, []) == canonical


def test_manual_runs_follow_next_anchor_then_previous_without_crossing() -> None:
    a, b, c = _official()
    current = [_local("prefix"), b, _local("middle"), c, _local("tail")]
    restored = restore([a, b, c], current)
    assert [n["id"] for n in restored] == [a["id"], "prefix", b["id"], "middle", c["id"], "tail"]

    crossed = [a, _local("first"), b, _local("second"), c]
    assert changed([c, a, b], crossed, set())
    restored = restore([c, a, b], crossed)
    assert not changed([c, a, b], restored, set())
    assert [n["id"] for n in restored if not n.get("meeting_generated")] == ["first", "second"]


def test_stale_groups_keep_only_the_hierarchy_required_by_manual_items() -> None:
    stale, *canonical = _official()
    group = stale["children"][0]
    group["children"].append({"id": "note", "type": "marker", "text": "Note", "children": []})
    current = [*canonical, stale]
    assert changed(canonical, current, set())
    result = _stored(restore(canonical, current))
    assert not changed(canonical, result, set())
    assert [n["id"] for n in iter_nodes(result) if not n.get("meeting_generated")] == [
        stale["id"],
        group["id"],
        "note",
    ]
    group["children"] = [_local("clip")]
    assert restore(canonical, current) == [*canonical, _local("clip")]
