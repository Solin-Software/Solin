"""Short-lived room access in the existing profile database. All operations run on workers."""

import json
import logging
import re
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

from solin.core.hosted_meeting.links import normalize_code
from solin.core.hosted_meeting.meeting_core import clean_count, clean_name

_MAX_AGE_SECONDS = 4 * 60 * 60
_FIELDS = {"device", "secret", "name", "count", "partHolder"}
type _Rows = tuple[dict[str, object], ...]


def upgrade(db: sqlite3.Connection) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS room_admissions (
            profile_id TEXT PRIMARY KEY REFERENCES profiles(id) ON DELETE CASCADE,
            code TEXT NOT NULL,
            saved_at INTEGER NOT NULL CHECK (saved_at >= 0),
            attendees TEXT NOT NULL CHECK (json_valid(attendees) AND json_type(attendees) = 'array')
        ) STRICT
    """)


def validate(db: sqlite3.Connection) -> None:
    db.execute("SELECT code, saved_at, attendees FROM room_admissions LIMIT 0")


def _validate(rows: _Rows) -> None:
    """Reject the entire snapshot if any entry cannot round-trip through MeetingCore."""
    devices: set[str] = set()
    for row in rows:
        if not isinstance(row, dict) or row.keys() != _FIELDS:
            raise ValueError("Invalid admission fields")
        device, secret, name, count = row["device"], row["secret"], row["name"], row["count"]
        if (
            not isinstance(device, str)
            or not device.strip()
            or device in devices
            or not isinstance(secret, str)
            or not re.fullmatch("[a-f0-9]{64}", secret)
            or not isinstance(name, str)
            or not name
            or name != clean_name(name)
            or type(count) is not int
            or clean_count(count) is None
            or type(row["partHolder"]) is not bool
        ):
            raise ValueError("Invalid admission")
        devices.add(device)


class AdmissionRepository:
    """One recovery record per profile. Never create or initialize a replacement database."""

    def __init__(self, database: Path, profile_id: str, *, clock: Callable[[], float] = time.time) -> None:
        self._database = database
        self._profile_id = profile_id
        self._clock = clock

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._database.absolute().as_uri() + "?mode=rw", uri=True)

    def load(self, code: str) -> _Rows:
        if normalize_code(code) != code:
            return ()
        try:
            now = int(self._clock())
            with closing(self._connect()) as db:
                row = db.execute(
                    """SELECT attendees FROM room_admissions
                       WHERE profile_id = ? AND code = ? AND saved_at > ? AND saved_at <= ?""",
                    (self._profile_id, code, now - _MAX_AGE_SECONDS, now),
                ).fetchone()
            if row is None:
                return ()
            data = json.loads(row[0])
            if not isinstance(data, list):
                return ()
            records = tuple(data)
            _validate(records)
            return records
        except (sqlite3.Error, OSError, ValueError, RecursionError):
            logging.getLogger(__name__).warning("Room admissions could not be restored")
            return ()

    def save(self, code: str, rows: _Rows) -> None:
        if not rows:
            self.clear()
            return
        if normalize_code(code) != code:
            raise ValueError("Invalid room code")
        _validate(rows)
        payload = json.dumps(rows, separators=(",", ":"))
        with closing(self._connect()) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute(
                """INSERT INTO room_admissions (profile_id, code, saved_at, attendees)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(profile_id) DO UPDATE SET
                   code=excluded.code, saved_at=excluded.saved_at, attendees=excluded.attendees""",
                (self._profile_id, code, int(self._clock()), payload),
            )

    def clear(self) -> None:
        with closing(self._connect()) as db, db:
            db.execute("DELETE FROM room_admissions WHERE profile_id = ?", (self._profile_id,))
