"""Immutable JW music catalogs for a single publication language and media format."""

import re
from dataclasses import dataclass, field
from typing import Literal

from . import payload
from .publication_links import catalog
from .quality import label_height
from .transport import read_json

SONG_SYMBOLS = frozenset({"sjj", "sjjm"})


@dataclass(frozen=True, slots=True)
class MusicKey:
    language: str
    kind: Literal["songs", "clips"]
    video: bool
    is_sign_language: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.language, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", self.language):
            raise ValueError("Invalid JW music language")
        if self.kind not in ("songs", "clips"):
            raise ValueError("Unknown JW music collection")
        if not isinstance(self.video, bool) or not isinstance(self.is_sign_language, bool):
            raise ValueError("Invalid JW music format flags")
        if self.is_sign_language and not self.video:
            raise ValueError("Signed music requires video")
        if self.kind == "clips" and self.video != self.is_sign_language:
            raise ValueError("Spoken original songs require audio")


@dataclass(frozen=True, slots=True)
class MusicVariant:
    """Advertised resolution in pixels, or zero for audio."""

    height: int
    url: str
    checksum: str = ""


@dataclass(frozen=True, slots=True)
class MusicTrack:
    """JW natural key and display metadata, with variants in ascending height order."""

    key: str
    title: str
    duration_ms: int
    number: int | None
    thumbnail_url: str
    variants: tuple[MusicVariant, ...]


@dataclass(frozen=True, slots=True)
class MusicCollection:
    """Numbered songs in ascending order or original songs newest first."""

    key: MusicKey
    title: str
    tracks: tuple[MusicTrack, ...]


def fetch_music(key: MusicKey) -> MusicCollection:
    """Fetch one language on a worker. Never replace a usable catalog with an empty result."""
    if key.kind == "clips" and not key.video:
        data = read_json(
            f"https://b.jw-cdn.org/apis/mediator/v1/categories/{key.language}/AudioOriginalSongs"
            "?detailed=1&clientType=www"
        )
        category = data.get("category")
        if (
            not isinstance(category, dict)
            or category.get("key", "AudioOriginalSongs") != "AudioOriginalSongs"
        ):
            raise ValueError("Invalid JW original songs category")
        title = payload.text(category.get("name"))
        tracks = _audio_clips(key, category.get("media"))
    else:
        pub = "osg" if key.kind == "clips" else "sjj" if key.is_sign_language else "sjjm"
        fmt = "MP4" if key.video else "MP3"
        data = catalog(
            {
                "output": "json",
                "pub": pub,
                "fileformat": fmt,
                "alllangs": "0",
                "langwritten": key.language,
                "txtCMSLang": key.language,
            }
        )
        if data.get("pub", pub) != pub:
            raise ValueError("Unexpected JW music publication")
        title = payload.text(data.get("pubName"))
        files = data.get("files")
        language = files.get(key.language) if isinstance(files, dict) else None
        tracks = _publication_tracks(key, pub, language.get(fmt) if isinstance(language, dict) else None)
    if not tracks:
        raise ValueError("No playable JW music tracks")
    return MusicCollection(key, title, tracks)


def _audio_clips(key: MusicKey, media: object) -> tuple[MusicTrack, ...]:
    # The Mediator category is already in release order, independent of track numbers.
    tracks: dict[str, MusicTrack] = {}
    identity = re.compile(rf"pub-osg_{re.escape(key.language)}_[1-9][0-9]*_AUDIO")
    for item in payload.rows(media):
        name = payload.text(item.get("naturalKey"))
        title = payload.text(item.get("title"))
        if (
            not title
            or name in tracks
            or not identity.fullmatch(name)
            or item.get("type", "audio") != "audio"
        ):
            continue
        for file in payload.rows(item.get("files")):
            if file.get("subtitled") is not False or file.get("mimetype", "audio/mpeg") != "audio/mpeg":
                continue
            if url := payload.url(file.get("progressiveDownloadURL")):
                variant = MusicVariant(0, url, payload.text(file.get("checksum")))
                tracks[name] = MusicTrack(
                    name, title, payload.duration_ms(item, file), None, payload.thumbnail(item), (variant,)
                )
                break
    return tuple(tracks.values())


@dataclass(slots=True)
class _PublicationTrack:
    title: str
    duration_ms: int = 0
    thumbnail_url: str = ""
    variants: dict[int, MusicVariant] = field(default_factory=dict)


def numbered_title(number: int | None, title: str) -> str:
    return f"{number}. {title}" if number else title


def _song_title(title: str, track: int) -> str:
    # Described editions repeat the title number under a different publication track.
    match = re.match(r"[\u200e\u200f\u061c]*(\d{1,9})(?!\d)", title)
    if not match or int(match[1]) != track:
        return ""
    return title[match.end() :].lstrip(".． -\u200e\u200f").strip()


def _publication_variant(item: dict, file: dict, video: bool) -> MusicVariant | None:
    mime = "video/mp4" if video else "audio/mpeg"
    if item.get("mimetype", mime) != mime or not (url := payload.url(file.get("url"))):
        return None
    height = 0
    if video and not (height := label_height(payload.text(item.get("label")))):
        return None
    return MusicVariant(height, url, payload.text(file.get("checksum")))


def _publication_tracks(key: MusicKey, pub: str, rows: object) -> tuple[MusicTrack, ...]:
    songs = key.kind == "songs"
    grouped: dict[int, _PublicationTrack] = {}
    for item in payload.rows(rows):
        if item.get("pub", pub) != pub or item.get("subtitled", None if songs else False) is not False:
            continue
        track = item.get("track")
        if isinstance(track, str) and re.fullmatch(r"[0-9]{1,9}", track):
            track = int(track)
        if type(track) is not int or not 0 < track < 10**9:
            continue
        title = payload.text(item.get("title"))
        if songs:
            title = _song_title(title, track)
        file = item.get("file")
        if not title or not isinstance(file, dict):
            continue
        variant = _publication_variant(item, file, key.video)
        if variant is None:
            continue
        if track not in grouped:
            grouped[track] = _PublicationTrack(title)
        entry = grouped[track]
        entry.duration_ms = entry.duration_ms or payload.duration_ms(item, file)
        entry.thumbnail_url = entry.thumbnail_url or payload.thumbnail(item)
        entry.variants.setdefault(variant.height, variant)

    # osg is oldest first, with separate runs of tracks for each video height.
    order = sorted(grouped) if songs else reversed(grouped)
    media_type = "VIDEO" if key.video else "AUDIO"
    result = []
    for track in order:
        entry = grouped[track]
        result.append(
            MusicTrack(
                f"pub-{pub}_{key.language}_{track}_{media_type}",
                entry.title,
                entry.duration_ms,
                track if songs else None,
                entry.thumbnail_url,
                tuple(entry.variants[h] for h in sorted(entry.variants)),
            )
        )
    return tuple(result)
