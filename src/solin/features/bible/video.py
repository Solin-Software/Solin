"""Frozen text and recording boundaries for an offline Bible video export."""

from dataclasses import dataclass
from hashlib import md5
from itertools import pairwise
from pathlib import Path
from threading import Event

from PySide6.QtCore import QSize

from solin.core.jw.archive import check
from solin.core.media.extraction.process import VideoPage, VideoProfile, encode_video

from .domain import Chapter, Marker
from .epub_text import Verse
from .projection.layout import Style, paginate_video
from .selection import VideoSelection

# Application policy for Bible exports. Independent of live projection and recording.
VIDEO_PROFILE = VideoProfile(height=720, fps=5, crf=16, preset="fast", audio_kbps_per_channel=80)


@dataclass(frozen=True, slots=True)
class Passage:
    verses: tuple[Verse, ...]
    markers: tuple[Marker, ...]


@dataclass(frozen=True, slots=True)
class VideoRequest:
    chapter: Chapter
    style: Style
    reference: str
    passages: tuple[Passage, ...]

    @classmethod
    def capture(cls, selection: VideoSelection, style: Style) -> "VideoRequest":
        chapter, text, runs = selection.chapter, selection.text, selection.runs
        if not text or not runs:
            raise ValueError("Missing timed passage")
        passages = []
        for run in runs:
            verses = tuple(Verse(m.verse, tuple(text[m.verse].split("\n"))) for m in run)
            passages.append(Passage(verses, run))
        return cls(chapter, style, selection.coverage, tuple(passages))


def _recording(chapter: Chapter, audio: Path, target: Path, stop: Event) -> None:
    """Pin one revision. A later download can replace the cache entry at the same URL."""
    digest = md5(usedforsecurity=False)
    with audio.open("rb") as source, target.open("xb") as output:
        while chunk := source.read(1024 * 1024):
            check(stop.is_set)
            digest.update(chunk)
            output.write(chunk)
    if chapter.checksum and digest.hexdigest() != chapter.checksum.lower():
        raise ValueError("Chapter recording changed before export")


def render(request: VideoRequest, audio: Path, stage: Path, stop: Event) -> tuple[Path, int]:
    """Start a fresh page at each gap and encode the entire selection in one pass."""
    check(stop.is_set)
    source = stage / "chapter.mp3"
    _recording(request.chapter, audio, source, stop)
    profile = VIDEO_PROFILE
    size = QSize(profile.width, profile.height)
    frames: list[VideoPage] = []
    for passage in request.passages:
        pages = paginate_video(passage.verses, request.reference, request.style, size, stop.is_set)
        starts = {marker.verse: marker.start_ms for marker in passage.markers}
        boundaries = [starts[pages.first_verse(i)] for i in range(pages.count)]
        boundaries.append(passage.markers[-1].end_ms)
        for index, (start, end) in enumerate(pairwise(boundaries)):
            check(stop.is_set)
            path = stage / f"{len(frames)}.png"
            if not pages.render(index).save(str(path)):
                raise OSError("Could not save video page")
            frames.append(VideoPage(start, end, path))
    check(stop.is_set)
    output = stage / "selection.mp4"
    duration = encode_video(source, output, tuple(frames), profile, stop.is_set)
    return output, duration
