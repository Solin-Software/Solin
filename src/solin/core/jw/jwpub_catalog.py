"""Immutable publication catalogs and schema-adaptive, local database inspection."""

import re
import sqlite3
from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from html.parser import HTMLParser
from pathlib import Path
from typing import Literal

from .meps import lang_to_meps, meps_to_lang
from .music import SONG_SYMBOLS, numbered_title

_EXCLUDED_CATEGORIES = frozenset({9, 10, 15, 25})
MediaType = Literal["image", "video", "audio"]


@dataclass(frozen=True, slots=True)
class JwpubMedia:
    id: str
    title: str
    media_type: MediaType
    preview_member_path: str = ""
    member_path: str = field(default="", repr=False)
    key_symbol: str = field(default="", repr=False)
    track: int = field(default=0, repr=False)
    issue_tag: int = field(default=0, repr=False)
    doc_id: int = field(default=0, repr=False)
    meps_language: int = field(default=0, repr=False)
    language: str = field(default="E", repr=False)
    title_pending: bool = False


@dataclass(frozen=True, slots=True)
class JwpubDocument:
    id: str
    title: str
    media: tuple[JwpubMedia, ...]


@dataclass(frozen=True, slots=True)
class JwpubCatalog:
    title: str
    symbol: str
    source_path: str
    documents: tuple[JwpubDocument, ...]


def _integer(value: object, default: int = 0) -> int:
    try:
        return int(value) if value is not None else default  # type: ignore[arg-type]
    except (ValueError, TypeError, OverflowError):
        return default


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _columns(connection: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in connection.execute(f'PRAGMA table_info("{table}")')}


def _rows(
    connection: sqlite3.Connection,
    table: str,
    desired: tuple[str, ...],
    order: str,
) -> list[dict]:
    columns = _columns(connection, table)
    if not columns:
        return []
    fields = ", ".join(f'"{name}"' for name in desired if name in columns)
    if not fields:
        return []
    ordering = f' ORDER BY "{order}"' if order in columns else ""
    result = []
    # Bound retained text and blobs independently of the per-value SQLite limit.
    remaining = 32 * 1024**2
    for row in connection.execute(f'SELECT {fields} FROM "{table}"{ordering}'):
        remaining -= sum(len(value) for value in row if isinstance(value, (str, bytes)))
        if remaining < 0 or len(result) >= 100_000:
            raise ValueError("Publication catalog exceeds limits")
        result.append(dict(row))
    return result


