"""Ordered control bindings and outgoing actions owned by a profile."""

import sqlite3
from dataclasses import fields

from ..automations.model import Automation, Binding, Rule

_DEFAULTS = Automation()


def upgrade(db: sqlite3.Connection) -> None:
    if db.execute(
        "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='automation_preferences'"
    ).fetchone():
        return
    # Preview shortcuts and event rules were demonstrations, never authorized hardware actions.
    db.execute("DROP TABLE IF EXISTS bindings")
    db.execute("DROP TABLE IF EXISTS event_rules")
    db.execute("""
        CREATE TABLE automation_preferences (
            profile_id TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
            setting TEXT NOT NULL CHECK(setting IN ('background', 'enabled')),
            value INTEGER NOT NULL CHECK(value IN (0, 1)),
            PRIMARY KEY(profile_id, setting)
        ) STRICT
    """)
    db.execute("""
        CREATE TABLE bindings (
            profile_id TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
            position INTEGER PRIMARY KEY,
            id TEXT NOT NULL CHECK(length(trim(id)) > 0),
            action TEXT NOT NULL CHECK(length(action) > 0),
            sequence TEXT NOT NULL CHECK(length(sequence) > 0),
            enabled INTEGER NOT NULL CHECK(enabled IN (0, 1)),
            UNIQUE(profile_id, id)
        ) STRICT
    """)
    db.execute("CREATE UNIQUE INDEX active_trigger ON bindings(profile_id, sequence) WHERE enabled = 1")
    db.execute("CREATE INDEX binding_order ON bindings(profile_id, position)")
    db.execute("""
        CREATE TABLE event_rules (
            profile_id TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
            position INTEGER PRIMARY KEY,
            id TEXT NOT NULL CHECK(length(trim(id)) > 0),
            event TEXT NOT NULL CHECK(length(event) > 0),
            sequence TEXT NOT NULL,
            enabled INTEGER NOT NULL CHECK(enabled IN (0, 1)),
            kind TEXT NOT NULL CHECK(kind IN ('shortcut', 'usb_relay')),
            relay_on INTEGER NOT NULL CHECK(relay_on IN (0, 1)),
            relay_port TEXT NOT NULL,
            CHECK((kind='shortcut' AND length(sequence)>0 AND relay_on=0 AND relay_port='')
                OR (kind='usb_relay' AND sequence='')),
            UNIQUE(profile_id, id),
            UNIQUE(profile_id, event, kind, sequence, relay_port)
        ) STRICT
    """)
    db.execute("CREATE INDEX event_order ON event_rules(profile_id, position)")


def validate(db: sqlite3.Connection) -> None:
    db.execute("SELECT value FROM automation_preferences LIMIT 0")
    db.execute(
        "SELECT position, action, enabled FROM bindings INDEXED BY active_trigger WHERE enabled=1 LIMIT 0"
    )
    db.execute("SELECT position, enabled, relay_on FROM event_rules LIMIT 0")


def _flag(value: int) -> bool:
    if value not in (0, 1):
        raise ValueError("Invalid automation flag")
    return bool(value)


def preferences(db: sqlite3.Connection, key: str) -> dict[str, bool]:
    return {
        setting: _flag(value)
        for setting, value in db.execute(
            "SELECT setting,value FROM automation_preferences WHERE profile_id=?", (key,)
        )
    }


def load(db: sqlite3.Connection, key: str) -> Automation:
    flags = preferences(db, key)
    bindings = tuple(
        Binding(identity, action, sequence, _flag(enabled))
        for identity, action, sequence, enabled in db.execute(
            "SELECT id,action,sequence,enabled FROM bindings WHERE profile_id=? ORDER BY position", (key,)
        )
    )
    rules = tuple(
        Rule(identity, event, sequence, _flag(enabled), kind, _flag(state), port)
        for identity, event, sequence, enabled, kind, state, port in db.execute(
            "SELECT id,event,sequence,enabled,kind,relay_on,relay_port FROM event_rules "
            "WHERE profile_id=? ORDER BY position",
            (key,),
        )
    )
    return Automation(
        bindings,
        rules,
        flags.get("background", _DEFAULTS.background),
        flags.get("enabled", _DEFAULTS.enabled),
    )


def update(db: sqlite3.Connection, key: str, before: Automation, after: Automation) -> None:
    if before is after:
        return
    for setting, table, old, new in (
        ("background", "bindings", before.bindings, after.bindings),
        ("enabled", "event_rules", before.rules, after.rules),
    ):
        value = getattr(after, setting)
        changed = value != getattr(before, setting)
        if old == new and not changed:
            continue
        # Keep a marker even after deleting the last item. A concurrent flag edit wins over an unchanged flag.
        conflict = "UPDATE SET value=excluded.value" if changed else "NOTHING"
        db.execute(
            "INSERT INTO automation_preferences VALUES(?,?,?) ON CONFLICT(profile_id,setting) DO " + conflict,
            (key, setting, value),
        )
        if old != new:
            _write_rows(db, key, table, old, new)


def _write_rows(
    db: sqlite3.Connection,
    key: str,
    table: str,
    old: tuple[Binding | Rule, ...],
    new: tuple[Binding | Rule, ...],
) -> None:
    # Keep insertion order, including concurrent appends. Release changed triggers before a swap.
    old_ids = {r.id for r in old}
    new_ids = {r.id for r in new}
    expected = [r.id for r in old if r.id in new_ids] + [r.id for r in new if r.id not in old_ids]
    if expected != [r.id for r in new]:
        raise ValueError("Automation entries must retain insertion order")
    columns = tuple(field.name for field in fields(Binding if table == "bindings" else Rule))
    match = " AND ".join(f"{name}=?" for name in columns)
    previous, current = set(old), set(new)
    positions: dict[str, int] = {}
    for item in previous - current:
        row = db.execute(
            f"DELETE FROM {table} WHERE profile_id=? AND {match} RETURNING position",
            (key, *(getattr(item, column) for column in columns)),
        ).fetchone()
        if not row:
            raise ValueError("Automation entry changed in another session")
        positions[item.id] = row[0]
    db.executemany(
        f"INSERT INTO {table}(profile_id,position,{','.join(columns)}) VALUES(?,?,{','.join('?' for _ in columns)})",
        (
            (key, positions.get(item.id), *(getattr(item, column) for column in columns))
            for item in new
            if item not in previous
        ),
    )
