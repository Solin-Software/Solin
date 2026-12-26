"""Map DatedText and publication-specific paragraph ordinals to meeting media."""

from __future__ import annotations

import re
import sqlite3
from datetime import date
from pathlib import Path
from typing import Any

from solin.core.jw.archive import Archive, database
from solin.core.jw.music import SONG_SYMBOLS

from .publication_models import DocumentCover, MeetingMedia, MeetingPublicationRef, WeekData

EXCLUDED_MULTIMEDIA_CATEGORIES = {9, 10, 15, 25}
WATCHTOWER_DOCUMENT_CLASS = 40
MWB_APPLY_YOURSELF_PARAGRAPH = 18
SKIP_MEETING_REFERENCE_PUBLICATIONS = {"th", "lmd"}
MWB_STUDY_REFERENCE_TYPES = {"Book", "Brochure", "Watchtower", "Article"}


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[0] for row in conn.execute("SELECT name FROM pragma_table_info(?)", (table,))}


def _document(conn: sqlite3.Connection, monday: date, midweek: bool) -> int | None:
    target = int(monday.strftime("%Y%m%d"))
    if midweek:
        row = conn.execute(
            "SELECT DocumentId FROM DatedText WHERE FirstDateOffset=? LIMIT 1", (target,)
        ).fetchone()
    else:
        # DatedText indexes study articles by position, not by document ID.
        offsets = [
            row[0] for row in conn.execute("SELECT FirstDateOffset FROM DatedText ORDER BY FirstDateOffset")
        ]
        if target not in offsets:
            return None
        row = conn.execute(
            "SELECT DocumentId FROM Document WHERE Class=? ORDER BY DocumentId LIMIT 1 OFFSET ?",
            (WATCHTOWER_DOCUMENT_CLASS, offsets.index(target)),
        ).fetchone()
    return row[0] if row else None


def _cover(conn: sqlite3.Connection, archive: Archive, doc_id: int) -> DocumentCover:
    # Document thumbnails have no paragraph ordinal. The issue and other weeks
    # have thumbnails in the very same category, each linked to its own document.
    for (member,) in conn.execute(
        """SELECT m.FilePath FROM DocumentMultimedia dm
           JOIN Multimedia m ON m.MultimediaId=dm.MultimediaId
           WHERE dm.DocumentId=? AND m.CategoryType IN (9,15) AND m.MimeType LIKE 'image/%'
           ORDER BY m.CategoryType, m.MultimediaId""",
        (doc_id,),
    ):
        if data := archive.image(member):
            return DocumentCover(member, data)
    return DocumentCover()


def read_week_cover(archive: Archive, monday: date, midweek: bool) -> DocumentCover | None:
    """Repair just the artwork. A missing document is not a confirmed absence of a thumbnail."""
    with database(archive) as conn:
        doc_id = _document(conn, monday, midweek)
        return _cover(conn, archive, doc_id) if doc_id is not None else None


def clean_reference_text(value: str) -> str:
    text = re.sub(r"<[^>]+>", "", value or "")
    return re.sub(r"\s+", " ", text).strip()


def publication_title_from_row(row: sqlite3.Row, fallback: str) -> str:
    for key in (
        "display_title",
        "reference_title",
        "short_title",
        "title",
        "undated_reference_title",
    ):
        title = clean_reference_text(row[key] or "")
        if title:
            return title
    return fallback


def is_cbs_row(
    row: sqlite3.Row,
    cbs_ref: dict[str, Any] | None,
    final_song_ord: int = 9999,
) -> bool:
    if not cbs_ref:
        return False
    pub = str(row["undated"] or "").strip()
    meps_id = int(row["meps_id"] or 0)
    paragraph = int(row["par"] or 0)
    cbs_docs = {int(value) for value in cbs_ref.get("meps_doc_ids", [])}
    if pub != str(cbs_ref.get("pub") or "") or meps_id not in cbs_docs:
        return False
    if paragraph < int(cbs_ref.get("cbs_start") or 9999):
        return False
    return final_song_ord >= 9999 or paragraph < final_song_ord


