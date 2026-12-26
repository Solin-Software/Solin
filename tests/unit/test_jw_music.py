"""Exercise JW music normalization through the bounded transport without live network access."""

import json
from io import BytesIO
from urllib.parse import parse_qs, urlsplit

import pytest

from solin.core.jw import transport
from solin.core.jw.music import MusicKey, MusicVariant, fetch_music

CDN = "https://cfp2.jw-cdn.org/"
SONGS = MusicKey("T", "songs", True)
CLIPS = MusicKey("T", "clips", False)


def _respond(monkeypatch, payload):
    requests = []

    def open_resource(url, **_):
        requests.append(urlsplit(url))
        return BytesIO(json.dumps(payload).encode())

    monkeypatch.setattr(transport, "open_resource", open_resource)
    return requests


def _row(track, title, label="720p", **fields):
    return {
        "track": track,
        "title": title,
        "label": label,
        "subtitled": False,
        "file": {"url": f"{CDN}{track}-{label}.mp4", "checksum": f"hash-{label}"},
        **fields,
    }


def test_songs_merge_quality_runs_by_track_and_retain_only_playable_editions(monkeypatch):
    rows = [
        _row(2, "2． Second", "720p", trackImage={"url": CDN + "cover.jpg"}),
        _row(1, "1. First", "480p"),
        _row(2, "2. Second", "240p", frameHeight=180, duration=140.759002),
        _row(2, "2. Duplicate", "240p", file={"url": CDN + "duplicate"}),
        _row(502, "2. Described"),
        _row(3, "3. Captioned", subtitled=True),
        _row(4, "4. Archive", mimetype="application/zip"),
        _row(5, "5. Unusable", "unknown"),
        _row(6, "6. Invalid host", file={"url": "https://jw.org.example/file"}),
        _row(7, "7. Insecure", file={"url": "http://jw.org/file"}),
        _row(8, "8. Invalid", file=[]),
        _row(9, "9. "),
        _row(10, "Wrong title"),
        _row(11, "11. \ud800"),
        _row(True, "1. Wrong track"),
        _row([], "2. Bad track"),
        None,
    ]
    calls = _respond(monkeypatch, {"pubName": " Songs ", "files": {"T": {"MP4": rows}}})
    result = fetch_music(SONGS)
    assert result.key == SONGS and result.title == "Songs"
    assert [track.number for track in result.tracks] == [1, 2]
    first, second = result.tracks
    assert first.title == "First" and first.variants[0].height == 480
    assert second.key == "pub-sjjm_T_2_VIDEO" and second.title == "Second"
    assert second.thumbnail_url == CDN + "cover.jpg" and second.duration_ms == 140759
    assert second.variants == (
        MusicVariant(240, CDN + "2-240p.mp4", "hash-240p"),
        MusicVariant(720, CDN + "2-720p.mp4", "hash-720p"),
    )
    assert len(calls) == 1
    assert parse_qs(calls[0].query)["pub"] == ["sjjm"]


def test_mp3_uses_first_valid_file_and_handles_localized_numbers(monkeypatch):
    file = {"url": CDN + "song.mp3", "duration": 13.125}
    rows = [
        _row(29, "29. Invalid", file={}),
        _row("29", "\u200f٢٩ Song", "0p", duration=True, file=file, trackImage="https://invalid.example/img"),
        _row(29, "29. Copy", file={"url": CDN + "other.mp3"}),
        _row(529, "29. Description"),
    ]
    calls = _respond(monkeypatch, {"files": {"A": {"MP3": rows}}})
    (track,) = fetch_music(MusicKey("A", "songs", False)).tracks
    assert track.key == "pub-sjjm_A_29_AUDIO" and track.number == 29
    assert track.title == "Song" and track.duration_ms == 13125 and not track.thumbnail_url
    assert track.variants == (MusicVariant(0, file["url"]),)
    params = parse_qs(calls[0].query)
    assert params["langwritten"] == ["A"] and params["fileformat"] == ["MP3"]


def test_signed_songs_use_signed_publication_and_skip_intro(monkeypatch):
    rows = [_row(0, "Introduction"), _row(1, "1. Song", trackImage=CDN + "cover.jpg", duration="inf")]
    calls = _respond(monkeypatch, {"files": {"ASL": {"MP4": rows}}})
    (track,) = fetch_music(MusicKey("ASL", "songs", True, True)).tracks
    assert track.key == "pub-sjj_ASL_1_VIDEO" and track.duration_ms == 0
    assert track.thumbnail_url == CDN + "cover.jpg"
    assert parse_qs(calls[0].query)["pub"] == ["sjj"]


