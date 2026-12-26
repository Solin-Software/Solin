"""Fields shared by the music, video and publication replies."""

import pytest

from solin.core.jw import payload
from solin.core.jw.publication_links import select_pub_media_file

CDN = "https://cfp2.jw-cdn.org/"


@pytest.mark.parametrize("bad", [None, True, "", "soon", "inf", "nan", -1, 0, 2**63, [], {}])
def test_unusable_durations_fall_back_to_the_next_source(bad):
    assert payload.seconds({"duration": bad}) == 0
    assert payload.duration_ms({"duration": bad}, {"duration": "61.4"}) == 61400


@pytest.mark.parametrize(
    "item",
    [
        {"trackImage": CDN + "art.jpg"},
        {"trackImage": {"url": CDN + "art.jpg"}, "images": {"wss": {"sm": CDN + "other.jpg"}}},
        {
            "trackImage": {"url": ""},
            "images": {"sqr": {"lg": CDN + "art.jpg"}, "pnr": {"sm": CDN + "no.jpg"}},
        },
        {"trackImage": "https://invalid.example/a.jpg", "images": {"cvr": {"sm": CDN + "art.jpg"}}},
        {"images": {"wss": {"sm": "http://", "md": 3, "lg": CDN + "art.jpg"}, "lsr": []}},
    ],
)
def test_first_safe_thumbnail_wins(item):
    assert payload.thumbnail(item) == CDN + "art.jpg"


@pytest.mark.parametrize(
    "item", [{}, {"trackImage": 1, "images": []}, {"images": {"wss": {"sm": "file:///a"}}}]
)
def test_missing_or_unsafe_thumbnails_are_empty(item):
    assert payload.thumbnail(item) == ""


def test_publication_links_keep_timing_finer_than_a_millisecond():
    row = {"file": {"url": CDN + "a.mp4", "duration": 140.7590021}, "trackImage": {"url": ""}}
    link = select_pub_media_file({"files": {"E": {"MP4": [row]}}}, "E", ("MP4",))
    assert link and link.duration_ticks == 1_407_590_021 and link.thumbnail_url == ""
