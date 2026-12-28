from dataclasses import replace

import pytest

from solin.features.bible.domain import Chapter, Clip, Marker, Position, Timeline, select
from solin.features.bible.selection import VideoSelection


def _chapter(*labels: int) -> Chapter:
    markers = tuple(Marker(v, i * 1000 + 100, i * 1000 + 900) for i, v in enumerate(labels))
    return Chapter(43, 3, "John", "https://example.org/audio.mp3", "", len(labels) * 1000 + 100, markers)


def test_selection_is_an_inclusive_union_in_either_direction():
    intervals = select(((20, 22),), 18, 16)
    assert intervals == ((16, 18), (20, 22))
    assert select(intervals, 17, 17) == intervals
    assert select(intervals, 19, 19) == ((16, 22),)
    assert select(intervals, 17, 24) == ((16, 24),)


def test_disjoint_requests_keep_their_own_absolute_times_and_can_be_repeated():
    index = Timeline(_chapter(*range(16, 23)))
    requests = ((20, 21), (16, 17), (17, 18), (22, 22))
    expected = (
        Clip(16, 18, 100, 2900, ((16, 18),)),
        Clip(20, 22, 4100, 6900, ((20, 22),)),
    )
    assert index.plan(requests) == expected
    assert index.plan(requests) == expected


def test_all_marked_verses_exclude_intro_and_trailing_silence():
    chapter = _chapter(1, 2)
    index = Timeline(chapter)
    assert index.plan(()) == (Clip(0, 0, 0, chapter.duration_ms, ()),)
    assert index.plan(((1, 2),)) == (Clip(1, 2, 100, 1900, ((1, 2),)),)
    assert index.at(99) == Position("intro")
    assert index.at(100) == Position("verse", 1, 1)
    assert index.at(900) == Position("gap")
    assert index.at(1899) == Position("verse", 2, 2)
    assert index.at(1900) == index.at(chapter.duration_ms) == index.at(-1) == Position("gap")
    assert index.at(899) == Position("verse", 1, 1)


def test_touching_markers_switch_at_the_exact_shared_boundary():
    markers = (Marker(1, 100, 500), Marker(2, 500, 900))
    index = Timeline(replace(_chapter(1, 2), markers=markers))
    assert index.at(499) == Position("verse", 1, 1)
    assert index.at(500) == Position("verse", 2, 2)
    assert index.plan(((1, 1),))[0].end_ms == 500


@pytest.mark.parametrize("spoken", [None, frozenset({22, 23, 24})])
def test_genesis_group_never_invents_a_boundary(spoken: frozenset[int] | None):
    index = Timeline(_chapter(22, 24), spoken)
    assert index.verses == (22, 23, 24)
    for verse in (22, 23):
        request = ((verse, verse),)
        assert index.plan(request) == (Clip(22, 23, 100, 900, request, "group"),)
    assert index.plan(((22, 23),)) == (Clip(22, 23, 100, 900, ((22, 23),)),)
    assert index.at(800) == Position("group", 22, 23)
    assert index.at(900) == Position("gap")


def test_no_text_does_not_fill_large_numeric_jumps_or_leading_omissions():
    assert Timeline(_chapter(12, 13)).verses == (12, 13)
    index = Timeline(_chapter(1, 2, 99))
    assert index.verses == (1, 2, 99)
    assert index.at(1100) == Position("verse", 2, 2)


def test_nonverse_catalog_labels_do_not_erase_reliable_boundaries():
    index = Timeline(_chapter(0, 1, 999, 3, 4))
    assert index.verses == (1, 2, 3, 4)
    assert index.at(100) == Position("intro")
    assert index.at(2100) == Position("conflict")
    assert index.plan(((2, 2),))[0].warning == "chapter"
    assert index.plan(((3, 4),)) == (Clip(3, 4, 3100, 4900, ((3, 4),)),)


def test_luke_editorial_gap_recomputes_without_losing_other_requested_references():
    chapter = _chapter(15, 16, 18)
    request = ((15, 15), (17, 17))
    assert Timeline(chapter).plan(request)[-1].warning == "group"
    index = Timeline(chapter, frozenset({15, 16, 18}))
    assert index.verses == (15, 16, 18)
    assert index.plan(request) == (Clip(0, 0, 0, chapter.duration_ms, request, "chapter"),)
    assert index.plan(((16, 18),)) == (Clip(16, 18, 1100, 2900, ((16, 18),)),)
    assert index.at(1100) == Position("verse", 16, 16)


def test_editorial_labels_are_not_spoken_even_if_they_have_markers():
    chapter = _chapter(10, 11, 12, 13)
    index = Timeline(chapter, frozenset({12, 13}))
    assert index.verses == (12, 13)
    assert index.at(1100).kind == "conflict"
    assert index.plan(((12, 12),)) == (Clip(12, 12, 2100, 2900, ((12, 12),)),)
    assert Timeline(chapter, frozenset()).verses == ()


def test_revelation_unmatched_final_label_never_extends_the_previous_verse():
    index = Timeline(_chapter(6, 7, 9), frozenset({6, 7, 8}))
    assert index.verses == (6, 7, 8)
    assert index.plan(((7, 7),)) == (Clip(7, 7, 1100, 1900, ((7, 7),)),)
    assert index.plan(((8, 8),))[0].warning == "chapter"
    assert index.at(2100).kind == "conflict"


def test_samuel_repeated_labels_expand_only_unreliable_boundaries():
    index = Timeline(_chapter(1, 5, 3, 4, 5, 6))
    for verse in (2, 5):
        request = ((verse, verse),)
        assert index.plan(request) == (Clip(2, 5, 900, 5100, request, "conflict"),)
    assert index.plan(((3, 4),)) == (Clip(3, 4, 2100, 3900, ((3, 4),)),)
    assert index.plan(((2, 5),)) == (Clip(2, 5, 900, 5100, ((2, 5),)),)
    assert index.at(1100).kind == index.at(4100).kind == "conflict"
    assert index.at(2100) == Position("verse", 3, 3)