def test_signed_clips_reverse_release_order_after_grouping_by_identity(monkeypatch):
    rows = [
        _row(4, "Same", "240p"),
        _row(9, "Same", "240p"),
        _row(9, "Same", "480p"),
        _row(4, "Same"),
        _row(9, "Same"),
    ]
    calls = _respond(monkeypatch, {"files": {"ASL": {"MP4": rows}}})
    result = fetch_music(MusicKey("ASL", "clips", True, True))
    assert [track.key for track in result.tracks] == ["pub-osg_ASL_9_VIDEO", "pub-osg_ASL_4_VIDEO"]
    newer, older = result.tracks
    assert newer.number is older.number is None
    assert [v.height for v in newer.variants] == [240, 480, 720]
    assert [v.height for v in older.variants] == [240, 720]
    assert parse_qs(calls[0].query)["pub"] == ["osg"]


def test_original_audio_keeps_mediator_order_and_skips_bad_files_and_duplicates(monkeypatch):
    audio = {"progressiveDownloadURL": CDN + "original.mp3", "checksum": "digest", "subtitled": False}
    clip = {
        "naturalKey": "pub-osg_T_3_AUDIO",
        "title": " Original ",
        "duration": 251.884,
        "images": {"wss": {"sm": CDN + "small.jpg"}},
        "files": [
            None,
            dict(audio, subtitled=True),
            dict(audio, mimetype="video/mp4"),
            dict(audio, progressiveDownloadURL="https://invalid.example/song"),
            audio,
        ],
    }
    media = [
        dict(clip, files=None),
        dict(clip, naturalKey="pub-osg_E_4_AUDIO"),
        dict(clip, naturalKey="pub-osg_T_5_AUDIO", files=[dict(audio, subtitled=True)]),
        clip,
        dict(clip, title="Duplicate"),
        dict(
            clip, naturalKey="pub-osg_T_12_AUDIO", files=[dict(audio, progressiveDownloadURL=CDN + "12.mp3")]
        ),
    ]
    calls = _respond(monkeypatch, {"category": {"name": "Originals", "media": media}})
    result = fetch_music(CLIPS)
    assert calls[0].path.endswith("/categories/T/AudioOriginalSongs")
    assert result.title == "Originals"
    assert [track.key for track in result.tracks] == ["pub-osg_T_3_AUDIO", "pub-osg_T_12_AUDIO"]
    first = result.tracks[0]
    assert first.number is None and first.title == "Original" and first.duration_ms == 251884
    assert first.thumbnail_url == CDN + "small.jpg"
    assert first.variants == (MusicVariant(0, CDN + "original.mp3", "digest"),)


@pytest.mark.parametrize(
    "key, payload",
    [
        (SONGS, {}),
        (SONGS, {"files": {"T": None}}),
        (SONGS, {"files": {"T": {"MP4": []}}}),
        (SONGS, {"files": {"E": {"MP4": [_row(1, "1. Other language")]}}}),
        (SONGS, {"pub": "sjj", "files": {"T": {"MP4": [_row(1, "1. Wrong edition")]}}}),
        (CLIPS, {"category": []}),
        (CLIPS, {"category": {"media": {}}}),
        (CLIPS, {"category": {"media": [{"title": "No identity", "files": [None]}]}}),
    ],
)
def test_unusable_catalog_cannot_replace_a_saved_edition(monkeypatch, key, payload):
    _respond(monkeypatch, payload)
    with pytest.raises(ValueError):
        fetch_music(key)


@pytest.mark.parametrize("key", [SONGS, CLIPS])
def test_network_failure_propagates_without_implicit_language_fallback(monkeypatch, key):
    def offline(url, **_):
        raise OSError("offline")

    monkeypatch.setattr(transport, "open_resource", offline)
    with pytest.raises(OSError):
        fetch_music(key)


@pytest.mark.parametrize(
    "args",
    [
        ("", "songs", True),
        ("E/../T", "clips", False),
        ("E&pub=osg", "songs", False),
        ("E", "other", True),
        ("ASL", "songs", False, True),
        ("ASL", "clips", False, True),
        ("T", "clips", True),
        ("T", "songs", "false"),
    ],
)
def test_invalid_collection_identity(args):
    with pytest.raises(ValueError):
        MusicKey(*args)
