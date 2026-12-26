"""Publication identity and operator-state reconciliation, using only in-memory fixtures."""

from copy import deepcopy
from dataclasses import replace
from typing import Any

import pytest

from solin.features.meetings.mapping import additional_media, flatten
from solin.features.meetings.publication_models import (
    MeetingMedia,
    MeetingPublicationRef,
    MemorialData,
    WeekData,
)
from solin.features.meetings.tree_builder import MeetingTreeBuilder
from solin.features.meetings.tree_merger import MeetingTreeMerger
from solin.features.meetings.tree_types import Node, iter_nodes


def test_additional_media_uses_provenance_and_includes_folded_descendants():
    manual = {"type": "media", "id": "manual", "resolved_url": "https://example.org/m.mp4"}
    official = dict(manual, id="official", meeting_generated=True, media_ref={"file_path": "local.mp4"})
    group = dict(
        type="subsection",
        id="part",
        collapsed=True,
        children=[manual, official, {"type": "marker", "id": "intro"}],
    )
    layout = [
        dict(type="section", id="section", children=[group, dict(manual, id="sibling")]),
        dict(manual, id="root"),
    ]
    flat = list(flatten(layout))
    scopes = additional_media(tuple(n for n, _ in flat), {n.id: meta for n, meta in flat})
    assert scopes == {
        "part": {"manual"},
        "section": {"manual", "sibling"},
        "": {"manual", "sibling", "root"},
    }


def _video(number: int, **fields: Any) -> MeetingMedia:
    return MeetingMedia(
        multimedia_id=number, mime_type="video/mp4", key_symbol="book", track=number, **fields
    )


def _reference(title: str, doc: int = 8, ordinal: int = 2) -> MeetingPublicationRef:
    return MeetingPublicationRef(
        pub="book",
        section="tgw",
        publication_title=title,
        caption=f"<b>Article {doc}</b>",
        meps_doc_id=doc,
        begin_ordinal=ordinal,
        items=[_video(doc)],
    )


def _midweek(*refs: MeetingPublicationRef) -> list[Node]:
    return MeetingTreeBuilder().build_midweek(WeekData(mwb_publication_refs=list(refs)))


def _weekend(*items: MeetingMedia) -> list[Node]:
    return MeetingTreeBuilder().build_weekend(WeekData(wt_all_media=list(items)))


def _keys(nodes: list[Node]) -> list[str]:
    return [n["meeting_source_key"] for n in iter_nodes(nodes) if n.get("meeting_generated")]


def test_midweek_places_references_by_paragraph_and_keeps_editions_distinct() -> None:
    week = WeekData(
        mwb_all_media=[_video(1, begin_ordinal=1), _video(2, begin_ordinal=5)],
        mwb_publication_refs=[
            _reference("Book   A", 14, 4),
            _reference("Book B", 13, 3),
            _reference("Book A", 12, 2),
            MeetingPublicationRef(pub="empty"),
        ],
    )
    first, ministry, life = MeetingTreeBuilder().build_midweek(week)
    assert ministry["collapsed"] and life["collapsed"]
    before, book_a, book_b, after = first["children"]
    assert _keys([before, after]) == ["media:mwb:tgw:mm1", "media:mwb:tgw:mm2"]
    assert book_a["collapsed"] and book_a["id"] != book_b["id"]
    assert _keys(book_a["children"]) == [
        "marker:ref:tgw:book:12",
        "media:ref:tgw:book:12:mm12",
        "marker:ref:tgw:book:14",
        "media:ref:tgw:book:14:mm14",
    ]
    assert book_a["children"][0]["text"] == "Article 12"


def test_study_extracts_and_resolved_references_produce_the_same_single_group() -> None:
    week = WeekData(
        cbs_ref={"pub": "book", "publication_title": "Book", "doc_titles": {"8": "Article 8"}},
        cbs_items=[_video(8, cbs_article_title="Article 8")],
    )
    builder = MeetingTreeBuilder()
    initial = builder.build_midweek(week)
    week.mwb_publication_refs = [replace(_reference("Book"), is_cbs=True, section="lac")]
    resolved = builder.build_midweek(week)
    assert _keys(initial) == _keys(resolved)
    (group,) = resolved[2]["children"]
    assert not group["collapsed"]
    assert _keys(group["children"]) == ["marker:cbs:8", "media:cbs:book:8:mm8"]


def test_memorial_repeats_share_an_asset_but_are_individually_editable() -> None:
    item = _video(3, start_trim_ticks=200, base_duration_ticks=800)
    data = MemorialData(videos=[item, item])
    tree = MeetingTreeBuilder().build_memorial(data)
    first, second = tree[0]["children"]
    assert first["meeting_source_key"] == "media:memorial:mm3"
    assert first["id"] != second["id"] and first["media_ref"] == second["media_ref"]
    assert first["start_trim_ticks"] == 200 and "start_trim_ticks" not in first["media_ref"]
    assert first["media_ref"]["jw_identity_authoritative"]
    remaining = MeetingTreeMerger(tree, {first["meeting_source_key"]}).merge([])
    assert remaining[0]["children"] == [second]
    assert MeetingTreeBuilder().build_memorial(data) == tree