def read_catalog(
    connection: sqlite3.Connection,
    manifest: Mapping,
    source_path: str,
    language: str,
    members: set[str],
    check_cancelled: Callable[[], None],
) -> JwpubCatalog:
    if "MultimediaId" not in _columns(connection, "Multimedia"):
        raise ValueError("Publication has no multimedia catalog")
    publication_rows = _rows(
        connection, "Publication", ("Title", "Symbol", "MepsLanguageIndex"), "PublicationId"
    )
    publication = publication_rows[0] if publication_rows else {}
    title = _text(publication.get("Title")) or _text(manifest.get("title")) or Path(source_path).stem
    symbol = _text(publication.get("Symbol")) or _text(manifest.get("symbol"))
    pub_meps = publication.get("MepsLanguageIndex", manifest.get("language"))
    pub_meps = _integer(pub_meps, lang_to_meps(language))
    pub_language = meps_to_lang(pub_meps, language)
    documents = _rows(connection, "Document", ("DocumentId", "Title", "TocTitle"), "DocumentId")
    rows = _rows(
        connection,
        "Multimedia",
        (
            "MultimediaId",
            "DocumentId",
            "LinkMultimediaId",
            "DataType",
            "MajorType",
            "MinorType",
            "Width",
            "Height",
            "MimeType",
            "CategoryType",
            "Label",
            "LabelRich",
            "Caption",
            "CaptionRich",
            "CaptionContent",
            "CreditLine",
            "CreditLineRich",
            "CreditLineContent",
            "FilePath",
            "KeySymbol",
            "Track",
            "IssueTagNumber",
            "MepsDocumentId",
            "MepsLanguageIndex",
            "SuppressZoom",
            "SizeConstraint",
            "Specialty",
            "Edition",
        ),
        "MultimediaId",
    )
    by_id = {str(row["MultimediaId"]): row for row in rows}
    if len(by_id) != len(rows) or any(not key or "/" in key for key in by_id):
        raise ValueError("Ambiguous multimedia ID")
    previews: dict[str, str] = {}
    preview_ids: set[str] = set()
    for row in rows:
        check_cancelled()
        linked = by_id.get(str(row.get("LinkMultimediaId")))
        if linked is None:
            continue
        image, owner = (row, linked) if _type(row) == "image" else (linked, row)
        if _type(image) == "image" and _type(owner) in {"video", "audio"}:
            preview_ids.add(str(image["MultimediaId"]))
            path = _text(image.get("FilePath"))
            if path in members:
                previews.setdefault(str(owner["MultimediaId"]), path)

    media: dict[str, JwpubMedia] = {}
    for row in rows:
        check_cancelled()
        media_id = str(row["MultimediaId"])
        kind = _type(row)
        if not kind or media_id in preview_ids or row.get("CategoryType") in _EXCLUDED_CATEGORIES:
            continue
        path = _text(row.get("FilePath"))
        path = path if path in members else ""
        key = _text(row.get("KeySymbol"))
        doc_id = _integer(row.get("MepsDocumentId"))
        if not path and (kind == "image" or not (key or doc_id)):
            continue
        meps = _integer(row.get("MepsLanguageIndex"), pub_meps)
        label = _text(row.get("Label")) or _text(row.get("Caption"))
        track = _integer(row.get("Track"))
        fallback = Path(path).stem if path else f"{key} {track}" if key and track else key
        media[media_id] = JwpubMedia(
            id=media_id,
            title=label or fallback or title,
            title_pending=not label and not path,
            media_type=kind,
            preview_member_path=path if kind == "image" else previews.get(media_id, ""),
            member_path=path,
            key_symbol=key,
            track=track,
            issue_tag=_integer(row.get("IssueTagNumber")),
            doc_id=doc_id,
            meps_language=meps,
            language=meps_to_lang(meps, pub_language),
        )

    grouped: dict[str, dict[str, JwpubMedia]] = defaultdict(dict)
    relations = _rows(
        connection,
        "DocumentMultimedia",
        (
            "DocumentMultimediaId",
            "DocumentId",
            "MultimediaId",
            "BeginParagraphOrdinal",
            "EndParagraphOrdinal",
        ),
        "DocumentMultimediaId",
    )
    _apply_song_titles(connection, relations, media, check_cancelled)
    aliases = _alias_relation_indices(relations, by_id, media, check_cancelled)
    related: dict[str, set[str]] = defaultdict(set)
    for index, relation in enumerate(relations):
        check_cancelled()
        media_id = str(relation.get("MultimediaId"))
        if media_id in media:
            document_id = str(relation.get("DocumentId"))
            related[document_id].add(media_id)
            if index not in aliases:
                grouped[document_id].setdefault(media_id, media[media_id])
    for row in rows:
        check_cancelled()
        media_id = str(row["MultimediaId"])
        if media_id in media and row.get("DocumentId") is not None:
            document_id = str(row["DocumentId"])
            if media_id not in related[document_id]:
                grouped[document_id].setdefault(media_id, media[media_id])
                related[document_id].add(media_id)

    result: list[JwpubDocument] = []
    # Missing document metadata must not restore aliases in the generic group.
    # An alias with a surviving occurrence elsewhere still belongs in that group.
    assigned = {str(relations[index]["MultimediaId"]) for index in aliases}
    assigned.difference_update(media_id for group in grouped.values() for media_id in group)
    seen: set[str] = set()
    for document in documents:
        check_cancelled()
        document_id = str(document.get("DocumentId"))
        group = tuple(grouped.get(document_id, {}).values())
        if group:
            if not document_id or "/" in document_id or document_id == "ungrouped" or document_id in seen:
                raise ValueError("Ambiguous publication document")
            seen.add(document_id)
            result.append(
                JwpubDocument(
                    document_id,
                    _text(document.get("Title")) or _text(document.get("TocTitle")) or title,
                    group,
                )
            )
            assigned.update(related[document_id])
    ungrouped = tuple(item for item in media.values() if item.id not in assigned)
    if ungrouped:
        result.append(JwpubDocument("ungrouped", title, ungrouped))
    return JwpubCatalog(title, symbol, source_path, tuple(result))


class _ExtractCaption(HTMLParser):
    """Read the location and title spans without relying on the localized word for song."""

    def __init__(self) -> None:
        super().__init__()
        self.parts: dict[str, list[str]] = {"eloc": [], "etitle": []}
        self.spans: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "span":
            classes = (dict(attrs).get("class") or "").split()
            parent = self.spans[-1] if self.spans else ""
            self.spans.append(next((key for key in classes if key in self.parts), parent))

    def handle_endtag(self, tag: str) -> None:
        if tag == "span" and self.spans:
            self.spans.pop()

    def handle_data(self, data: str) -> None:
        if self.spans and self.spans[-1]:
            self.parts[self.spans[-1]].append(data)

    def song(self, caption: str) -> tuple[int, str] | None:
        self.feed(caption)
        self.close()
        numbers = re.findall(r"\d+", "".join(self.parts["eloc"]))
        title = " ".join("".join(self.parts["etitle"]).split())
        if title and len(numbers) == 1 and len(numbers[0]) <= 9:
            return int(numbers[0]), title
        return None


