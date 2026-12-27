"""Write JW Library v14 database and media without network access."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import ZIP_DEFLATED

from solin.core.jw.meps import meps_to_lang
from solin.core.media.extraction.process import extract
from solin.core.media.extraction.protocol import ImagePolicy, Metadata
from solin.core.media.remote import is_remote

from .archive import MAX_DATABASE, MAX_ENTRIES, Cancel, Progress, Worker, Writer, writing
from .jwl_schema import SCHEMA_VERSION, create_jwlplaylist_schema
from .manifest import validate_item
from .media import extension, local_path, media_mime, thumbnail_path
from .references import reference

_DEFAULT_THUMBNAIL = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010804000000b51c0c02"
    "0000000b4944415478da6364f80f00010501012718e3660000000049454e44ae426082"
)


def _manifest(name: str, digest: str) -> dict:
    now = datetime.now(UTC)
    local = now.astimezone().isoformat(timespec="microseconds")
    return dict(
        name=name if name.lower().endswith(".jwlplaylist") else name + ".jwlplaylist",
        creationDate=local[:-6] + "0" + local[-6:],
        type=1,
        version=1,
        userDataBackup=dict(
            lastModifiedDate=now.isoformat(timespec="seconds"),
            deviceName="PC",
            databaseName="userData.db",
            hash=digest,
            schemaVersion=SCHEMA_VERSION,
        ),
    )


class _Package:
    def __init__(self, writer: Writer, db: sqlite3.Connection):
        self.writer = writer
        self.db = db
        self.metadata: dict[Path, Metadata | None] = {}
        self.locations: dict[tuple, int] = {}
        self.media: dict[tuple, tuple[int, str]] = {}
        self.paths: dict[tuple[Path, str], tuple[int, str]] = {}

    def embed(
        self, source: bytes | Path, original: str, mime: str, *, thumbnail: bool = False
    ) -> tuple[int, str]:
        if isinstance(source, Path) and (source, mime) in self.paths:
            return self.paths[source, mime]
        suffix = "" if thumbnail else extension(original, mime)
        digest = self.writer.stream(source)[1]
        key = digest, mime, suffix
        if key not in self.media:
            name = str(uuid4()) + suffix
            self.writer.stream(source, name, expected=digest)
            identifier = len(self.media) + 1
            self.db.execute(
                "INSERT INTO IndependentMedia VALUES(?,?,?,?,?)",
                (identifier, PureWindowsPath(original).name, name, mime, digest),
            )
            self.media[key] = identifier, name
        if isinstance(source, Path):
            self.paths[source, mime] = self.media[key]
        return self.media[key]

    def location(self, index: int, item: dict, ref: dict) -> None:
        book = ref.get("book_number")
        language = item.get("language")
        if book and language and meps_to_lang(ref.get("meps_language", 0), fallback="") != language:
            raise ValueError("Chapter language cannot be represented by JW Library")
        key = (
            book,
            ref.get("track") if book else None,
            ref.get("doc_id"),
            ref.get("track"),
            ref.get("issue_tag") or 0,
            ref.get("key_symbol"),
            ref.get("meps_language") or 0,
        )
        if key not in self.locations:
            self.locations[key] = len(self.locations) + 1
            self.db.execute(
                """INSERT INTO Location
                (LocationId,BookNumber,ChapterNumber,DocumentId,Track,IssueTagNumber,KeySymbol,MepsLanguage)
                VALUES(?,?,?,?,?,?,?,?)""",
                (self.locations[key], *key),
            )
        major = item.get("major_multimedia_type")
        if major is None:
            major = 0 if item.get("type") == "audio" else 2
        self.db.execute(
            "INSERT INTO PlaylistItemLocationMap VALUES(?,?,?,?)",
            (index, self.locations[key], major, item.get("base_duration_ticks")),
        )

    def item(self, index: int, item: dict) -> None:
        validate_item(item)
        thumb = None
        title = item.get("title")
        if ref := reference(item):
            url = item.get("url")
            if url and not is_remote(url):
                self.writer.protect(local_path(url))
            self.location(index, item, ref)
        else:
            data = item.get("data")
            if isinstance(data, bytes):
                source = data
                original = item.get("filename") or item.get("original_filename") or f"media_{index}"
            else:
                source = local_path(item.get("url", ""))
                original = item.get("original_filename") or source.name
            mime = media_mime(original, item)
            media_id, name = self.embed(source, original, mime)
            duration = item.get("base_duration_ticks") or 0
            if mime.startswith("image/"):
                thumb = name
                duration = 0
            elif isinstance(source, Path) and (not duration or not title or item.get("auto_title")):
                if source not in self.metadata:
                    worker = self.writer.worker
                    self.metadata[source] = extract(
                        source, policy=ImagePolicy.NONE, cancelled=worker.should_cancel or (lambda: False)
                    )
                    worker.check()
                if metadata := self.metadata[source]:
                    if not title or item.get("auto_title"):
                        title = metadata.title or title
                    if not duration and metadata.duration * 10000 > (item.get("start_trim_ticks") or 0) + (
                        item.get("end_trim_ticks") or 0
                    ):
                        duration = metadata.duration * 10000
            self.db.execute(
                "INSERT INTO PlaylistItemIndependentMediaMap VALUES(?,?,?)", (index, media_id, duration)
            )
        if not thumb:
            thumbnail = thumbnail_path(item) or item.get("thumbnail_data")
            if isinstance(thumbnail, (bytes, Path)):
                _, thumb = self.embed(thumbnail, str(uuid4()), "image/jpeg", thumbnail=True)
        self.db.execute(
            "INSERT INTO PlaylistItem VALUES(?,?,?,?,?,?,?)",
            (
                index,
                title or f"Item {index}",
                item.get("start_trim_ticks"),
                item.get("end_trim_ticks"),
                item.get("accuracy", 1),
                item.get("end_action", 0),
                thumb,
            ),
        )
        self.db.execute(
            "INSERT INTO TagMap(TagMapId,PlaylistItemId,TagId,Position) VALUES(?,?,1,?)",
            (index, index, index - 1),
        )


def write_jwlplaylist(
    playlist: dict,
    path: Path,
    *,
    should_cancel: Cancel | None = None,
    progress_callback: Progress | None = None,
) -> None:
    worker = Worker(should_cancel, progress_callback)
    worker.check()
    name = playlist.get("name")
    raw = playlist.get("items")
    if (
        not isinstance(name, str)
        or not name.strip()
        or not isinstance(raw, list)
        or len(raw) > MAX_ENTRIES
        or not all(isinstance(item, dict) for item in raw)
    ):
        raise ValueError("Invalid playlist")
    items = [item for item in raw if item.get("type") != "part"]
    with writing(path, worker, ZIP_DEFLATED) as writer, TemporaryDirectory(dir=path.parent) as temp:
        database = Path(temp) / "userData.db"
        with closing(sqlite3.connect(database)) as db:
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 256 * 1024)
            db.execute(
                f"PRAGMA max_page_count={MAX_DATABASE // db.execute('PRAGMA page_size').fetchone()[0]}"
            )
            create_jwlplaylist_schema(db)
            db.execute("INSERT INTO Tag VALUES(1,2,?)", (name,))
            package = _Package(writer, db)
            worker.report("items", 0, len(items))
            for index, item in enumerate(items, 1):
                package.item(index, item)
                worker.report("items", index, len(items))
            db.commit()
        _, digest = writer.stream(database, "userData.db")
        writer.archive.writestr("default_thumbnail.png", _DEFAULT_THUMBNAIL)
        writer.manifest(_manifest(name, digest))