def test_video_never_uses_outer_audio_bounds_to_infer_internal_timing():
    chapter = _chapter(1, 5, 3, 4, 5, 6, 7)
    selection = VideoSelection(chapter)
    selection.reset(True)
    assert not selection.runs  # No text yet.
    selection.supply_text({i: str(i) for i in range(1, 8)})
    assert selection.grid_verses == (1, 2, 3, 4, 5, 6, 7)
    selection.choose(5)
    assert not selection.selected
    selection.choose(6)
    selection.choose(2)
    assert selection.anchor == 6
    selection.choose(1)
    assert selection.intervals == ((1, 1), (3, 4), (6, 6))
    selection.remove(1)
    assert selection.selected == [1, 6]
    selection.reset(True)
    assert selection.selected == [1, 3, 4, 6, 7]
    assert [(run[0].start_ms, run[-1].end_ms) for run in selection.runs] == [
        (100, 900),
        (2100, 3900),
        (5100, 6900),
    ]
    selection.choose(4)
    assert selection.selected == [1, 3, 6, 7]


def test_exact_runs_never_cross_nonverse_audio_or_use_an_inferred_group():
    chapter = _chapter(1, 3, 999, 4, 5)
    timeline = Timeline(chapter, frozenset(range(1, 6)))
    assert timeline.exact_runs() == ((chapter.markers[1],), chapter.markers[3:])
    swapped = _chapter(1, 3, 2, 4)
    assert Timeline(swapped).exact_runs() == (swapped.markers[:1], swapped.markers[-1:])


def test_overlapping_truncated_and_too_short_video_markers_are_not_selectable():
    chapter = replace(
        _chapter(1, 2, 3, 4),
        markers=(
            Marker(1, 0, 1000),
            Marker(2, 900, 1800),
            Marker(3, 2000, 2099),
            Marker(4, 3000, 4500),
        ),
    )
    assert not Timeline(chapter).exact_runs()


def test_expansion_can_swallow_multiple_earlier_cuts_without_losing_requests():
    index = Timeline(_chapter(1, 7, 3, 4, 5, 6, 7, 8))
    request = ((3, 3), (5, 5), (7, 7))
    assert index.plan(request) == (Clip(2, 7, 900, 7100, request, "conflict"),)


def test_repeated_label_without_a_right_anchor_requires_explicit_chapter_choice():
    chapter = _chapter(1, 2, 2)
    index = Timeline(chapter)
    assert index.plan(((2, 2),)) == (Clip(0, 0, 0, chapter.duration_ms, ((2, 2),), "chapter"),)
    assert index.plan(((1, 1),)) == (Clip(1, 1, 100, 900, ((1, 1),)),)


def test_out_of_order_numbers_use_surrounding_times_even_with_unsorted_input():
    chapter = _chapter(1, 3, 2, 4)
    index = Timeline(replace(chapter, markers=tuple(reversed(chapter.markers))))
    assert index.plan(((2, 2),)) == (Clip(2, 3, 900, 3100, ((2, 2),), "conflict"),)
    assert index.at(1100).kind == index.at(2100).kind == "conflict"


def test_nested_overlapping_times_are_ambiguous_until_the_longest_marker_ends():
    chapter = _chapter(1, 2, 3, 4)
    markers = (chapter.markers[0], Marker(2, 1100, 3000), *chapter.markers[2:])
    index = Timeline(replace(chapter, markers=markers))
    assert index.at(2100).kind == index.at(2950).kind == "conflict"
    assert index.at(3000).kind == "gap"
    assert index.plan(((3, 3),)) == (Clip(2, 3, 900, 3100, ((3, 3),), "conflict"),)


def test_numbers_final_marker_overrun_respects_duration_and_minimum_cut():
    chapter = _chapter(88, 89)
    index = Timeline(replace(chapter, duration_ms=1200))
    assert index.plan(((89, 89),)) == (Clip(89, 89, 1100, 1200, ((89, 89),)),)
    assert index.at(1200).kind == "gap"
    assert Timeline(replace(chapter, duration_ms=1199)).plan(((89, 89),))[0].warning == "chapter"


@pytest.mark.parametrize(
    "markers", [(), (Marker(1, -1, 100),), (Marker(1, 100, 100),), (Marker(1, 1200, 1300),)]
)
def test_missing_or_unusable_timing_only_offers_the_chapter(markers: tuple[Marker, ...]):
    index = Timeline(replace(_chapter(1), markers=markers), frozenset({1}))
    assert index.verses == ()
    assert index.plan(()) == (Clip(0, 0, 0, 1100, ()),)
    assert index.plan(((1, 1),)) == (Clip(0, 0, 0, 1100, ((1, 1),), "chapter"),)


@pytest.mark.parametrize("invalid", [True, -1, 0])
def test_invalid_chapter_duration_cannot_offer_a_fallback(invalid: int):
    with pytest.raises(ValueError):
        Timeline(replace(_chapter(1), duration_ms=invalid))


@pytest.mark.parametrize("invalid", [True, -1, 0, 2**31])
def test_invalid_verse_inputs_are_distinct_from_unavailable_cuts(invalid: int):
    chapter = _chapter(1, 2)
    with pytest.raises(ValueError):
        Timeline(chapter, frozenset({invalid}))
    with pytest.raises(ValueError):
        select((), invalid, 1)
    with pytest.raises(ValueError):
        Timeline(chapter).plan(((1, invalid),))
