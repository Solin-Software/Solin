"""Import JW Library's SQLite occurrence graph without resolving remote references."""

import sqlite3
from contextlib import closing
from pathlib import Path, PureWindowsPath
from uuid import uuid4
from zipfile import ZipInfo

from solin.core.jw.meps import meps_to_lang

from .archive import MAX_DATABASE, MAX_ENTRIES, Cancel, Progress, Reader, Worker, reading
from .manifest import validate_item
from .media import extension

_TEXT = {
    "label",
    "name",
    "title",
    "filepath",
    "originalfilename",
    "mimetype",
    "hash",
    "thumbnailfilepath",
    "keysymbol",
}


class _Database:
    """Only query ordinary tables and known columns. Keep joins out of untrusted SQL."""

    def __init__(self, db: sqlite3.Connection, worker: Worker):
        self.db = db
        self.worker = worker
        db.setconfig(sqlite3.SQLITE_DBCONFIG_TRUSTED_SCHEMA, False)
        db.setconfig(sqlite3.SQLITE_DBCONFIG_DEFENSIVE, True)
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 256 * 1024)
        db.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, 256)
        if worker.should_cancel:
            db.set_progress_handler(worker.should_cancel, 10000)
        self.tables = {row[1].lower(): row[2] for row in db.execute("PRAGMA main.table_list")}
        self.remaining = MAX_DATABASE

    def rows(self, table: str, fields: str, key: str) -> dict[int, dict]:
        kind = self.tables.get(table.lower())
        if not kind:
            return {}
        if kind != "table":
            raise ValueError("Unsupported playlist database object")
        columns = {row[1].lower() for row in self.db.execute(f'PRAGMA table_info("{table}")')}
        select = []
        for field in fields.split():
            column = next(
                (name for name in field.split("|") if name.lower() in columns or name == "rowid"), None
            )
            if column:
                select.append(f'"{column}" AS "{field.partition("|")[0]}"')
        if not select:
            raise ValueError("Missing playlist columns")
        cursor = self.db.execute(f'SELECT {",".join(select)} FROM "{table}"')
        names = [col[0] for col in cursor.description]
        result = {}
        for row in cursor:
            self.worker.check()
            record = dict(zip(names, row, strict=True))
            for name, value in record.items():
                if value is None:
                    continue
                if name.lower() in _TEXT:
                    if not isinstance(value, str) or "\x00" in value:
                        raise ValueError(f"Invalid {table}.{name}")
                    self.remaining -= len(value)
                elif type(value) is not int:
                    raise ValueError(f"Invalid {table}.{name}")
            identifier = record.get(key)
            if identifier is None or identifier in result or len(result) >= MAX_ENTRIES or self.remaining < 0:
                raise ValueError(f"Invalid or excessive {table} records")
            result[identifier] = record
        return result


class _Members:
    def __init__(self, reader: Reader):
        self.reader = reader
        self.by_name: dict[str, ZipInfo | None] = {}
        self.paths: dict[str, Path] = {}
        for info in reader.archive.infolist():
            name = Path(info.filename).name
            self.by_name[name] = None if name in self.by_name else info

    def find(self, name: str) -> ZipInfo:
        normalized = name.replace("\\", "/")
        info = self.reader.archive.NameToInfo.get(normalized) or self.by_name.get(Path(normalized).name)
        if info is None:
            raise ValueError("Missing or ambiguous playlist entry")
        return info

    def asset(self, record: dict) -> str:
        name = record.get("FilePath")
        if not name:
            raise ValueError("Missing IndependentMedia.FilePath")
        info = self.find(name)
        if Path(info.filename).name in ("userData.db", "manifest.json"):
            raise ValueError("Invalid embedded media path")
        if info.filename not in self.paths:
            suffix = extension(record.get("OriginalFilename") or name, record.get("MimeType") or "image/jpeg")
            self.paths[info.filename] = self.reader.extract(info, suffix, record.get("Hash") or None)
        return str(self.paths[info.filename])


def _location(item: dict, location: dict, mapping: dict) -> None:
    symbol = location.get("KeySymbol") or ""
    if not symbol and not location.get("DocumentId"):
        raise ValueError("Missing JW identity")
    major = mapping.get("MajorMultimediaType")
    track = location.get("Track")
    audio = major == 0 or (major != 2 and symbol.lower().startswith(("sjj", "osg", "ia", "km")))
    if symbol.strip().lower() == "nwt" and location.get("BookNumber"):
        audio = major != 2
        item["book_number"] = location["BookNumber"]
        item["language"] = meps_to_lang(location.get("MepsLanguage") or 0, fallback="")
        track = location.get("ChapterNumber") or track
    item.update(
        url="",
        type="audio" if audio else "video",
        key_symbol=symbol or None,
        track=track,
        issue_tag=location.get("IssueTagNumber"),
        doc_id=location.get("DocumentId"),
        meps_language=location.get("MepsLanguage") or 0,
        major_multimedia_type=major,
        base_duration_ticks=mapping.get("BaseDurationTicks"),
        jw_identity_authoritative=True,
    )