def _references(conn: sqlite3.Connection, doc_id: int) -> list[sqlite3.Row]:
    columns = _columns(conn, "RefPublication")
    if not columns:
        return []
    optional = {
        "DisplayTitle": "display_title",
        "ReferenceTitle": "reference_title",
        "ShortTitle": "short_title",
        "Title": "title",
        "UndatedReferenceTitle": "undated_reference_title",
    }
    titles = ", ".join(
        f"rp.{key} AS {alias}" if key in columns else f"NULL AS {alias}" for key, alias in optional.items()
    )
    return conn.execute(
        f"""
        SELECT de.BeginParagraphOrdinal AS par, e.Caption, e.RefMepsDocumentId AS meps_id,
               rp.UndatedSymbol AS undated, rp.IssueTagNumber AS issue_tag,
               rp.PublicationType AS pub_type, {titles}
        FROM DocumentExtract de
        JOIN Extract e ON e.ExtractId=de.ExtractId
        JOIN RefPublication rp ON rp.RefPublicationId=e.RefPublicationId
        WHERE de.DocumentId=? AND rp.UndatedSymbol NOT IN ('sjj','sjjm')
        AND rp.PublicationType IN ('Book','Brochure','Watchtower','Article','Web')
        ORDER BY de.BeginParagraphOrdinal ASC
    """,
        (doc_id,),
    ).fetchall()


def mwb_study_ref_rows(rows: list[sqlite3.Row]) -> list[sqlite3.Row]:
    return [row for row in rows if str(row["pub_type"] or "") in MWB_STUDY_REFERENCE_TYPES]


def infer_cbs_rows(rows: list[sqlite3.Row], final_song_ord: int) -> list[sqlite3.Row]:
    candidates = [
        row
        for row in rows
        if (row["undated"] or "").strip()
        and (final_song_ord >= 9999 or int(row["par"] or 0) < final_song_ord)
    ]
    if not candidates:
        return []

    ordered = sorted(candidates, key=lambda row: int(row["par"] or 0), reverse=True)
    top_symbol = str(ordered[0]["undated"] or "").strip()
    cbs_rows = []
    last_cbs_par = int(ordered[0]["par"] or 0)
    for row in ordered:
        pub = str(row["undated"] or "").strip()
        paragraph = int(row["par"] or 0)
        if pub == top_symbol:
            cbs_rows.append(row)
            last_cbs_par = paragraph
            continue
        if cbs_rows and paragraph < last_cbs_par:
            break
    return sorted(cbs_rows, key=lambda row: int(row["par"] or 0))


def mwb_cbs_start_from_rows(rows: list[sqlite3.Row], final_song_ord: int) -> int:
    rows = infer_cbs_rows(
        mwb_study_ref_rows(rows),
        final_song_ord,
    )
    if rows:
        return min(int(row["par"] or 9999) for row in rows)
    return 9999


def mwb_section_for_par(paragraph: int, mid_ord: int, cbs_start: int) -> str:
    if cbs_start < 9999 and paragraph >= cbs_start:
        return "lac"
    if paragraph >= mid_ord:
        return "lac"
    if paragraph >= MWB_APPLY_YOURSELF_PARAGRAPH:
        return "ayfm"
    return "tgw"


def get_cbs_reference(rows: list[sqlite3.Row], final_song_ord: int) -> dict[str, Any] | None:
    cbs_rows = infer_cbs_rows(mwb_study_ref_rows(rows), final_song_ord)
    if not cbs_rows:
        return None

    top_row = max(cbs_rows, key=lambda row: row["par"])
    top_symbol = top_row["undated"] or ""
    top_issue = str(top_row["issue_tag"] or "0")
    if not top_symbol:
        return None
    pub_title = publication_title_from_row(top_row, top_symbol)
    meps_ids: list[int] = []
    doc_titles: dict[int, str] = {}
    cbs_start = min(int(row["par"] or 0) for row in cbs_rows)
    for row in cbs_rows:
        if (row["undated"] or "") != top_symbol:
            continue
        meps_id = row["meps_id"]
        if not meps_id:
            continue
        if meps_id not in meps_ids:
            meps_ids.append(meps_id)
        if meps_id not in doc_titles and row["Caption"]:
            doc_titles[meps_id] = clean_reference_text(row["Caption"])
    if not meps_ids:
        return None
    return {
        "pub": top_symbol,
        "issue": top_issue,
        "publication_title": pub_title or top_symbol,
        "meps_doc_ids": meps_ids,
        "doc_titles": doc_titles,
        "title": doc_titles.get(meps_ids[0], ""),
        "cbs_start": cbs_start,
    }