def _apply_song_titles(
    connection: sqlite3.Connection,
    relations: list[dict],
    media: dict[str, JwpubMedia],
    check_cancelled: Callable[[], None],
) -> None:
    """Join optional workbook extracts by document, paragraph and track, never by row order."""
    pending = {
        item.id: item
        for item in media.values()
        if item.title_pending and item.key_symbol.casefold() in SONG_SYMBOLS and item.track > 0
    }
    if not pending:
        return

    books = {
        row["RefPublicationId"]
        for row in _rows(connection, "RefPublication", ("RefPublicationId", "UndatedSymbol"), "")
        if row.get("RefPublicationId") is not None
        and _text(row.get("UndatedSymbol")).casefold() in SONG_SYMBOLS
    }
    if not books:
        return
    songs: dict[int, tuple[int, str]] = {}
    for row in _rows(connection, "Extract", ("ExtractId", "RefPublicationId", "Caption"), ""):
        check_cancelled()
        if row.get("RefPublicationId") not in books or row.get("ExtractId") is None:
            continue
        caption = _text(row.get("Caption"))
        if 0 < len(caption) <= 4096 and (song := _ExtractCaption().song(caption)):
            songs[row["ExtractId"]] = song

    by_location: dict[tuple[int, int, int], set[str]] = defaultdict(set)
    for row in _rows(connection, "DocumentExtract", ("DocumentId", "BeginParagraphOrdinal", "ExtractId"), ""):
        check_cancelled()
        key = row.get("ExtractId")
        doc, paragraph = row.get("DocumentId"), row.get("BeginParagraphOrdinal")
        if isinstance(key, int) and key in songs and isinstance(doc, int) and isinstance(paragraph, int):
            track, title = songs[key]
            by_location[doc, paragraph, track].add(title)

    # One media ID can occur in several documents. Never guess between conflicting titles.
    candidates: dict[str, set[str]] = defaultdict(set)
    for relation in relations:
        check_cancelled()
        item = pending.get(str(relation.get("MultimediaId")))
        doc, paragraph = relation.get("DocumentId"), relation.get("BeginParagraphOrdinal")
        if item and isinstance(doc, int) and isinstance(paragraph, int):
            candidates[item.id].update(by_location.get((doc, paragraph, item.track), ()))
    for media_id, titles in candidates.items():
        if len(titles) == 1:
            item = media[media_id]
            media[media_id] = replace(
                item, title=numbered_title(item.track, titles.pop()), title_pending=False
            )


def _alias_relation_indices(
    relations: list[dict],
    rows: Mapping[str, dict],
    media: Mapping[str, JwpubMedia],
    check_cancelled: Callable[[], None],
) -> set[int]:
    """Find equivalent local image aliases at an exact document paragraph range.

    Missing dimensions can complement known dimensions. Conflicting explicit
    dimensions make the whole candidate group ambiguous, so none are merged.
    Relations at another position remain independent even for an alias media ID.
    """
    candidates: dict[tuple, list[int]] = defaultdict(list)
    for index, relation in enumerate(relations):
        check_cancelled()
        media_id = str(relation.get("MultimediaId"))
        item = media.get(media_id)
        begin, end = relation.get("BeginParagraphOrdinal"), relation.get("EndParagraphOrdinal")
        if (
            item is None
            or item.media_type != "image"
            or not item.member_path
            or not isinstance(begin, int)
            or not isinstance(end, int)
            or not 0 <= begin <= end
        ):
            continue
        row = rows[media_id]
        metadata = tuple(
            (name, value)
            for name, value in row.items()
            if name not in {"MultimediaId", "DocumentId", "Width", "Height"}
        )
        candidates[(str(relation.get("DocumentId")), begin, end, metadata)].append(index)

    aliases: set[int] = set()
    for indices in candidates.values():
        check_cancelled()
        if len(indices) < 2:
            continue
        candidate_rows = [rows[str(relations[index]["MultimediaId"])] for index in indices]
        if any(
            len({row[axis] for row in candidate_rows if row.get(axis) is not None}) > 1
            for axis in ("Width", "Height")
        ):
            continue
        first_id = str(relations[indices[0]]["MultimediaId"])
        aliases.update(index for index in indices if str(relations[index]["MultimediaId"]) != first_id)
    return aliases


def _type(row: Mapping) -> MediaType | None:
    mime = _text(row.get("MimeType")).lower()
    kinds: tuple[MediaType, ...] = ("image", "video", "audio")
    for kind in kinds:
        if mime.startswith(f"{kind}/"):
            return kind
    return None