def _playlist(database: _Database, members: _Members, fallback: str) -> dict:
    if "playlistitem" not in database.tables:
        raise ValueError("Missing playlist table")
    rows = database.rows
    records = rows(
        "PlaylistItem",
        "PlaylistItemId|Id|rowid Label|Title|Name Position|Order|Sequence|Sort|SortOrder StartTrimOffsetTicks EndTrimOffsetTicks Accuracy EndAction ThumbnailFilePath",
        "PlaylistItemId",
    )
    tags = rows("Tag", "TagId Name Type", "TagId")
    tag = next((t for t in tags.values() if t.get("Type", 2) == 2), {})
    positions = {}
    if tag:
        for row in rows("TagMap", "TagMapId|rowid TagId PlaylistItemId Position", "TagMapId").values():
            if row.get("TagId") == tag["TagId"] and row.get("PlaylistItemId") is not None:
                if row["PlaylistItemId"] not in records:
                    raise ValueError("Unknown playlist item in tag")
                positions[row["PlaylistItemId"]] = row.get("Position")
    media = rows(
        "IndependentMedia", "IndependentMediaId FilePath OriginalFilename MimeType Hash", "IndependentMediaId"
    )
    by_name = {record.get("FilePath"): record for record in media.values()}
    embedded = rows(
        "PlaylistItemIndependentMediaMap", "PlaylistItemId IndependentMediaId DurationTicks", "PlaylistItemId"
    )
    locations = rows(
        "Location",
        "LocationId BookNumber ChapterNumber DocumentId Track IssueTagNumber KeySymbol MepsLanguage",
        "LocationId",
    )
    remote = rows(
        "PlaylistItemLocationMap",
        "PlaylistItemId LocationId MajorMultimediaType BaseDurationTicks",
        "PlaylistItemId",
    )
    if (embedded.keys() | remote.keys()) - records.keys():
        raise ValueError("Unknown playlist item in media mapping")

    def order(key: int) -> int:
        position = positions.get(key)
        if position is None:
            position = records[key].get("Position")
        return position if position is not None else key

    worker = database.worker
    items = []
    worker.report("items", 0, len(records))
    for index, key in enumerate(sorted(records, key=order), 1):
        row = records[key]
        item = dict(
            id=str(uuid4()),
            source_item_id=str(key),
            title=row.get("Label") or f"Item {index}",
            auto_title=False,
            start_trim_ticks=row.get("StartTrimOffsetTicks"),
            end_trim_ticks=row.get("EndTrimOffsetTicks"),
            accuracy=row.get("Accuracy"),
            end_action=row.get("EndAction"),
        )
        if key in remote:
            mapping = remote[key]
            location_id = mapping.get("LocationId")
            if location_id is None or location_id not in locations:
                raise ValueError("Missing JW location")
            _location(item, locations[location_id], mapping)
        elif key in embedded:
            mapping = embedded[key]
            media_id = mapping.get("IndependentMediaId")
            if media_id is None or media_id not in media:
                raise ValueError("Missing independent media")
            record = media[media_id]
            mime = (record.get("MimeType") or "image/jpeg").lower()
            item.update(
                url=members.asset(record),
                type=mime.partition("/")[0],
                mime_type=mime,
                original_filename=PureWindowsPath(record.get("OriginalFilename") or record["FilePath"]).name,
                base_duration_ticks=mapping.get("DurationTicks"),
            )
        else:
            # Older exports may have empty rows for an uncached external URL.
            continue
        validate_item(item)
        thumb = row.get("ThumbnailFilePath")
        if thumb and thumb in by_name and item["type"] != "image":
            item["_thumbnail_path"] = members.asset(by_name[thumb])
        items.append(item)
        worker.report("items", index, len(records))
    return dict(id=str(uuid4()), name=tag.get("Name") or fallback, items=items, sections=[], markers=[])


def read_jwlplaylist(
    path: Path,
    staging: Path,
    *,
    should_cancel: Cancel | None = None,
    progress_callback: Progress | None = None,
) -> dict:
    worker = Worker(should_cancel, progress_callback)
    with reading(path, staging, worker) as reader:
        members = _Members(reader)
        info = members.find("userData.db")
        if info.file_size > MAX_DATABASE:
            raise ValueError("Oversized playlist database")
        expected = None
        schema = None
        if "manifest.json" in reader.archive.NameToInfo:
            manifest = reader.manifest(reader.archive.getinfo("manifest.json"))
            backup = manifest.get("userDataBackup")
            if not isinstance(backup, dict) or any(
                type(manifest.get(key)) is not int or manifest[key] != 1 for key in ("type", "version")
            ):
                raise ValueError("Invalid JW Library playlist manifest")
            schema = backup.get("schemaVersion")
            if type(schema) is not int or schema < 1:
                raise ValueError("Invalid JW Library database version")
            expected = backup.get("hash")
            if backup.get("databaseName") != "userData.db" or not isinstance(expected, str):
                raise ValueError("Invalid playlist database descriptor")
        database = reader.extract(info, ".db", expected)
        with closing(sqlite3.connect(database.absolute().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            source = _Database(db, worker)
            if schema and db.execute("PRAGMA user_version").fetchone()[0] not in (0, schema):
                raise ValueError("Inconsistent JW Library database version")
            playlist = _playlist(source, members, path.stem)
        database.unlink()
        return playlist
