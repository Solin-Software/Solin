"""Exercise JW video normalization through the bounded transport without live network access."""

import gzip
import json
from io import BytesIO
from threading import Event
from urllib.parse import parse_qs, urlsplit

import pytest

from solin.core.jw import transport, videos
from solin.core.jw.videos import VideoFile, VideoSection
from tests.support.jw_videos import CDN, START, category, media


@pytest.fixture
def respond(monkeypatch):
    def install(payload, *, encode=gzip.compress):
        requests = []

        def open_resource(url, **options):
            requests.append((url, options))
            return BytesIO(encode(json.dumps(payload).encode()))

        monkeypatch.setattr(transport, "open_resource", open_resource)
        return requests

    return install


def test_section_flattens_subcategories_once_and_keeps_display_metadata(respond):
    image = {"wss": {"lg": f"{CDN}large.jpg", "sm": f"{CDN}small.jpg"}}
    payload = category("VODStudio", [media(1, "A\nstray  break", images=image), media(2)])
    payload["category"]["subcategories"].append({"key": "Other", "media": [media(2, "Repeated"), media(3)]})
    requests = respond(payload)

    first, second, third = videos.fetch_section("E", "VODStudio")

    assert (first.title, first.duration_ms, first.thumbnail_url) == (
        "A stray break",
        61400,
        f"{CDN}small.jpg",
    )
    assert first.published == int(START.timestamp()) + 86400
    assert first.files == tuple(VideoFile(h, f"{CDN}1-{h}.mp4") for h in (240, 480, 720))
    assert (second.title, third.key) == ("Video 2", "pub-demo_E_3_VIDEO")
    ((url, options),) = requests
    assert "/categories/E/VODStudio?" in url
    assert options == {"compressed": True}


def test_subtitled_files_are_used_only_without_a_clean_edition(respond):
    def file(name, label, subtitled, mimetype="video/mp4"):
        return {
            "progressiveDownloadURL": CDN + name,
            "label": label,
            "subtitled": subtitled,
            "mimetype": mimetype,
        }

    mixed = media(1, files=[file("sub", "720p", True), file("clean", "480p", False)])
    signed = media(2, files=[file("low", "240p", True), file("phone", "360p", False, "video/3gpp")])
    respond(category("VODStudio", [mixed, signed]))

    first, second = videos.fetch_section("ASL", "VODStudio")

    assert first.files == (VideoFile(480, f"{CDN}clean"),)
    assert second.files == (VideoFile(240, f"{CDN}low"),)


@pytest.mark.parametrize(
    "fields",
    [
        {"title": " \n"},
        {"naturalKey": "pub-osg_E_1_AUDIO"},
        {"type": "audio"},
        {"files": []},
        {"files": [{"progressiveDownloadURL": "https://example.org/a.mp4", "label": "720p"}]},
    ],
)
def test_unusable_items_are_skipped_without_losing_the_section(respond, fields):
    respond(category("VODStudio", [media(1) | fields, media(2)]))
    assert [video.key for video in videos.fetch_section("E", "VODStudio")] == ["pub-demo_E_2_VIDEO"]


@pytest.mark.parametrize("published", [None, "yesterday", "2026-01-01T00:00:00", "0001-01-01T00:00:00+14:00"])
def test_unknown_publication_date_is_not_invented(respond, published):
    respond(category("VODStudio", [media(1, firstPublished=published)]))
    assert videos.fetch_section("E", "VODStudio")[0].published == 0


def test_an_empty_section_differs_from_a_missing_or_unreadable_one(respond):
    respond(category("VODStudio"))
    assert videos.fetch_section("E", "VODStudio") == ()
    for payload in ({}, category("Other", [media(1)]), category("VODStudio", [media(1, files=[])])):
        respond(payload)
        with pytest.raises(ValueError):
            videos.fetch_section("E", "VODStudio")


def test_index_keeps_published_order_and_rejects_a_language_without_videos(respond):
    children = [("VODStudio", "Studio"), ("VODStudio", "Again"), ("bad/key", "Bad"), ("VODFamily", "Family")]
    respond(category("VideoOnDemand", children=children))
    assert videos.fetch_sections("E") == (
        VideoSection("VODStudio", "Studio"),
        VideoSection("VODFamily", "Family"),
    )
    respond(category("VideoOnDemand"))
    with pytest.raises(ValueError):
        videos.fetch_sections("E")


@pytest.mark.parametrize("identity", [("../E", "VODStudio"), ("E", "VOD/Studio"), ("", "VODStudio")])
def test_identifiers_cannot_change_the_requested_resource(respond, identity):
    requests = respond({})
    with pytest.raises(ValueError):
        videos.fetch_section(*identity)
    assert not requests


def test_transport_accepts_plain_replies_and_rejects_damaged_or_oversized_ones(respond, monkeypatch):
    respond({"a": 1}, encode=lambda raw: raw)
    assert transport.read_json("https://b.jw-cdn.org/x") == {"a": 1}
    respond({"a": "text" * 50}, encode=lambda raw: gzip.compress(raw)[:-12])
    with pytest.raises(OSError):
        transport.read_json("https://b.jw-cdn.org/x")
    respond({"a": 1}, encode=lambda raw: b"\x1f\x8b" + raw)
    with pytest.raises(OSError):
        transport.read_json("https://b.jw-cdn.org/x")
    # Small on the wire, too large once expanded.
    monkeypatch.setattr(transport, "_MAX_JSON_BYTES", 4096)
    respond({"a": "0" * 5000})
    with pytest.raises(ValueError):
        transport.read_json("https://b.jw-cdn.org/x")


