from dataclasses import replace
from itertools import product

import pytest

from solin.features.media_tree.details import MediaDetails
from solin.features.media_tree.domain import Node, Policy, Slot, Tree
from solin.features.media_tree.projection import Drag, visible

SECTION = Node("a", "section", "A")
SUB = Node("p", "subsection", "Part", "a")
MARK = Node("m", "marker", "Intro", "p")
AUDIO = Node("x", "media", "First", "p", path="a.wav", media_type="audio")
VIDEO = Node("y", "media", "Second", "a", path="b.mp4", media_type="video")
OTHER = Node("b", "section", "B")
LAST = Node("q", "subsection", "Final", "b")
NODES = (SECTION, SUB, MARK, AUDIO, VIDEO, OTHER, LAST)


def test_bulk_removal_keeps_other_occurrences_of_the_same_file_and_structure():
    duplicate = replace(AUDIO, id="again")
    tree = Tree((SECTION, SUB, MARK, AUDIO, duplicate, VIDEO))
    assert tree.remove_media(frozenset({AUDIO.id, VIDEO.id, MARK.id})) == (SECTION, SUB, MARK, duplicate)


def test_only_local_sources_are_checked_or_compared_as_files():
    remote = replace(VIDEO, parent="", path="https://example.invalid/Movie.mp4", artwork="cover")
    pending = replace(AUDIO, parent="", path="pending:track")
    local = replace(AUDIO, parent="", id="local")
    tree = Tree((pending, remote, local))
    assert tree.paths == (local.path,)
    assert remote.remote and not remote.pending and pending.pending and not pending.remote
    replacement = replace(local, path="new.wav")
    nodes, skipped = tree.import_files((replacement,), Slot("", 0), remote.id)
    assert not skipped and nodes[1].path == replacement.path and not nodes[1].artwork
    for source in (pending, remote):
        with pytest.raises(ValueError):
            tree.import_files((source,), Slot("", 0))


def test_structure_and_drop_rules_match_for_all_destinations():
    tree = Tree(NODES, Policy(move_markers=True))
    allowed = {"a": {""}, "p": {"a", "b"}, "m": {"p", "q"}, "x": {"", "a", "b", "p", "q"}}
    for key, parent in product(allowed, ("", *tree.by_id, "unknown")):
        if parent in allowed[key]:
            moved = Tree(tree.move(key, Slot(parent, 0)))
            assert moved.at(key) == Slot(parent, 0)
            assert moved.by_id.keys() == tree.by_id.keys()
        else:
            with pytest.raises(ValueError):
                tree.move(key, Slot(parent, 0))
    assert tree.nodes == NODES


def test_reordering_uses_post_removal_slot_for_mixed_siblings():
    tree = Tree(NODES)
    assert visible(Tree(tree.move("a", Slot("", 1)))) == ["b", "q", "a", "p", "m", "x", "y"]
    assert visible(Tree(tree.move("p", Slot("a", 1)))) == ["a", "y", "p", "m", "x", "b", "q"]
    assert visible(Tree(tree.move("p", Slot("b", 1)))) == ["a", "y", "b", "q", "p", "m", "x"]
    with pytest.raises(ValueError):
        tree.move("a", Slot("", 2))


def test_editing_collapsed_group_reveals_new_marker_and_delete_can_keep_media():
    tree = Tree((replace(SECTION, collapsed=True), replace(SUB, collapsed=True), *NODES[2:]))
    assert visible(tree) == ["a", "b", "q"]
    edited = Tree(tree.create("marker", "p", "  New  "))
    assert edited.nodes[2].title == "New"
    assert len(visible(edited)) == 8
    assert edited.remove("a", True) == (replace(AUDIO, parent=""), replace(VIDEO, parent=""), OTHER, LAST)
    assert edited.remove("a", False) == (OTHER, LAST)
    with pytest.raises(ValueError):
        edited.edit("a", "  ", "")


def test_repeat_and_marker_policies_are_independent_per_destination():
    tree = Tree(NODES, Policy(frozenset({"video"})))
    copies = (replace(AUDIO, id="new"), replace(VIDEO, id="one"), replace(VIDEO, id="two"))
    new, skipped = tree.import_files(copies, Slot("", 1))
    assert skipped == 1
    assert Tree(new).children[""] == ["a", "one", "two", "b"]
    with pytest.raises(ValueError):
        tree.move("m", Slot("q", 0))
    assert not Drag(tree, "m", tuple(visible(tree))).can_enter("q")
    other = Tree(policy=Policy(move_markers=True))
    assert other.import_files(copies, Slot("", 0))[1] == 1
    relinked, skipped = tree.import_files((replace(AUDIO, path="new.wav"),), Slot("", 0), "x")
    assert not skipped and relinked[3] == replace(AUDIO, path="new.wav")


@pytest.mark.parametrize("path", ["https://example.invalid/chapter.mp3", "pending:a"])
def test_only_identified_nwt_audio_can_repeat_independently_of_destination(path):
    details = MediaDetails(key_symbol="nwt", language="T", book_number=43, track=3)
    chapter = replace(AUDIO, parent="", path=path, details=details)
    passage = replace(chapter, id="cut", details=replace(details, requested_verses=((16, 18),)))
    for policy in (Policy(), Policy(frozenset({"video"}))):
        nodes, skipped = Tree(policy=policy).insert_media(
            (chapter, passage, replace(passage, id="copy")), Slot("", 0)
        )
        assert not skipped and len(nodes) == 3
        assert Tree(nodes).remove("cut", False) == (chapter, nodes[2])
        for other in (replace(details, key_symbol="sjj"), replace(details, book_number=0)):
            item = replace(chapter, details=other)
            assert Tree((item,), policy).insert_media((replace(item, id="copy"),), Slot("", 1))[1] == 1


def test_preview_uses_horizontal_indent_to_leave_groups_and_never_changes_source():
    tree = Tree(NODES)
    drag = Drag(tree, "y", tuple(visible(tree)))
    for depth, slot in enumerate((Slot("", 1), Slot("a", 1), Slot("p", 2))):
        target = drag.locate("x", 0.9, depth)
        assert target and target.slot == slot
    assert tree.nodes == NODES


def test_media_before_a_sibling_belongs_to_its_list_at_any_pointer_indent():
    root_media = replace(VIDEO, parent="")
    for contents in ((), (SUB, MARK, AUDIO)):
        tree = Tree((SECTION, *contents, root_media, OTHER))
        drag = Drag(tree, "", tuple(visible(tree)))
        for depth in range(3):
            target = drag.locate("y", 0.4, depth)
            assert target and target.slot == Slot("", 1)


def test_closed_groups_are_boundaries_and_never_drag_destinations():
    tree = Tree(Tree(NODES).toggle("b"))
    for source in ("p", "x", ""):
        drag = Drag(tree, source, tuple(visible(tree)))
        for fraction, depth in product((0.1, 0.5, 0.9), range(3)):
            target = drag.locate("b", fraction, depth)
            assert not target or target.slot.parent != "b"
        assert "q" not in drag.keys


def test_every_preview_slot_matches_the_committed_row():
    tree = Tree(NODES, Policy(move_markers=True))
    for source in tree.by_id:
        drag = Drag(tree, source, tuple(visible(tree)))
        for key, fraction, depth in product(drag.keys, (0.1, 0.5, 0.9), range(3)):
            if target := drag.locate(key, fraction, depth):
                moved = Tree(tree.move(source, target.slot))
                assert visible(moved)[target.row] == source
                assert moved.depth[source] == target.depth