def get_mwb_publication_refs(
    rows: list[sqlite3.Row], cbs_ref: dict[str, Any] | None, mid_ord: int, final_song_ord: int, cbs_start: int
) -> list[MeetingPublicationRef]:
    refs_by_key: dict[
        tuple[str, str, str, int, bool],
        MeetingPublicationRef,
    ] = {}
    for row in rows:
        pub = str(row["undated"] or "").strip()
        meps_id = int(row["meps_id"] or 0)
        if not pub or pub.lower() in SKIP_MEETING_REFERENCE_PUBLICATIONS or not meps_id:
            continue
        paragraph = int(row["par"] or 0)
        issue = str(row["issue_tag"] or "0")
        section = mwb_section_for_par(paragraph, mid_ord, cbs_start)
        is_cbs = is_cbs_row(row, cbs_ref, final_song_ord)
        key = (section, pub, issue, meps_id, is_cbs)
        caption = clean_reference_text(row["Caption"] or "")
        if key in refs_by_key:
            ref = refs_by_key[key]
            ref.begin_ordinal = min(ref.begin_ordinal, paragraph)
            if len(caption) > len(ref.caption):
                ref.caption = caption
            continue
        refs_by_key[key] = MeetingPublicationRef(
            section=section,
            begin_ordinal=paragraph,
            pub=pub,
            issue=issue,
            publication_title=publication_title_from_row(row, pub),
            caption=caption,
            meps_doc_id=meps_id,
            is_cbs=is_cbs,
        )
    return sorted(refs_by_key.values(), key=lambda ref: ref.begin_ordinal)


def _multimedia(conn: sqlite3.Connection, doc_id: int) -> list[sqlite3.Row]:
    excluded = ",".join(map(str, EXCLUDED_MULTIMEDIA_CATEGORIES))
    clause = "AND m.SuppressZoom IS NOT 1" if "SuppressZoom" in _columns(conn, "Multimedia") else ""
    return conn.execute(
        f"""
                SELECT m.MultimediaId, m.FilePath, m.MimeType, m.CategoryType,
                       m.Label, m.Caption, m.KeySymbol, m.Track,
                       m.IssueTagNumber, m.MepsDocumentId,
                       MIN(dm.BeginParagraphOrdinal) AS par
                FROM   Multimedia m
                JOIN   DocumentMultimedia dm ON dm.MultimediaId=m.MultimediaId
                WHERE  dm.DocumentId=?
                  AND  m.CategoryType NOT IN ({excluded})
                  AND  dm.BeginParagraphOrdinal IS NOT NULL
                  {clause}
                GROUP BY m.MultimediaId
                ORDER  BY par
                """,
        (doc_id,),
    ).fetchall()


def make_media_item(
    row: sqlite3.Row,
    section: str,
    cbs_title: str = "",
) -> MeetingMedia:
    mime_type = (row["MimeType"] or "").lower()
    raw_path = row["FilePath"] or ""
    file_path = raw_path if mime_type.startswith("image/") else ""
    return MeetingMedia(
        multimedia_id=row["MultimediaId"],
        mime_type=mime_type,
        file_path=file_path,
        label=row["Label"] or "",
        caption=row["Caption"] or "",
        begin_ordinal=row["par"] or 0,
        key_symbol=row["KeySymbol"] or "",
        track=row["Track"] or 0,
        issue_tag=row["IssueTagNumber"] or 0,
        meps_doc_id=row["MepsDocumentId"] or 0,
        section=section,
        is_song=(row["KeySymbol"] or "").lower() in SONG_SYMBOLS,
        cbs_article_title=cbs_title,
    )