def test_refresh_preserves_moved_official_edits_and_local_placements_across_partial_retries() -> None:
    saved = _midweek(_reference("Old"))
    group = saved[0]["children"][0]
    marker, moved = group["children"]
    marker.update(text="Cue", user_title_override=True)
    group["children"].remove(moved)
    moved.update(start_trim_ticks=40, resolved_url="https://example.org/old")
    saved[2].update(color="#123456", collapsed=True, user_title_override=True, title="Local")
    saved[2]["children"].append({"type": "subsection", "id": "manual", "title": "Notes", "children": [moved]})
    incoming = _midweek(_reference("New"))
    video = incoming[0]["children"][0]["children"][1]
    video.update(resolved_url="https://example.org/fresh", title="New video")
    original = deepcopy((saved, incoming))
    partial = MeetingTreeMerger(incoming, preserve_missing=True).merge(saved)
    final = MeetingTreeMerger(incoming).merge(partial)
    assert (saved, incoming) == original
    assert final == partial
    assert sorted(_keys(final)) == sorted(_keys(incoming))
    (renamed,) = final[0]["children"]
    assert renamed["title"] == "New"
    assert renamed["children"][0]["text"] == "Cue"
    section = final[2]
    assert section["color"] == "#123456" and section["title"] == "Local" and section["collapsed"]
    (updated,) = section["children"][0]["children"]
    assert updated["id"] == moved["id"]
    assert updated["start_trim_ticks"] == 40
    assert updated["resolved_url"] == video["resolved_url"]
    assert updated["title"] == video["title"]


def test_partial_retains_unavailable_items_until_complete_without_restoring_deletions() -> None:
    saved = _weekend(_video(2), _video(3), _video(4))
    saved[1]["children"].reverse()
    incoming = _weekend(_video(1), _video(2), _video(3), _video(5))
    deleted = {"media:wt:mm3"}
    partial = MeetingTreeMerger(incoming, deleted, preserve_missing=True).merge(saved)
    assert _keys(partial[1]["children"]) == ["media:wt:mm4", "media:wt:mm1", "media:wt:mm2", "media:wt:mm5"]
    complete = MeetingTreeMerger(incoming, deleted).merge(partial)
    assert _keys(complete[1]["children"]) == ["media:wt:mm1", "media:wt:mm2", "media:wt:mm5"]
    assert MeetingTreeMerger(incoming, deleted).merge(None) == complete


def test_returning_edition_does_not_reuse_a_renamed_publication_id() -> None:
    original = _midweek(_reference("Old"))
    updated = MeetingTreeMerger(_midweek(_reference("New"))).merge(original)
    both = _midweek(_reference("Old", doc=9), _reference("New"))
    final = MeetingTreeMerger(both).merge(updated)
    assert _keys(final) == _keys(both)
    assert len({n["id"] for n in iter_nodes(final)}) == len(_keys(both))


def test_removed_publication_keeps_operator_marker_inside_a_valid_manual_group() -> None:
    saved = _midweek(_reference("Book"))
    note = {"id": "note", "type": "marker", "text": "Cue", "children": []}
    saved[0]["children"][0]["children"].append(note)
    merger = MeetingTreeMerger(_midweek())
    result = merger.merge(saved)
    (wrapper,) = result[0]["children"]
    assert wrapper["type"] == "subsection" and not wrapper.get("meeting_generated")
    assert wrapper["children"] == [note]
    assert merger.merge(result) == result


@pytest.mark.parametrize("track", [2, 3])
def test_remote_identity_survives_relocation_but_never_reuses_another_track(track: int) -> None:
    item = _video(2, file_path="old.mp4")
    saved = _weekend(item)
    old = saved[1]["children"][0]
    old.update(resolved_url="https://example.org/clip", title="Resolved", auto_title=False, end_trim_ticks=10)
    canonical = _weekend(replace(item, file_path="", track=track))
    updated = MeetingTreeMerger(canonical).merge(saved)[1]["children"][0]
    if track == item.track:
        assert updated["resolved_url"] == old["resolved_url"]
        assert updated["title"] == old["title"] and updated["end_trim_ticks"] == 10
    else:
        assert "resolved_url" not in updated and "end_trim_ticks" not in updated
        assert updated["auto_title"]


def test_imported_image_retains_framing_without_copying_obsolete_resolution() -> None:
    image = MeetingMedia(multimedia_id=7, mime_type="image/jpeg", file_path="old.jpg")
    saved = _weekend(image)
    framing = {"scale": 1.2}
    saved[1]["children"][0].update(image_framing=framing, thumbnail_url="obsolete")
    source = {"pub": "w", "issue": "20261200", "language": "T", "member": "images/a.jpg"}
    current = replace(image, publication_source=source, file_path="new.jpg")
    canonical = _weekend(current)
    merged = MeetingTreeMerger(canonical).merge(saved)[1]["children"][0]
    assert merged["image_framing"] == framing and "thumbnail_url" not in merged
    relocated = _weekend(
        replace(current, file_path="other.jpg", publication_source=dict(source, checksum="new"))
    )
    assert relocated[1]["children"][0]["meeting_source_hash"] == merged["meeting_source_hash"]


def test_partial_extraction_preserves_only_the_matching_publication_member() -> None:
    source = {"pub": "w", "issue": "20261200", "language": "T", "member": "a.jpg", "checksum": "old"}
    image = MeetingMedia(
        multimedia_id=7,
        mime_type="image/jpeg",
        file_path="ready.jpg",
        meps_doc_id=101,
        publication_source=source,
        asset_hash="ready",
    )
    saved = _weekend(image)
    for member in ("a.jpg", "other.jpg"):
        missing = replace(
            image, file_path="", asset_hash="", publication_source=dict(source, member=member, checksum="new")
        )
        merged = MeetingTreeMerger(_weekend(missing), preserve_missing=True).merge(saved)
        ref = merged[1]["children"][0]["media_ref"]
        if member == source["member"]:
            assert ref["file_path"] == image.file_path and ref["asset_hash"] == image.asset_hash
            assert ref["publication_source"] == source
        else:
            assert not ref["file_path"] and not ref["asset_hash"]
