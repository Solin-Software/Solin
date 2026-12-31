"""Untrusted page messages must describe validated media targets."""

import json

import pytest

from solin.features.browser.document import parse_targets


def offer(**changes: object) -> str:
    payload = {"url": "https://example.org/x", "kind": "image", "title": ""}
    return json.dumps({"type": "solin.media.hover", "items": [{**payload, **changes}], "x": 1, "y": 0})


@pytest.mark.parametrize("kind", ["image", "video"])
def test_offer_keeps_signed_urls_and_plain_text(kind):
    url = "https://example.org:8443/a%20b?token=a%2Fb%3D&size=2"
    result = parse_targets(offer(kind=kind, url=url, title="  Ação 🎵  "))
    assert result["items"] == [{"url": url, "title": "Ação 🎵", "kind": kind}]


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "file:///local.jpg",
        "data:image/png;base64,AAAA",
        "blob:https://example.org/id",
        "//example.org/path",
        "https:///path",
        "https://someone:secret@example.org/",
        "https://example.org:99999",
        "https://[invalid",
        "https://example.org\\@other.org",
        "https://example.org/a\r\nx",
        "https://example.org/\ud800",
        "https://example.org/\u202ejpg.exe",
    ],
)
def test_rejects_non_remote_and_ambiguous_inputs(url):
    assert parse_targets(offer(url=url)) == {}


@pytest.mark.parametrize(
    "message",
    [
        "",
        "{",
        "[]",
        "null",
        "[" * 1500 + "]" * 1500,
        offer(url="https://example.org/" + "x" * 20000),
        offer(type="projectImage"),
        offer(type="saveMedia"),
        offer(action="play"),
        offer(kind="audio"),
        offer(kind="image", url="https://example.org/clip.mp4"),
        offer(kind="video", url="https://example.org/document.pdf"),
        offer(url="https://example.org/logo.svg"),
        offer(url="https://example.org/%3Cimg%20src=x%3E.jpg"),
        offer(kind=["video"]),
        offer(url={}),
        offer(title=123),
        offer(title="<img src='https://example.org/track'>"),
        offer(title="photo\u202egnp"),
        offer(title="x" * 300),
    ],
)
def test_rejects_commands_and_malformed_or_oversized_messages(message):
    assert parse_targets(message) == {}


@pytest.mark.parametrize(
    "changes",
    [{"type": "project"}, {"action": "play"}, {"x": -1}, {"y": float("nan")}, {"y": True}, {"items": []}],
)
def test_invalid_targets_cannot_expose_actions(changes):
    assert not parse_targets(json.dumps({**json.loads(offer()), **changes}))