def _is_svg_multimedia(row: sqlite3.Row) -> bool:
    mime_type = str(row["MimeType"] or "").partition(";")[0].strip().casefold()
    if mime_type.endswith(("/svg", "/svg+xml")):
        return True

    raw_path = str(row["FilePath"] or "").strip()
    normalized_path = raw_path.split("?", 1)[0].split("#", 1)[0]
    return Path(normalized_path).suffix.casefold() == ".svg"


def dedup_multimedia_rows(rows: list[sqlite3.Row]) -> list[sqlite3.Row]:
    seen_multimedia_ids: set[int] = set()
    seen_video_keys: set[tuple[Any, ...]] = set()
    seen_images: set[str] = set()
    result = []
    for row in rows:
        if _is_svg_multimedia(row):
            continue
        multimedia_id = row["MultimediaId"]
        if multimedia_id in seen_multimedia_ids:
            continue
        seen_multimedia_ids.add(multimedia_id)

        mime_type = (row["MimeType"] or "").lower()
        if mime_type.startswith("image"):
            file_path = row["FilePath"] or ""
            if file_path and file_path in seen_images:
                continue
            if file_path:
                seen_images.add(file_path)
        else:
            symbol = (row["KeySymbol"] or "").strip()
            track = row["Track"]
            issue = row["IssueTagNumber"]
            meps_id = row["MepsDocumentId"]
            if symbol:
                video_key = (symbol.lower(), track, issue)
            elif meps_id:
                video_key = ("__meps__", meps_id, None)
            else:
                video_key = None
            if video_key is not None:
                if video_key in seen_video_keys:
                    continue
                seen_video_keys.add(video_key)

        result.append(row)
    return result


def read_week(archive: Archive, monday: date, midweek: bool) -> WeekData | None:
    with database(archive) as conn:
        doc_id = _document(conn, monday, midweek)
        if doc_id is None:
            return None
        document = conn.execute("SELECT Title FROM Document WHERE DocumentId=?", (doc_id,)).fetchone()
        if document is None:
            raise ValueError("DatedText refers to a missing document")
        title = document[0] or ""
        media = dedup_multimedia_rows(_multimedia(conn, doc_id))
        cover = _cover(conn, archive, doc_id)
        if not midweek:
            return WeekData(
                monday=monday,
                cover=cover,
                wt_study_title=title.strip(),
                wt_status="ready",
                wt_all_media=[make_media_item(row, "wt") for row in media],
            )
        songs = [
            row[0]
            for row in conn.execute(
                """
            SELECT dm.BeginParagraphOrdinal AS par FROM Multimedia m
            JOIN DocumentMultimedia dm ON dm.MultimediaId=m.MultimediaId
            WHERE dm.DocumentId=? AND m.KeySymbol IN ('sjj','sjjm')
            AND dm.BeginParagraphOrdinal IS NOT NULL ORDER BY par
        """,
                (doc_id,),
            )
        ]
        mid = songs[1] if len(songs) >= 2 else 9999
        final = songs[-1] if len(songs) >= 3 else 9999
        rows = _references(conn, doc_id)
        cbs = get_cbs_reference(rows, final)
        start = int((cbs or {}).get("cbs_start") or mwb_cbs_start_from_rows(rows, final))
        return WeekData(
            monday=monday,
            mwb_date_label=title.strip(),
            mwb_week_title=title.strip(),
            mwb_status="ready",
            cover=cover,
            cbs_ref=cbs,
            mwb_publication_refs=get_mwb_publication_refs(rows, cbs, mid, final, start),
            mwb_all_media=[
                make_media_item(
                    row,
                    mwb_section_for_par(row["par"] or 0, mid, start),
                )
                for row in media
            ],
        )


def read_reference(archive: Archive, ref: MeetingPublicationRef) -> list[MeetingMedia]:
    with database(archive) as conn:
        document = conn.execute(
            "SELECT DocumentId FROM Document WHERE MepsDocumentId=? LIMIT 1", (ref.meps_doc_id,)
        ).fetchone()
        if not document:
            return []
        return [
            make_media_item(
                row,
                "cbs" if ref.is_cbs else ref.section,
                ref.caption,
            )
            for row in dedup_multimedia_rows(_multimedia(conn, document[0]))
        ]
