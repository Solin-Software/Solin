"""Read the localized WOL week and workbook snippet without a Qt dependency."""

import json
import re
from dataclasses import replace
from html.parser import HTMLParser
from threading import Event

from .application import DetectedMeetingPart
from .models import PartKind, Section

_DOCUMENT = re.compile(r"/[^/]+/wol/d/[^/]+/[^/]+/[0-9]+")
_SECTIONS = {
    "dc-icon--gem": (Section.OPENING_COMMENTS, Section.TREASURES),
    "dc-icon--wheat": (Section.TREASURES, Section.MINISTRY),
    "dc-icon--sheep": (Section.MINISTRY, Section.LIVING),
}
_CHUNK_SIZE = 16_384
_NUMBERED = re.compile(r"^(\d+)\s*[.．-]\s*(\S.*)$")
_DURATION = re.compile(r"[(（]\s*(\d{1,3})([^\d()（）]{1,30})[)）]")
_BIDI_MARKS = str.maketrans(
    "", "", "\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
)


def _read(parser: HTMLParser, html: str, stop: Event) -> bool:
    try:
        for offset in range(0, len(html), _CHUNK_SIZE):
            if stop.is_set():
                return False
            parser.feed(html[offset : offset + _CHUNK_SIZE])
        parser.close()
    except ValueError:
        return False
    return not stop.is_set()


class _WeeklyLinks(HTMLParser):
    def __init__(self, api_code: str) -> None:
        super().__init__()
        self.locale = f"ml-{api_code}"
        self.paths: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "a":
            return
        attributes = dict(attrs)
        classes = (attributes.get("class") or "").split()
        path = attributes.get("href") or ""
        if (
            "docClass-106" in classes
            and self.locale in classes
            and any(re.fullmatch(r"pub-mwb(?:[0-9]{2})?", item) for item in classes)
            and _DOCUMENT.fullmatch(path)
        ):
            self.paths.add(path)


def document_path(payload: bytes, api_code: str, stop: Event) -> str | None:
    """Duplicate links are common, but never guess between two publications."""
    parser = _WeeklyLinks(api_code)
    try:
        html = payload.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if _read(parser, html, stop) and len(parser.paths) == 1:
        return next(iter(parser.paths))
    return None


def _duration(match: re.Match[str] | None) -> tuple[int, str] | None:
    if not match:
        return None
    minutes = int(match[1])
    unit = match[2].strip().casefold().rstrip(". ")
    return (minutes * 60, unit) if 0 < minutes <= 180 and unit else None


class _Workbook(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.section = Section.OPENING_COMMENTS
        self.parts: list[DetectedMeetingPart] = []
        self.durations: dict[int, tuple[int, str]] = {}
        self.units: set[str] = set()
        self.capture = ""
        self.text: list[str] = []
        self.framing = False
        self.pending_duration = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.capture:
            return
        if tag == "p" and self.pending_duration:
            self.capture = tag
            self.pending_duration = False
        elif tag in ("div", "h3"):
            classes = (dict(attrs).get("class") or "").split()
            if tag == "h3":
                self.capture = tag
                self.framing = "du-borderStyle-top--solid" in classes
                self.pending_duration = False
            else:
                for icon, (previous, section) in _SECTIONS.items():
                    if icon not in classes:
                        continue
                    if not self.parts or self.section != previous or self.parts[-1].section != previous:
                        raise ValueError("Ambiguous workbook section")
                    self.section = section
                    self.pending_duration = False

    def handle_data(self, data: str) -> None:
        if self.capture:
            self.text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag != self.capture:
            return
        self.capture = ""
        text = " ".join("".join(self.text).translate(_BIDI_MARKS).split())
        self.text.clear()
        if tag == "p":
            if duration := _duration(_DURATION.match(text)):
                self.durations[len(self.parts) - 1] = duration
            return

        numbered = _NUMBERED.match(text)
        if numbered and self.section != Section.OPENING_COMMENTS:
            # The opening comments occupy index zero.
            if self.section == Section.CONCLUDING_COMMENTS or int(numbered[1]) != len(self.parts):
                raise ValueError("Nonconsecutive assignment numbers")
            self.parts.append(DetectedMeetingPart(self.section, PartKind.STANDARD, None, numbered[2]))
            self.pending_duration = True
        elif self.framing:
            if self.section == Section.OPENING_COMMENTS:
                if self.parts:
                    raise ValueError("Duplicate opening comments")
                self._comments(text.rsplit("|", 1)[-1])
            elif self.section == Section.LIVING and self.parts[-1].section == Section.LIVING:
                self.section = Section.CONCLUDING_COMMENTS
                self._comments(text.split("|", 1)[0])

    def _comments(self, text: str) -> None:
        duration = _duration(_DURATION.search(text))
        if duration:
            self.units.add(duration[1])
        title = _DURATION.sub("", text).strip()
        if not title:
            raise ValueError("Missing comment title")
        self.parts.append(
            DetectedMeetingPart(self.section, PartKind.STANDARD, duration[0] if duration else None, title)
        )

    def result(self) -> tuple[DetectedMeetingPart, ...]:
        if self.section != Section.CONCLUDING_COMMENTS:
            return ()
        # Infer the localized minute unit from the two comment headings, not lesson references.
        for index, (seconds, unit) in self.durations.items():
            if any(unit == u or unit == u + "s" or u == unit + "s" for u in self.units):
                self.parts[index] = replace(self.parts[index], duration_seconds=seconds)
        living = [part for part in self.parts if part.section == Section.LIVING]
        if (
            len(living) < 2
            or living[-1].duration_seconds != 1800
            or any(part.duration_seconds == 1800 for part in living[:-1])
        ):
            return ()
        self.parts[-2] = replace(living[-1], kind=PartKind.CBS)
        return tuple(self.parts)


def parse_document(payload: bytes, path: str, stop: Event) -> tuple[DetectedMeetingPart, ...]:
    """Only accept the exact document selected from the requested week."""
    try:
        data = json.loads(payload.decode("utf-8"))
    except (ValueError, RecursionError):
        return ()
    if not isinstance(data, dict) or data.get("exists") is not True or data.get("url") != path:
        return ()
    html = data.get("content")
    parser = _Workbook()
    if not isinstance(html, str) or not _read(parser, html, stop):
        return ()
    return parser.result()
