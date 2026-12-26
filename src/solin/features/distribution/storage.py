"""Application-wide channel and per-profile inbox. Accessed on a serial worker."""

import sqlite3
from contextlib import closing
from dataclasses import asdict, dataclass
from pathlib import Path
from uuid import uuid4

from solin.core.external_links import action_url
from solin.core.releases.version import ReleaseVersion
from solin.version import VERSION

from .notices import LIMIT, Notice


def upgrade(db: sqlite3.Connection) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS distribution (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1),
        installation TEXT NOT NULL,
        beta INTEGER NOT NULL CHECK(beta IN (0,1)),
        history_beta INTEGER NOT NULL CHECK(history_beta IN (0,1)),
        last_version TEXT NOT NULL
    ) STRICT""")
    db.execute("""CREATE TABLE IF NOT EXISTS notices (
        sequence INTEGER PRIMARY KEY,
        profile_id TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
        key TEXT NOT NULL, severity TEXT NOT NULL, title TEXT NOT NULL, detail TEXT NOT NULL,
        url TEXT NOT NULL, label TEXT NOT NULL, seen INTEGER NOT NULL DEFAULT 0,
        UNIQUE(profile_id, key)
    ) STRICT""")


@dataclass(frozen=True, slots=True)
class Options:
    installation: str
    beta: bool
    history_beta: bool
    upgraded: bool = False


def _initialize(db: sqlite3.Connection) -> None:
    """Let the installed version choose the first channel. Later versions keep the saved one."""
    version = ReleaseVersion.parse(VERSION)
    if version is None:
        raise ValueError("Invalid application version")
    db.execute(
        "INSERT OR IGNORE INTO distribution VALUES (1,?,?,0,?)", (uuid4().hex, version.is_beta, VERSION)
    )


def enable_beta(db: sqlite3.Connection) -> None:
    """Join the caller's transaction."""
    _initialize(db)
    db.execute("UPDATE distribution SET beta=1 WHERE singleton=1")


def settings(path: Path, *, beta: bool | None = None, history: bool | None = None) -> Options:
    with closing(sqlite3.connect(path)) as db, db:
        _initialize(db)
        installation, channel, show, last = db.execute(
            "SELECT installation, beta, history_beta, last_version FROM distribution WHERE singleton=1"
        ).fetchone()
        current = Options(
            installation,
            bool(channel) if beta is None else beta,
            bool(show) if history is None else history,
            last != VERSION,
        )
        if current.upgraded or beta is not None or history is not None:
            db.execute(
                "UPDATE distribution SET beta=?, history_beta=?, last_version=? WHERE singleton=1",
                (current.beta, current.history_beta, VERSION),
            )
        return current


def inbox(
    path: Path, profile: str, *, incoming: tuple[Notice, ...] = (), read: tuple[str, ...] = ()
) -> list[dict]:
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.row_factory = sqlite3.Row
        if incoming:
            db.executemany(
                """INSERT INTO notices(profile_id,key,severity,title,detail,url,label)
                VALUES (:profile,:key,:severity,:title,:detail,:url,:label)
                ON CONFLICT(profile_id,key) DO UPDATE SET severity=excluded.severity,title=excluded.title,
                    detail=excluded.detail,url=excluded.url,label=excluded.label""",
                (dict(profile=profile, **asdict(item)) for item in reversed(incoming)),
            )
            db.execute(
                """DELETE FROM notices WHERE profile_id=? AND sequence NOT IN (
                SELECT sequence FROM notices WHERE profile_id=? ORDER BY sequence DESC LIMIT ?)""",
                (profile, profile, LIMIT),
            )
        if read:
            db.executemany(
                "UPDATE notices SET seen=1 WHERE profile_id=? AND key=?", ((profile, key) for key in read)
            )
        rows = db.execute(
            """SELECT key,severity,title,detail,url,label,seen FROM notices
                              WHERE profile_id=? ORDER BY sequence DESC""",
            (profile,),
        )
        return [dict(dict(row), url=action_url(row["url"])) for row in rows]
