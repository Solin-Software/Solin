"""Worker resolution with deterministic publication replies."""

from dataclasses import replace
from urllib.parse import parse_qs, urlsplit

import pytest

from solin.core.jw import bible, publication_links
from solin.features.ingest.resolve import resolve
from solin.features.media_tree.details import MediaDetails
from solin.features.media_tree.domain import Node, Tree
from solin.features.playlists.mapping import media

_BASE = "https://b.jw-cdn.org/"
_PENDING = Node(
    "id",
    "media",
    "Edited label",
    "section",
    path="pending:id",
    media_type="video",
    details=MediaDetails(
        key_symbol="mwb",
        track=3,
        issue_tag=20260500,
        meps_language=5,
        start_trim_ticks=1_500_001,
        end_trim_ticks=2_000_000,
    ),
)


def test_pending_uses_language_track_and_height_without_replacing_edits(monkeypatch):
    def response(url):
        params = parse_qs(urlsplit(url).query)
        assert params["pub"] == ["mwb"] and params["track"] == ["3"]
        assert params["issue"] == ["20260500"] and params["langwritten"] == ["T"]
        return {
            "files": {
                "T": {
                    "MP4": [
                        dict(
                            track=track,
                            label=f"{height}p",
                            title="Official",
                            duration=7.5,
                            trackImage=_BASE + "art.jpg",
                            file=dict(url=_BASE + f"{track}-{height}.mp4"),
                        )
                        for track, height in [(1, 480), (3, 720), (3, 360)]
                    ]
                }
            }
        }

    monkeypatch.setattr(publication_links, "read_json", response)
    result = resolve(_PENDING, 480)
    assert result == replace(
        _PENDING,
        path=_BASE + "3-360.mp4",
        duration=7500,
        artwork=_BASE + "art.jpg",
        details=replace(_PENDING.details, base_duration_ticks=75_000_000),
    )
    assert _PENDING.pending


def test_only_provisional_titles_are_replaced_when_a_link_becomes_available(monkeypatch):
    item = dict(type="video", title="Temporary", key_symbol="mwbv", language="T", track=1)
    pending = media(dict(item, title_pending=True))
    restored = replace(pending, details=MediaDetails.from_item(pending.details.record()))
    (renamed,) = Tree((restored,)).edit(restored.id, "User title", "")
    monkeypatch.setattr(
        publication_links,
        "resolve_publication_media_link",
        lambda *args, **kwargs: publication_links.PubMediaFile(_BASE + "ok.mp4", title="Published"),
    )
    assert resolve(restored, 720).title == "Published"
    assert resolve(renamed, 720).title == renamed.title
    assert resolve(media(item), 720).title == item["title"]


def test_audio_document_keeps_authored_timebase_and_artwork(monkeypatch):
    node = replace(
        _PENDING,
        media_type="audio",
        artwork=_BASE + "old.jpg",
        duration=9000,
        details=MediaDetails(doc_id=12345678, language="S", base_duration_ticks=90_000_001),
    )

    def response(url):
        params = parse_qs(urlsplit(url).query)
        assert params["docid"] == ["12345678"] and params["langwritten"] == ["S"]
        assert params["fileformat"] == ["mp3,m4a"]
        return {
            "files": {
                "S": {
                    "MP3": [
                        dict(duration=11, trackImage=_BASE + "new.jpg", file=dict(url=_BASE + "sound.mp3"))
                    ]
                }
            }
        }

    monkeypatch.setattr(publication_links, "read_json", response)
    assert resolve(node, 720) == replace(node, path=_BASE + "sound.mp3")


@pytest.mark.parametrize("failure", [OSError("offline"), ValueError("invalid reply"), None])
def test_pending_survives_failures_and_can_be_retried(monkeypatch, failure):
    def failed(*args, **kwargs):
        if failure:
            raise failure
        return None

    monkeypatch.setattr(publication_links, "resolve_publication_media_link", failed)
    assert resolve(_PENDING, 720) is _PENDING
    monkeypatch.setattr(
        publication_links,
        "resolve_publication_media_link",
        lambda *args, **kwargs: publication_links.PubMediaFile(_BASE + "ok.mp4"),
    )
    assert resolve(_PENDING, 720).remote


