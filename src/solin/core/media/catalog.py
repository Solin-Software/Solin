"""Durable identities for shared binaries. Connections belong to the calling worker."""

import os
import re
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from hashlib import file_digest, md5, sha256
from itertools import batched
from pathlib import Path
from stat import S_ISREG
from urllib.parse import unquote, urlsplit

from .remote import valid_url

MEDIA_TYPES = {
    **dict.fromkeys((".m4a", ".mp3", ".ogg", ".opus", ".aac", ".wav", ".flac"), "audio"),
    **dict.fromkeys((".mp4", ".webm", ".mov", ".mkv"), "video"),
}

_COLUMNS = "family,digest,extension,filename,title,media_type,url,size"


def create_catalog(db: sqlite3.Connection) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS media_assets (
            family TEXT NOT NULL CHECK (family IN ('image','download')),
            digest TEXT NOT NULL CHECK (length(digest)=64 AND digest NOT GLOB '*[^0-9a-f]*'),
            extension TEXT NOT NULL CHECK (length(extension) BETWEEN 2 AND 11
                AND substr(extension,1,1)='.' AND substr(extension,2) NOT GLOB '*[^a-z0-9]*'),
            filename TEXT NOT NULL,
            title TEXT NOT NULL,
            media_type TEXT NOT NULL CHECK (media_type IN ('image','audio','video','')),
            url TEXT NOT NULL,
            size INTEGER NOT NULL CHECK(size>=0),
            PRIMARY KEY(family,digest),
            CHECK ((family='image' AND media_type='image' AND url='') OR
                   (family='download' AND media_type<>'image'))
        ) STRICT""")
    db.execute("CREATE INDEX IF NOT EXISTS media_source_paths ON media_nodes(path) WHERE path<>''")


def create_download_aliases(db: sqlite3.Connection) -> None:
    """Only verified URLs participate in cross-URL lookup, including the original URL."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS download_aliases (
            url TEXT PRIMARY KEY CHECK (url<>''),
            family TEXT NOT NULL DEFAULT 'download' CHECK (family='download'),
            digest TEXT NOT NULL,
            checksum TEXT NOT NULL CHECK (length(checksum)=32 AND checksum NOT GLOB '*[^0-9a-f]*'),
            modified INTEGER,
            FOREIGN KEY(family,digest) REFERENCES media_assets(family,digest) ON DELETE CASCADE
        ) STRICT""")
    db.execute("CREATE INDEX IF NOT EXISTS download_checksum ON download_aliases(checksum,digest)")
    db.execute("CREATE INDEX IF NOT EXISTS download_asset ON download_aliases(digest)")


def validate_catalog(db: sqlite3.Connection) -> None:
    db.execute("SELECT url,family,digest,checksum,modified FROM download_aliases LIMIT 0")
    db.execute(f"SELECT {_COLUMNS} FROM media_assets LIMIT 0")
    for table, key in (("media_assets", ["family", "digest"]), ("download_aliases", ["url"])):
        strict = db.execute("SELECT strict FROM pragma_table_list WHERE name=?", (table,)).fetchone()
        columns = db.execute("SELECT name FROM pragma_table_info(?) WHERE pk>0 ORDER BY pk", (table,))
        if not strict or not strict[0] or [row[0] for row in columns] != key:
            raise sqlite3.DatabaseError("Invalid shared media identity")
    links = db.execute("PRAGMA foreign_key_list(download_aliases)").fetchall()
    if [(row[2], row[3], row[4], row[6]) for row in links] != [
        ("media_assets", column, column, "CASCADE") for column in ("family", "digest")
    ]:
        raise sqlite3.DatabaseError("Invalid download alias ownership")


@dataclass(frozen=True, slots=True)
class Asset:
    family: str
    digest: str
    extension: str
    filename: str
    title: str
    media_type: str
    url: str
    size: int

    @property
    def basename(self) -> str:
        return _basename(self.digest, self.extension)


def _basename(digest: str, extension: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{64}\.[a-z0-9]{1,10}", digest + extension):
        raise ValueError("Invalid managed media path")
    return digest + extension


def download_path(root: Path, url: str) -> Path:
    match = re.search(r"\.[a-zA-Z0-9]{1,8}$", urlsplit(url).path)
    return root / (sha256(url.encode()).hexdigest() + (match[0].lower() if match else ".media"))


def _direct_path(root: Path, url: str) -> Path | None:
    try:
        return download_path(root, url) if valid_url(url) else None
    except ValueError:
        return None


def _available(path: Path) -> os.stat_result | None:
    try:
        if path.parent.is_symlink() or path.parent.is_junction():
            return None
        info = path.lstat()
        return info if S_ISREG(info.st_mode) and info.st_size else None
    except OSError:
        return None


def _verified(path: Path, checksum: str, size: int | None = None) -> os.stat_result | None:
    """Hash a stable regular file without holding a SQLite transaction or playback lock."""
    before = _available(path)
    if not before or (size is not None and before.st_size != size):
        return None
    try:
        with path.open("rb") as stream:
            if not os.path.samestat(before, os.fstat(stream.fileno())):
                return None
            if file_digest(stream, lambda: md5(usedforsecurity=False)).hexdigest() != checksum:
                return None
    except OSError:
        return None
    after = _available(path)
    if (
        not after
        or not os.path.samestat(before, after)
        or before.st_mtime_ns != after.st_mtime_ns
        or before.st_size != after.st_size
    ):
        return None
    return after


@dataclass(frozen=True, slots=True)
class MediaCatalog:
    database: Path

    @property
    def downloads(self) -> Path:
        return self.database.parent / "media"

    @property
    def images(self) -> Path:
        return self.database.parent / "media_assets"

    @contextmanager
    def connect(self, *, readonly: bool = False) -> Iterator[sqlite3.Connection]:
        uri = self.database.absolute().as_uri() + ("?mode=ro" if readonly else "?mode=rw")
        with closing(sqlite3.connect(uri, uri=True)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            yield db

    def entries(self, family: str) -> list[Asset]:
        with self.connect() as db:
            return [
                Asset(*row)
                for row in db.execute(f"SELECT {_COLUMNS} FROM media_assets WHERE family=?", (family,))
            ]

    def get(self, family: str, digest: str) -> Asset | None:
        with self.connect() as db:
            row = db.execute(
                f"SELECT {_COLUMNS} FROM media_assets WHERE family=? AND digest=?", (family, digest)
            ).fetchone()
            return Asset(*row) if row else None

    def register_images(self, images: list[tuple[str, str, str, int]]) -> dict[str, Asset]:
        """Commit stable names before publishing bytes or retiring migration inputs."""
        with self.connect() as db:
            db.executemany(
                """INSERT INTO media_assets(family,digest,extension,filename,title,media_type,url,size)
                VALUES('image',?,?,?,?,'image','',?)
                ON CONFLICT(family,digest) DO UPDATE SET size=max(size,excluded.size),
                title=CASE WHEN title='' THEN excluded.title ELSE title END""",
                (
                    (digest, Path(filename).suffix.lower(), filename, title, size)
                    for digest, filename, title, size in images
                ),
            )
            keys = tuple(image[0] for image in images)
            placeholders = ",".join("?" for _ in keys)
            return {
                row[1]: Asset(*row)
                for row in db.execute(
                    f"SELECT {_COLUMNS} FROM media_assets WHERE family='image' AND digest IN ({placeholders})",
                    keys,
                )
            }

    def cached_paths(self, urls: Iterable[str]) -> dict[str, str]:
        """Resolve a batch without hashing files, writing metadata or trusting missing binaries."""
        root = self.downloads
        direct = {url: target for url in dict.fromkeys(urls) if (target := _direct_path(root, url))}
        if not direct:
            return {}
        paths: dict[str, str] = {}
        files: dict[Path, os.stat_result | None] = {}
        try:
            with self.connect(readonly=True) as db:
                for batch in batched(direct, 400, strict=False):
                    values = ",".join("(?,?)" for _ in batch)
                    rows = db.execute(
                        f"""WITH requested(url,digest) AS (VALUES {values})
                        SELECT r.url,a.digest,a.extension,a.size,d.modified FROM requested r
                        LEFT JOIN download_aliases d ON d.url=r.url
                        LEFT JOIN media_assets a ON a.family='download' AND a.digest=coalesce(d.digest,r.digest)""",
                        tuple(value for url in batch for value in (url, direct[url].stem)),
                    ).fetchall()
                    for url, digest, extension, size, modified in rows:
                        path = root / _basename(digest, extension) if digest else direct[url]
                        if path not in files:
                            files[path] = _available(path)
                        info = files[path]
                        if (
                            info
                            and (size is None or info.st_size == size)
                            and (modified is None or info.st_mtime_ns == modified)
                        ):
                            paths[url] = str(path)
        except sqlite3.Error:
            # A locked or unavailable catalog cannot establish a cross-URL identity.
            return {url: str(path) for url, path in direct.items() if _available(path)}
        return paths

    def cached_path(self, url: str) -> str:
        return self.cached_paths((url,)).get(url, "")

    def record_download(
        self,
        path: Path,
        size: int,
        url: str = "",
        *,
        title: str = "",
        checksum: str = "",
        modified: int | None = None,
    ) -> None:
        """Register a completed transfer before publication. The caller verified its checksum."""
        checksum = checksum.lower()
        if checksum and (not url or not re.fullmatch("[0-9a-f]{32}", checksum)):
            raise ValueError("Invalid download checksum")
        if path.parent != self.downloads or (url and _direct_path(self.downloads, url) != path):
            raise ValueError("Invalid download identity")
        filename = Path(unquote(urlsplit(url).path)).name if url else ""
        with self.connect() as db:
            row = (
                db.execute(
                    """SELECT title,media_type FROM media_nodes
                WHERE path<>'' AND path=? AND media_type IN ('video','audio')
                ORDER BY profile_id,context,id LIMIT 1""",
                    (url,),
                ).fetchone()
                if url
                else None
            )
            tree_title, kind = row or ("", media_type(path.suffix))
            db.execute(
                """INSERT INTO media_assets(family,digest,extension,filename,title,media_type,url,size)
                VALUES ('download',?,?,?,?,?,?,?)
                ON CONFLICT(family,digest) DO UPDATE SET size=excluded.size,
                filename=CASE WHEN filename='' THEN excluded.filename ELSE filename END,
                title=CASE WHEN title='' THEN excluded.title ELSE title END,
                media_type=CASE WHEN media_type='' THEN excluded.media_type ELSE media_type END,
                url=CASE WHEN url='' THEN excluded.url ELSE url END""",
                (path.stem, path.suffix, filename, title.strip() or tree_title, kind, url, size),
            )

            db.execute(
                "DELETE FROM download_aliases WHERE (digest=? AND checksum<>?) OR url=?",
                (path.stem, checksum, url),
            )
            if checksum:
                db.execute(
                    "INSERT INTO download_aliases(url,digest,checksum,modified) VALUES(?,?,?,?)",
                    (url, path.stem, checksum, modified),
                )

    def fill_download_title(self, digest: str, title: str) -> None:
        """Enrich a known file without changing its verified URL mappings."""
        with self.connect() as db:
            _fill_title(db, digest, title)

    def resolve_download(self, url: str, checksum: str = "", title: str = "") -> str:
        """Worker-only lookup. A matching label or URL suffix never proves equivalence."""
        direct = _direct_path(self.downloads, url)
        if not direct:
            return ""
        title = title.strip()
        checksum = checksum.lower()
        if not checksum:
            local = self.cached_path(url)
            if local and title:
                self.fill_download_title(Path(local).stem, title)
            return local
        if not re.fullmatch("[0-9a-f]{32}", checksum):
            return ""

        # Only the same URL may reuse a verified fingerprint. A new alias always
        # requires a byte check, even when the provider reports the same checksum.
        with self.connect(readonly=True) as db:
            candidates = db.execute(
                """SELECT a.digest,a.extension,a.size,a.title,max(CASE WHEN d.url=? THEN d.modified END)
                FROM download_aliases d JOIN media_assets a USING(family,digest)
                WHERE d.checksum=? GROUP BY a.digest""",
                (url, checksum),
            ).fetchall()
        for digest, extension, size, saved_title, modified in candidates:
            if modified is None:
                continue
            path = self.downloads / _basename(digest, extension)
            info = _available(path)
            if info and info.st_size == size and info.st_mtime_ns == modified:
                if title and not saved_title:
                    self.fill_download_title(digest, title)
                return str(path)

        if info := _verified(direct, checksum):
            self.record_download(
                direct, info.st_size, url, title=title, checksum=checksum, modified=info.st_mtime_ns
            )
            return str(direct)

        for digest, extension, size, _, _ in candidates:
            if digest == direct.stem:
                continue
            path = self.downloads / _basename(digest, extension)
            verified = _verified(path, checksum, size)
            if not verified:
                continue
            with self.connect() as db:
                # Deletion or replacement may have retired this checksum during the read.
                registered = db.execute(
                    """INSERT INTO download_aliases(url,digest,checksum,modified)
                    SELECT ?,?,?,? WHERE EXISTS (
                        SELECT 1 FROM download_aliases WHERE digest=? AND checksum=?
                    ) ON CONFLICT(url) DO UPDATE SET
                    digest=excluded.digest,checksum=excluded.checksum,modified=excluded.modified""",
                    (url, digest, checksum, verified.st_mtime_ns, digest, checksum),
                )
                if registered.rowcount:
                    _fill_title(db, digest, title)
                    return str(path)
        return ""

    def forget(self, family: str, digests: list[str]) -> None:
        if digests:
            with self.connect() as db:
                db.executemany(
                    "DELETE FROM media_assets WHERE family=? AND digest=?", ((family, d) for d in digests)
                )


def _fill_title(db: sqlite3.Connection, digest: str, title: str) -> None:
    if title:
        db.execute(
            "UPDATE media_assets SET title=? WHERE family='download' AND digest=? AND title=''",
            (title, digest),
        )


def media_type(extension: str) -> str:
    return MEDIA_TYPES.get(extension, "")
