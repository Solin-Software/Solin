"""Read the annual invitation cover and accompanying videos."""

from datetime import date, timedelta

from solin.core.jw.archive import Archive, database

from .publication_models import MeetingMedia, MemorialData


def read_memorial(archive: Archive, day: date, language: str) -> MemorialData:
    result = MemorialData(
        year=day.year,
        language_code=language,
        source_checksum=archive.checksum,
        memorial_date=day,
        memorial_week=day - timedelta(days=day.weekday()),
    )
    with database(archive) as conn:
        joined = conn.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='DocumentMultimedia'"
        ).fetchone()
        join = "JOIN DocumentMultimedia dm ON dm.MultimediaId=m.MultimediaId" if joined else ""
        condition = "AND dm.BeginParagraphOrdinal IS NULL" if joined else ""
        cover = conn.execute(
            f"SELECT m.* FROM Multimedia m {join} WHERE m.CategoryType=26 LIMIT 1"
        ).fetchone()
        videos = conn.execute(f"SELECT m.* FROM Multimedia m {join} WHERE m.CategoryType=-1 {condition}")
        if cover:
            result.videos.append(_item(dict(cover)))
        result.videos.extend(_item(dict(row)) for row in videos)
        thumbnail = next((name for name in archive.contents.namelist() if "univ_sqr" in name), "")
        result.cover_bytes = archive.image(thumbnail)
        if not result.cover_bytes and cover:
            result.cover_bytes = archive.image(cover["FilePath"])
    result.status = "ready" if result.videos or result.cover_bytes else "empty"
    return result


def _item(value: dict) -> MeetingMedia:
    mime_type = str(value.get("MimeType") or "").lower()
    return MeetingMedia(
        multimedia_id=int(value.get("MultimediaId") or 0),
        mime_type=mime_type,
        file_path=str(value.get("FilePath") or "") if mime_type.startswith("image/") else "",
        label=str(value.get("Label") or ""),
        caption=str(value.get("Caption") or ""),
        key_symbol=str(value.get("KeySymbol") or ""),
        track=int(value.get("Track") or 0),
        issue_tag=int(value.get("IssueTagNumber") or 0),
        meps_doc_id=int(value.get("MepsDocumentId") or 0),
        section="memorial",
    )
