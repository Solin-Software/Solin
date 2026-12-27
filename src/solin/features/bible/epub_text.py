"""Convert linked verse ranges into immutable plain-text paragraphs."""

from collections.abc import Iterator
from dataclasses import dataclass
from xml.etree.ElementTree import Element

_SKIP = {"header", "footer", "nav", "aside", "h1", "h2", "h3", "h4", "h5", "h6", "a", "style"}
# NWT headings, superscriptions, closing notices, page markers and note collections.
_METADATA = {"ss", "st", "sw", "sd", "w_navigation", "w_ch", "pageNum", "groupFootnote", "footnoteref"}
_BREAK = {"p", "br", "div", "li", "blockquote"}


@dataclass(frozen=True, slots=True)
class Verse:
    number: int
    paragraphs: tuple[str, ...]
    editorial: str = ""


def _skip(node: Element) -> bool:
    return (
        node.tag in _SKIP
        or node.get("aria-hidden") == "true"
        or not _METADATA.isdisjoint(node.get("class", "").split())
    )


def visible_ids(node: Element) -> Iterator[str]:
    """Validate anchors in reading order without collecting chapter text at install time."""
    if _skip(node):
        return
    if key := node.get("id"):
        yield key
    for child in node:
        yield from visible_ids(child)


def _parts(node: Element, anchors: dict[str, int]) -> Iterator[int | str | None]:
    if _skip(node):
        return
    if number := anchors.get(node.get("id", "")):
        yield number
    if node.tag in _BREAK:
        yield None
    if node.text:
        yield node.text
    for child in node:
        yield from _parts(child, anchors)
        if child.tail:
            yield child.tail
    if node.tag == "p":
        yield None
    if node.tag == "section":
        yield 0


def extract(root: Element, chapter: int, numbers: tuple[int, ...]) -> tuple[Verse, ...]:
    body = root.find("body")
    if body is None:
        raise ValueError("Missing chapter body")
    anchors = {f"chapter{chapter}_verse{number}": number for number in numbers}
    verses: list[Verse] = []
    lines: list[str] = []
    words: list[str] = []
    current = 0
    before_label = False

    def end_line() -> None:
        if line := " ".join("".join(words).split()):
            lines.append(line)
        words.clear()

    def end_verse() -> None:
        end_line()
        if current:
            marker = lines[0] if len(lines) == 1 and not lines[0].strip("—–-") else ""
            verses.append(Verse(current, () if marker else tuple(lines), marker))
        lines.clear()

    for part in _parts(body, anchors):
        if isinstance(part, int):
            end_verse()
            current = part
            before_label = True
        elif part is None:
            end_line()
        elif current:
            # The first label can be bold without a superscript. Keep subsequent numeric text.
            if before_label:
                label = part.strip()
                if not label:
                    continue
                before_label = False
                if label.isdecimal() and len(label) <= 3 and int(label) == current:
                    continue
            words.append(part)
    end_verse()
    if tuple(v.number for v in verses) != numbers:
        raise ValueError("Chapter and EPUB index disagree")
    return tuple(verses)
