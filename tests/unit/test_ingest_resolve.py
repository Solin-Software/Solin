"""Worker resolution with deterministic publication replies."""

from dataclasses import replace
from urllib.parse import parse_qs, urlsplit

import pytest

from solin.core.jw import publication_links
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