@pytest.mark.parametrize(
    "node",
    [
        replace(_PENDING, path=_BASE + "ready.mp4"),
        replace(_PENDING, path="local.mp4"),
        replace(_PENDING, media_type="image"),
        replace(_PENDING, details=MediaDetails()),
        replace(_PENDING, details=MediaDetails(doc_id=1, meps_language=99999)),
    ],
)
def test_ineligible_nodes_do_not_fetch(monkeypatch, node):
    monkeypatch.setattr(publication_links, "read_json", lambda url: pytest.fail(url))
    assert resolve(node, 720) is node


def test_chapter_without_incoming_duration_requires_a_known_recording_for_cuts(monkeypatch):
    link = publication_links.PubMediaFile(_BASE + "chapter.mp3", checksum="a" * 32)
    monkeypatch.setattr(bible, "resolve", lambda *_: link)
    chapter = MediaDetails(key_symbol="nwt", track=3, book_number=43, language="T")
    cut = chapter.cut(10_000_000, 5_000_000, 600_000_001)
    pending = replace(_PENDING, media_type="audio", details=cut)
    assert resolve(pending, 720) is pending

    known = replace(cut, checksum=link.checksum)
    resolved = resolve(replace(pending, details=known), 720)
    assert resolved.path == link.url and resolved.details == replace(known, source_url=link.url)
    assert resolve(replace(pending, details=chapter), 720).remote

    link = replace(link, duration_ticks=600_000_000)
    assert resolve(pending, 720) == resolved


def test_pending_chapter_uses_only_the_exact_recording(monkeypatch):
    monkeypatch.setattr(publication_links, "resolve_publication_media_link", lambda *a, **kw: pytest.fail())
    details = MediaDetails(
        10_000_001,
        5_000_000,
        60_000_000,
        "nwt",
        3,
        language="T",
        book_number=43,
        requested_verses=((16, 18),),
    )
    node = replace(_PENDING, media_type="audio", details=details)
    calls = []
    link = publication_links.PubMediaFile(_BASE + "chapter.mp3", checksum="a" * 32, duration_ticks=60_000_000)

    def chapter(language, book, number):
        calls.append((language, book, number))
        return link

    monkeypatch.setattr(bible, "resolve", chapter)
    for invalid in (replace(details, book_number=0), replace(details, track=0)):
        assert resolve(replace(node, details=invalid), 720).pending
    assert resolve(replace(node, media_type="video"), 720).pending
    assert calls == []
    resolved = resolve(node, 720)
    assert calls == [("T", 43, 3)]
    assert resolved.path == link.url and resolved.title == node.title
    assert resolved.details == replace(details, checksum=link.checksum, source_url=link.url)
    # A JWL cut with no digest must not silently move to a different timebase.
    changed = replace(node, details=replace(details, base_duration_ticks=70_000_000))
    assert resolve(changed, 720) is changed
    missing_base = replace(node, details=replace(details, base_duration_ticks=0))
    assert resolve(missing_base, 720) is missing_base
    verified = replace(missing_base, details=replace(missing_base.details, checksum=link.checksum))
    assert resolve(verified, 720).details.base_duration_ticks == link.duration_ticks
    too_short = replace(verified, details=replace(verified.details, end_trim_ticks=49_500_000))
    assert resolve(too_short, 720) is too_short
    for checksum in ("b" * 32, ""):
        monkeypatch.setattr(
            bible, "resolve", lambda *_args, checksum=checksum: replace(link, checksum=checksum)
        )
        pending = replace(resolved, path=node.path)
        assert resolve(pending, 720) is pending
