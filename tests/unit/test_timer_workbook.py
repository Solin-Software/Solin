import json
from threading import Event

import pytest

from solin.features.timer.application import DetectedMeetingPart
from solin.features.timer.models import PartKind, Section
from solin.features.timer.workbook_parser import document_path, parse_document

_PATH = "/pt/wol/d/r5/lp-t/202026169"
_OPEN = '<h3 class="du-borderStyle-top--solid">Song | <b>Opening</b> (1 min.)</h3>'
_CLOSE = '<h3 class="du-borderStyle-top--solid">Closing (3 mins) | Song</h3>'
_HTML = f"""
{_OPEN}
<div class="dc-icon--gem"></div>
<h3><strong>1. A <em>nested</em>&nbsp;title</strong></h3><div><p>(10 min)</p></div>
<div class="dc-icon--wheat"></div>
<h3>2. First</h3><p>(2 lessons)</p><p>(4 min)</p>
<h3>3. Second</h3><p>(3 mins.) More text</p>
<div class="dc-icon--sheep"></div>
<h3 class="dc-icon--music">Song</h3>
<h3>4. Discussion</h3><p>(15 min)</p>
<h3>5. Study</h3><p>(30 min)</p>
{_CLOSE}
"""


def _parse(content: str) -> tuple[DetectedMeetingPart, ...]:
    data = {"exists": True, "url": _PATH, "content": content}
    return parse_document(json.dumps(data).encode(), _PATH, Event())


@pytest.mark.parametrize("publication", ["pub-mwb", "pub-mwb26"])
def test_only_one_distinct_workbook_for_the_requested_language(publication: str) -> None:
    link = f'<a class="{publication} docClass-106 ml-T" href="{_PATH}">link</a>'
    other = link.replace("169", "170")
    unrelated = other.replace("ml-T", "ml-E") + other.replace("106", "105") + other.replace("mwb", "w")
    assert document_path((link * 2 + unrelated).encode(), "T", Event()) == _PATH
    assert document_path(unrelated.encode(), "T", Event()) is None
    assert document_path((link + other).encode(), "T", Event()) is None
    assert document_path(link.replace(_PATH, "https://example.org" + _PATH).encode(), "T", Event()) is None


def test_titles_sections_and_optional_durations_follow_publication_order() -> None:
    parts = _parse(_HTML)
    assert [part.section for part in parts] == [
        Section.OPENING_COMMENTS,
        Section.TREASURES,
        Section.MINISTRY,
        Section.MINISTRY,
        Section.LIVING,
        Section.LIVING,
        Section.CONCLUDING_COMMENTS,
    ]
    assert [part.duration_seconds for part in parts] == [60, 600, None, 180, 900, 1800, 180]
    assert [part.title for part in parts] == [
        "Opening",
        "A nested title",
        "First",
        "Second",
        "Discussion",
        "Study",
        "Closing",
    ]
    assert [part.title for part in parts if part.kind is PartKind.CBS] == ["Study"]
    assert _parse(_HTML.replace("<p>(15 min)</p>", ""))[-3].duration_seconds is None


@pytest.mark.parametrize(
    ("number", "minutes"),
    [("5.", "（30分）"), ("5．", "（30分钟）"), ("٥-\u200f", "(\u200f٣٠\u00a0دق)")],
)
def test_localized_numerals_separators_and_duration_units(number: str, minutes: str) -> None:
    html = _HTML.replace("5.", number).replace("(30 min)", minutes).replace("(1 min.)", minutes)
    assert _parse(html)[-2] == DetectedMeetingPart(Section.LIVING, PartKind.CBS, 1800, "Study")


@pytest.mark.parametrize(
    ("source", "replacement"),
    [
        (_OPEN, ""),
        (_OPEN, _OPEN * 2),
        (_CLOSE, ""),
        (_CLOSE, _CLOSE + "<h3>6. Extra</h3>"),
        ("dc-icon--wheat", "unknown"),
        ("dc-icon--wheat", "dc-icon--gem dc-icon--wheat"),
        ("dc-icon--gem", "dc-icon--sheep"),
        ("2. First", "4. First"),
        ("30 min", "20 min"),
        ("15 min", "30 min"),
        ("30 min", "30 lessons"),
        ("<h3>4. Discussion</h3><p>(15 min)</p>\n<h3>5.", "<h3>4."),
    ],
)
def test_ambiguous_or_incomplete_program_is_rejected(source: str, replacement: str) -> None:
    assert not _parse(_HTML.replace(source, replacement))


def test_invalid_document_identity_encoding_and_cancellation() -> None:
    data = {"exists": True, "url": _PATH, "content": _HTML}
    for invalid in [dict(data, exists=False), dict(data, url=_PATH + "0"), dict(data, content=[])]:
        assert not parse_document(json.dumps(invalid).encode(), _PATH, Event())
    for raw in [b"{", b"[]", b"\xff"]:
        assert not parse_document(raw, _PATH, Event())
    stop = Event()
    stop.set()
    assert not parse_document(json.dumps(data).encode(), _PATH, stop)