class CappedProvider:
    """Stops at 700 distinct videos per reply without saying so, and omits subcategories left empty."""

    def __init__(self, groups: dict[str, list[dict]]):
        self.groups = groups
        self.broken: dict[str, Exception | None] = {}
        self.requested: list[str] = []

    def __call__(self, url: str) -> dict:
        path, _, query = url.partition("?")
        key = path.rsplit("/", 1)[1]
        if key != "VODEvents":
            self.requested.append(key)
            if key in self.broken:
                if (error := self.broken[key]) is None:
                    return {}
                raise error
            return {"category": {"key": key, "media": self.groups[key]}}
        if "mediaLimit=0" in query:
            return {"category": {"key": key, "subcategories": [{"key": name} for name in self.groups]}}
        seen: set[str] = set()
        listed = []
        for name, items in self.groups.items():
            kept = []
            for item in items:
                if item["naturalKey"] in seen or len(seen) < 700:
                    seen.add(item["naturalKey"])
                    kept.append(item)
            if kept:
                listed.append({"key": name, "media": kept})
        return {"category": {"key": key, "subcategories": listed}}


@pytest.fixture
def capped(monkeypatch):
    items = [media(n) for n in range(900)]
    provider = CappedProvider(
        {
            "Whole": items[:650],
            "Cut": items[650:760],
            "Repeats": [*items[:5], *items[760:800]],
            "Omitted": items[800:],
        }
    )
    monkeypatch.setattr(videos, "read_json", provider)
    return provider


def test_a_reply_cut_by_the_provider_is_completed_from_its_subcategories(capped):
    found = videos.fetch_section("E", "VODEvents")
    assert {video.key for video in found} == {f"pub-demo_E_{n}_VIDEO" for n in range(900)}
    assert len(found) == 900
    assert sorted(capped.requested) == ["Cut", "Omitted", "Repeats"]


def test_a_section_below_the_limit_needs_one_request(capped):
    capped.groups = {"Whole": capped.groups["Whole"][:400]}
    assert len(videos.fetch_section("E", "VODEvents")) == 400
    assert not capped.requested


def test_a_withdrawn_subcategory_keeps_the_rest_but_a_network_failure_does_not(capped):
    capped.broken["Cut"] = None
    assert len(videos.fetch_section("E", "VODEvents")) == 840  # The cut reply already had 50 of its videos
    capped.broken["Cut"] = OSError("offline")
    with pytest.raises(OSError):
        videos.fetch_section("E", "VODEvents")


def test_cancellation_stops_completing_a_section(capped):
    stop = Event()
    stop.set()
    videos.fetch_section("E", "VODEvents", stop)
    assert not capped.requested


def test_cut_subcategory_follows_offsets_before_filtering_and_deduplicating(capped, monkeypatch):
    items = [media(i) for i in range(725)]
    items[505] = media(505, files=[])
    items.insert(710, media(709))
    capped.groups = {"Cut": items}
    offsets = []

    def read(url):
        if "/Cut?" not in url:
            return capped(url)
        offset = int(parse_qs(urlsplit(url).query).get("offset", ["0"])[0])
        offsets.append(offset)
        return {
            "category": {"key": "Cut", "media": items[offset : offset + 300]},
            "pagination": {"totalCount": len(items), "offset": offset, "limit": 300},
        }

    monkeypatch.setattr(videos, "read_json", read)
    found = videos.fetch_section("E", "VODEvents")
    assert [item.key for item in found] == [f"pub-demo_E_{i}_VIDEO" for i in range(725) if i != 505]
    assert offsets == [0, 300, 600]


@pytest.mark.parametrize(
    "continuation",
    [
        {},
        {"category": {"media": [media(2)]}},
        {"category": {"media": []}, "pagination": {"totalCount": 2, "offset": 1}},
        {"category": {"media": [media(1)]}, "pagination": {"totalCount": 2, "offset": 0}},
        {"category": {"media": [media(2)]}, "pagination": {"totalCount": 3, "offset": 1}},
    ],
)
def test_inconsistent_pages_cannot_publish_a_partial_section(monkeypatch, continuation):
    pages = iter(
        [
            {"category": {"media": [media(1)]}, "pagination": {"totalCount": 2, "offset": 0}},
            continuation,
        ]
    )
    monkeypatch.setattr(videos, "read_json", lambda url: next(pages))
    with pytest.raises(ValueError):
        videos.fetch_section("E", "VODStudio")


def test_cancellation_prevents_next_page(monkeypatch):
    stop = Event()

    def read(url):
        assert not stop.is_set()
        stop.set()
        return {"category": {"media": [media(1)]}, "pagination": {"totalCount": 2, "offset": 0}}

    monkeypatch.setattr(videos, "read_json", read)
    videos.fetch_section("E", "VODStudio", stop)


def test_malformed_subcategory_is_not_treated_as_withdrawn(capped):
    capped.broken["Cut"] = ValueError("Invalid JSON")
    with pytest.raises(ValueError):
        videos.fetch_section("E", "VODEvents")


def test_missing_page_of_a_recovered_subcategory_aborts_the_section(capped, monkeypatch):
    def read(url):
        if "/Cut?" not in url:
            return capped(url)
        if "offset=" in url:
            return {}
        return {
            "category": {"key": "Cut", "media": capped.groups["Cut"][:50]},
            "pagination": {"totalCount": len(capped.groups["Cut"]), "offset": 0},
        }

    monkeypatch.setattr(videos, "read_json", read)
    with pytest.raises(ValueError):
        videos.fetch_section("E", "VODEvents")
