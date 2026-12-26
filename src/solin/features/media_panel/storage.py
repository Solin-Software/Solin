"""Group expansion chosen in the media panel, stored apart from the tree it starts from."""

import sqlite3
from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class GroupCommand:
    """Read the groups of a context, or record the state of one when a key is given."""

    profile: str
    context: str
    key: str = ""
    collapsed: bool = False


@dataclass(frozen=True, slots=True)
class GroupResult:
    command: GroupCommand
    collapsed: dict[str, bool] = field(default_factory=dict)


def create_tables(db: sqlite3.Connection) -> None:
    # Follow the node, so removing a group, playlist or meeting leaves nothing behind.
    db.execute("""
        CREATE TABLE IF NOT EXISTS media_panel_groups (
            profile_id TEXT NOT NULL,
            context TEXT NOT NULL,
            id TEXT NOT NULL,
            collapsed INTEGER NOT NULL CHECK (collapsed IN (0, 1)),
            PRIMARY KEY (profile_id, context, id),
            FOREIGN KEY (profile_id, context, id)
                REFERENCES media_nodes(profile_id, context, id) ON DELETE CASCADE
        ) STRICT
    """)


def execute(db: sqlite3.Connection, command: GroupCommand) -> GroupResult:
    """Run inside the caller's transaction. A group removed meanwhile is ignored."""
    scope = command.profile, command.context
    if command.key:
        db.execute(
            "INSERT INTO media_panel_groups (profile_id, context, id, collapsed) "
            "SELECT profile_id, context, id, ? FROM media_nodes WHERE profile_id = ? AND context = ? AND id = ? "
            "ON CONFLICT(profile_id, context, id) DO UPDATE SET collapsed = excluded.collapsed",
            (command.collapsed, *scope, command.key),
        )
        return GroupResult(command)
    # A group opens as the tree shows it the first time. The two states are independent afterwards.
    db.execute(
        "INSERT INTO media_panel_groups (profile_id, context, id, collapsed) "
        "SELECT profile_id, context, id, collapsed FROM media_nodes "
        "WHERE profile_id = ? AND context = ? AND kind IN ('section', 'subsection') "
        "ON CONFLICT(profile_id, context, id) DO NOTHING",
        scope,
    )
    rows = db.execute(
        "SELECT id, collapsed FROM media_panel_groups WHERE profile_id = ? AND context = ?", scope
    )
    return GroupResult(command, {key: bool(collapsed) for key, collapsed in rows})
