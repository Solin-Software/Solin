"""Schema and structural checks for the application-owned SQLite database."""

import sqlite3

from solin.core.media.catalog import create_catalog, create_download_aliases, validate_catalog
from solin.features.distribution import storage as distribution
from solin.features.linked_folders.storage import create_tables

from ..bible import storage as bible
from ..media_panel import storage as media_panel
from ..meetings import storage as meetings
from ..music import storage as music
from ..videos import storage as videos
from . import admissions, automation, obs, remote, room
from .model import (
    BIBLE_DEFAULT_REFERENCE,
    BIBLE_DEFAULT_THEME,
    BIBLE_FAMILY_LIMIT,
    BIBLE_REFERENCES,
    BIBLE_SCALE_DEFAULT,
    BIBLE_SCALE_MAX,
    BIBLE_SCALE_MIN,
    BIBLE_THEMES,
)

_VERSION = 51
_SCHEDULES = """
CREATE TABLE schedules (
    profile_id TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('midweek', 'weekend')),
    day INTEGER NOT NULL CHECK (day BETWEEN 0 AND 6),
    time TEXT NOT NULL CHECK (time GLOB '[0-2][0-9]:[0-5][0-9]' AND time < '24:00'),
    PRIMARY KEY (profile_id, kind)
) STRICT;
"""
_IMPORTS = """
CREATE TABLE legacy_profiles (
    source_id TEXT PRIMARY KEY,
    profile_id TEXT UNIQUE REFERENCES profiles(id) ON DELETE SET NULL,
    revision INTEGER NOT NULL CHECK (revision > 0)
) STRICT;
"""
_PROFILE_SCHEMA = (
    """
CREATE TABLE profiles (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 80),
    name_key TEXT NOT NULL UNIQUE,
    language TEXT NOT NULL CHECK (language IN ('', 'en_US', 'pt_BR')),
    theme INTEGER NOT NULL CHECK (theme IN (0, 1, 2)),
    volume REAL NOT NULL CHECK (volume BETWEEN 0 AND 1),
    rate REAL NOT NULL CHECK (rate IN (0.5, 0.75, 1, 1.25, 1.5, 2)),
    play_order INTEGER NOT NULL CHECK (play_order IN (0, 1, 2)),
    loop INTEGER NOT NULL CHECK (loop IN (0, 1))
) STRICT;
""",
    _SCHEDULES,
    _IMPORTS,
)
_TREE_SCHEMA = (
    """
CREATE TABLE media_trees (
    profile_id TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
    context TEXT NOT NULL CHECK (length(trim(context)) > 0),
    revision INTEGER NOT NULL CHECK (revision > 0),
    PRIMARY KEY (profile_id, context)
) STRICT;
""",
    """
CREATE TABLE media_nodes (
    profile_id TEXT NOT NULL,
    context TEXT NOT NULL,
    id TEXT NOT NULL CHECK (length(id) > 0),
    parent_id TEXT,
    previous_id TEXT,
    kind TEXT NOT NULL CHECK (kind IN ('section', 'subsection', 'marker', 'media')),
    title TEXT NOT NULL CHECK (length(trim(title)) > 0),
    color TEXT NOT NULL,
    collapsed INTEGER NOT NULL CHECK (collapsed IN (0, 1)),
    path TEXT NOT NULL,
    media_type TEXT NOT NULL CHECK (media_type IN ('', 'image', 'audio', 'video')),
    duration INTEGER NOT NULL CHECK (duration >= 0),
    PRIMARY KEY (profile_id, context, id),
    UNIQUE (profile_id, context, previous_id),
    FOREIGN KEY (profile_id, context) REFERENCES media_trees(profile_id, context) ON DELETE CASCADE,
    FOREIGN KEY (profile_id, context, parent_id)
        REFERENCES media_nodes(profile_id, context, id) ON DELETE CASCADE,
    FOREIGN KEY (profile_id, context, previous_id)
        REFERENCES media_nodes(profile_id, context, id)
) STRICT;
""",
    "CREATE INDEX media_children ON media_nodes(profile_id, context, parent_id)",
)


_TIMER_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS timer_state (
        profile_id TEXT PRIMARY KEY REFERENCES profiles(id) ON DELETE CASCADE,
        revision INTEGER NOT NULL DEFAULT 0 CHECK (revision >= 0),
        pacing_mode TEXT CHECK (pacing_mode IN ('off', 'monitor', 'automatic')),
        visible INTEGER CHECK (visible IN (0, 1)),
        last_meeting_type TEXT CHECK (last_meeting_type IN ('midweek', 'weekend'))
    ) STRICT
    """,
    """
    CREATE TABLE IF NOT EXISTS timer_clock (
        profile_id TEXT PRIMARY KEY REFERENCES profiles(id) ON DELETE CASCADE,
        mode TEXT NOT NULL,
        analog_style TEXT NOT NULL,
        hour_format_24h INTEGER NOT NULL CHECK (hour_format_24h IN (0, 1)),
        show_ampm INTEGER NOT NULL CHECK (show_ampm IN (0, 1)),
        show_seconds INTEGER NOT NULL CHECK (show_seconds IN (0, 1)),
        direction TEXT NOT NULL,
        part_timer_display TEXT NOT NULL,
        text_scale_pct INTEGER NOT NULL CHECK (text_scale_pct BETWEEN 10 AND 100),
        freeze_seconds INTEGER NOT NULL CHECK (freeze_seconds BETWEEN 0 AND 30)
    ) STRICT
    """,
    """
    CREATE TABLE IF NOT EXISTS timer_countdown (
        profile_id TEXT PRIMARY KEY REFERENCES profiles(id) ON DELETE CASCADE,
        presentation TEXT NOT NULL,
        enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)),
        lead_seconds INTEGER NOT NULL
    ) STRICT
    """,
    """
    CREATE TABLE IF NOT EXISTS timer_schedules (
        id INTEGER PRIMARY KEY,
        profile_id TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
        week_monday TEXT,
        meeting_type TEXT CHECK (meeting_type IN ('midweek', 'weekend')),
        assignment_setup TEXT,
        workbook_title_language TEXT,
        custom_id TEXT,
        title TEXT,
        revision INTEGER CHECK (revision >= 0),
        start_time TEXT, end_time TEXT, untracked_seconds INTEGER, closing_seconds INTEGER,
        boundary_epoch REAL, completed_projection_epoch REAL,
        start_epoch INTEGER, end_epoch INTEGER, run_untracked_seconds INTEGER, run_closing_seconds INTEGER,
        CHECK ((week_monday IS NOT NULL AND meeting_type IS NOT NULL AND assignment_setup IS NOT NULL
                AND custom_id IS NULL AND title IS NULL AND revision IS NULL)
            OR (week_monday IS NULL AND meeting_type IS NULL AND assignment_setup IS NULL
                AND custom_id IS NOT NULL AND title IS NOT NULL AND revision IS NOT NULL)),
        UNIQUE (profile_id, week_monday, meeting_type),
        UNIQUE (profile_id, custom_id)
    ) STRICT
    """,
    """
    CREATE TABLE IF NOT EXISTS timer_selection (
        profile_id TEXT PRIMARY KEY REFERENCES profiles(id) ON DELETE CASCADE,
        custom_id TEXT,
        FOREIGN KEY (profile_id, custom_id) REFERENCES timer_schedules(profile_id, custom_id) ON DELETE CASCADE
    ) STRICT
    """,
    """
    CREATE TABLE IF NOT EXISTS timer_entries (
        schedule_id INTEGER NOT NULL REFERENCES timer_schedules(id) ON DELETE CASCADE,
        position INTEGER NOT NULL CHECK (position >= 0),
        id TEXT NOT NULL CHECK (length(id) > 0),
        title TEXT NOT NULL,
        icon TEXT, color TEXT,
        section TEXT, kind TEXT, planned_seconds INTEGER,
        state TEXT CHECK (state IN ('idle', 'running', 'stopped')),
        started_at_epoch REAL, first_started_epoch REAL, accumulated_seconds REAL,
        title_override TEXT, workbook_title TEXT,
        exclude_from_numbering INTEGER CHECK (exclude_from_numbering IN (0, 1)),
        adjustment_weight INTEGER, actual_started_epoch REAL, actual_stopped_epoch REAL, run_target_seconds INTEGER,
        CHECK ((icon IS NOT NULL AND kind IS NULL AND section IS NULL)
            OR (icon IS NULL AND kind IS NOT NULL AND state IS NOT NULL AND planned_seconds IS NOT NULL
                AND (state = 'running') = (started_at_epoch IS NOT NULL)
                AND accumulated_seconds IS NOT NULL AND accumulated_seconds >= 0
                AND adjustment_weight IS NOT NULL
                AND exclude_from_numbering IS NOT NULL)),
        PRIMARY KEY (schedule_id, position),
        UNIQUE (schedule_id, id)
    ) STRICT
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS timer_running ON timer_entries(schedule_id) WHERE state = 'running'",
    """
    CREATE TABLE IF NOT EXISTS timer_transitions (
        schedule_id INTEGER NOT NULL REFERENCES timer_schedules(id) ON DELETE CASCADE,
        frozen INTEGER NOT NULL CHECK (frozen IN (0, 1)),
        part_id TEXT NOT NULL,
        seconds INTEGER NOT NULL CHECK (seconds >= 0),
        PRIMARY KEY (schedule_id, frozen, part_id)
    ) STRICT
    """,
    """
    CREATE TABLE IF NOT EXISTS timer_reached (
        schedule_id INTEGER NOT NULL REFERENCES timer_schedules(id) ON DELETE CASCADE,
        part_id TEXT NOT NULL,
        PRIMARY KEY (schedule_id, part_id)
    ) STRICT
    """,
)

# Unique keys are part of the write contract, including assignment conflicts.
_UNIQUE_KEYS = {
    "source_imports": {("source",)},
    "notices": {("profile_id", "key")},
    "distribution": set(),
    "bible_books": {("language", "book")},
    "bible_recordings": {("language", "book", "chapter")},
    "bible_markers": {("recording_id", "position")},
    "bible_fonts": {("profile_id", "theme")},
    "bible_theme_libraries": {("profile_id",)},
    "music_collections": {("language", "kind", "video", "signing")},
    "music_tracks": {("collection_id", "position"), ("collection_id", "track_key")},
    "music_variants": {("collection_id", "position", "height")},
    "background_song_preferences": {("profile_id", "setting")},
    "zoom_preferences": {("profile_id", "setting")},
    "timer_state": {("profile_id",)},
    "timer_clock": {("profile_id",)},
    "timer_countdown": {("profile_id",)},
    "timer_selection": {("profile_id",)},
    "timer_schedules": {("profile_id", "custom_id"), ("profile_id", "week_monday", "meeting_type")},
    "timer_entries": {("schedule_id", "position"), ("schedule_id", "id")},
    "timer_transitions": {("schedule_id", "frozen", "part_id")},
    "timer_reached": {("schedule_id", "part_id")},
    "recording_journal": {("staging",)},
    "scene_recording": {("profile_id",)},
    "scene_operator": {("profile_id", "kind", "key")},
    "scene_workspaces": {("profile_id",)},
    "scene_collections": {("profile_id", "id")},
    "profiles": {("id",), ("name_key",)},
    "yeartext_cache": {("year", "language")},
    "yeartext_overrides": {("profile_id", "year", "language")},
    "monitor_allocations": {("profile_id", "screen_key")},
    "schedules": {("profile_id", "kind")},
    "remote_codes": {("code",), ("profile_id",)},
    "remote_preferences": {("profile_id",)},
    "room_preferences": {("profile_id",)},
    "room_admissions": {("profile_id",)},
    "composition_libraries": {("profile_id",)},
    "legacy_profiles": {("source_id",), ("profile_id",)},
    "automation_preferences": {("profile_id", "setting")},
    "obs_preferences": {("profile_id",)},
    "window_placements": {("profile_id",)},
    "bindings": {("profile_id", "id")},
    "event_rules": {("profile_id", "id"), ("profile_id", "event", "kind", "sequence", "relay_port")},
    "playlists": {("profile_id", "context"), ("profile_id", "name_key")},
    "linked_documents": {("profile_id", "context")},
    "media_trees": {("profile_id", "context")},
    "media_nodes": {("profile_id", "context", "id"), ("profile_id", "context", "previous_id")},
    "media_panel_groups": {("profile_id", "context", "id")},
}


def initialize(db: sqlite3.Connection) -> None:
    db.execute("PRAGMA foreign_keys = ON")
    if db.execute("PRAGMA user_version").fetchone()[0] != _VERSION:
        with db:
            db.execute("BEGIN IMMEDIATE")
            # Another instance may have finished the upgrade while we waited.
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                if db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone():
                    raise sqlite3.DatabaseError("Unknown profile database")
                for statement in _PROFILE_SCHEMA:
                    db.execute(statement)
                version = 1
            if version == 1:
                for statement in _TREE_SCHEMA:
                    db.execute(statement)
                version = 2
            if version == 2:
                db.execute(
                    "ALTER TABLE profiles ADD COLUMN meetings_auto_download INTEGER NOT NULL "
                    "DEFAULT 0 CHECK (meetings_auto_download IN (0, 1))"
                )
                db.execute(
                    "ALTER TABLE profiles ADD COLUMN media_language TEXT NOT NULL DEFAULT '' "
                    "CHECK (media_language NOT GLOB '*[^A-Za-z0-9_-]*')"
                )
                db.execute("ALTER TABLE media_nodes ADD COLUMN artwork TEXT NOT NULL DEFAULT ''")
                meetings.create_v3(db)
                version = 3
            if version == 3:
                meetings.upgrade_to_v4(db)
                version = 4
            if version == 4:
                meetings.upgrade_to_v5(db)
                version = 5
            if version == 5:
                create_catalog(db)
                version = 6
            if version == 6:
                meetings.upgrade_to_v7(db)
                version = 7
            if version == 7:
                if "browser_zoom" not in {row[1] for row in db.execute("PRAGMA table_info(profiles)")}:
                    db.execute(
                        "ALTER TABLE profiles ADD COLUMN browser_zoom REAL NOT NULL "
                        "DEFAULT 1.0 CHECK (browser_zoom BETWEEN 0.25 AND 5.0)"
                    )
                version = 8
            if version == 8:
                # Keep dependent rows intact. Supported locales belong to the installed catalogs.
                db.execute(
                    "ALTER TABLE profiles ADD COLUMN interface_locale TEXT NOT NULL DEFAULT '' "
                    "CHECK (interface_locale = '' OR (interface_locale GLOB '??*_??*' "
                    "AND interface_locale NOT GLOB '*[^A-Za-z0-9_]*'))"
                )
                db.execute("UPDATE profiles SET interface_locale = language")
                db.execute("ALTER TABLE profiles DROP COLUMN language")
                db.execute("ALTER TABLE profiles RENAME COLUMN interface_locale TO language")
                version = 9
            if version == 9:
                columns = {row[1] for row in db.execute("PRAGMA table_info(profiles)")}
                for field in ("match_projection_aspect", "constrain_to_frame"):
                    if field not in columns:
                        db.execute(
                            f"ALTER TABLE profiles ADD COLUMN {field} INTEGER NOT NULL "
                            f"DEFAULT 0 CHECK ({field} IN (0, 1))"
                        )
                version = 10
            if version == 10:
                columns = {row[1] for row in db.execute("PRAGMA table_info(media_nodes)")}
                for field, default in (("framing_zoom", 1), ("framing_x", 0), ("framing_y", 0)):
                    if field not in columns:
                        zoom = "CHECK (framing_zoom BETWEEN 0.1 AND 10)" if field == "framing_zoom" else ""
                        db.execute(
                            f"ALTER TABLE media_nodes ADD COLUMN {field} REAL NOT NULL DEFAULT {default} "
                            f"CHECK ({field} = {default} OR (kind = 'media' AND media_type = 'image')) {zoom}"
                        )
                meetings.upgrade_to_v11(db)
                version = 11
            if version == 11:
                db.execute("""
                    CREATE TABLE IF NOT EXISTS monitor_allocations (
                        profile_id TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
                        screen_key TEXT NOT NULL CHECK (length(trim(screen_key)) > 0),
                        owner TEXT NOT NULL CHECK (owner IN ('off', 'timer')),
                        PRIMARY KEY (profile_id, screen_key)
                    ) STRICT
                """)
                version = 12
            if version == 12:
                db.execute("""
                    CREATE TABLE IF NOT EXISTS yeartext_cache (
                        year INTEGER NOT NULL CHECK (year BETWEEN 1 AND 9999),
                        language TEXT NOT NULL CHECK (length(language) > 0),
                        quote TEXT NOT NULL CHECK (length(trim(quote)) > 0),
                        reference TEXT NOT NULL,
                        PRIMARY KEY (year, language)
                    ) STRICT
                """)
                db.execute("""
                    CREATE TABLE IF NOT EXISTS yeartext_overrides (
                        profile_id TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
                        year INTEGER NOT NULL CHECK (year BETWEEN 1 AND 9999),
                        language TEXT NOT NULL CHECK (length(language) > 0),
                        quote TEXT NOT NULL CHECK (length(trim(quote)) > 0),
                        reference TEXT NOT NULL,
                        PRIMARY KEY (profile_id, year, language)
                    ) STRICT
                """)
                version = 13
            if version == 13:
                db.execute("""
                    CREATE TABLE IF NOT EXISTS scene_workspaces (
                        profile_id TEXT PRIMARY KEY REFERENCES profiles(id) ON DELETE CASCADE,
                        revision INTEGER NOT NULL CHECK (revision > 0),
                        catalog TEXT NOT NULL
                    ) STRICT
                """)
                db.execute("""
                    CREATE TABLE IF NOT EXISTS scene_collections (
                        profile_id TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
                        id TEXT NOT NULL CHECK (length(id) > 0),
                        document TEXT NOT NULL,
                        PRIMARY KEY (profile_id, id)
                    ) STRICT
                """)
                version = 14
            if version == 14:
                db.execute("""
                    CREATE TABLE IF NOT EXISTS scene_operator (
                        profile_id TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
                        kind TEXT NOT NULL CHECK (kind IN ('dock', 'windows', 'pictures')),
                        key TEXT NOT NULL,
                        value TEXT NOT NULL,
                        CHECK (CASE WHEN kind = 'dock' THEN key = '' AND value IN ('0','1','2')
                                    ELSE length(key) > 0 END),
                        PRIMARY KEY (profile_id, kind, key)
                    ) STRICT
                """)
                version = 15
            if version == 15:
                db.execute("""
                    CREATE TABLE IF NOT EXISTS scene_recording (
                        profile_id TEXT PRIMARY KEY REFERENCES profiles(id) ON DELETE CASCADE,
                        config TEXT NOT NULL CHECK (json_valid(config))
                    ) STRICT
                """)
                db.execute("""
                    CREATE TABLE IF NOT EXISTS recording_journal (
                        id INTEGER PRIMARY KEY,
                        profile_id TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
                        staging TEXT NOT NULL UNIQUE,
                        destination TEXT NOT NULL
                    ) STRICT
                """)
                db.execute(
                    "CREATE INDEX IF NOT EXISTS recording_journal_profile ON recording_journal(profile_id, id)"
                )
                version = 16
            if version == 16:
                _upgrade_scene_operator(db)
                version = 17
            if version == 17:
                meetings.upgrade_to_v18(db)
                version = 18
            if version == 18:
                for statement in _TIMER_SCHEMA:
                    db.execute(statement)
                version = 19
            if version == 19:
                db.execute("""
                    CREATE TABLE IF NOT EXISTS zoom_preferences (
                        profile_id TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
                        setting TEXT NOT NULL CHECK (setting IN (
                            'enabled', 'mute_during_playback', 'monitoring', 'timer_integration', 'dock'
                        )),
                        value INTEGER NOT NULL CHECK (value IN (0, 1)),
                        PRIMARY KEY (profile_id, setting)
                    ) STRICT
                """)
                version = 20
            if version == 20:
                if "video_quality" not in {row[1] for row in db.execute("PRAGMA table_info(profiles)")}:
                    db.execute(
                        "ALTER TABLE profiles ADD COLUMN video_quality INTEGER NOT NULL DEFAULT 720 "
                        "CHECK (video_quality IN (1080,720,480,360,240,180))"
                    )
                music.create_tables(db)
                create_download_aliases(db)
                version = 21
            if version == 21:
                if "download_sort" not in {row[1] for row in db.execute("PRAGMA table_info(profiles)")}:
                    db.execute(
                        "ALTER TABLE profiles ADD COLUMN download_sort TEXT NOT NULL DEFAULT 'name' "
                        "CHECK (download_sort IN ('name','-name','size','-size','date','-date'))"
                    )
                version = 22
            if version == 22:
                music.upgrade_to_v23(db)
                version = 23
            if version == 23:
                _upgrade_background_song(db)
                version = 24
            if version == 24:
                _upgrade_playlists(db)
                version = 25
            if version == 25:
                if "linked_folder_path" not in {row[1] for row in db.execute("PRAGMA table_info(profiles)")}:
                    db.execute("ALTER TABLE profiles ADD COLUMN linked_folder_path TEXT")
                if not db.execute("SELECT 1 FROM sqlite_schema WHERE name = 'linked_documents'").fetchone():
                    create_tables(db)
                version = 26
            if version == 26:
                # NULL distinguishes an untouched option from a local edit back to its default.
                columns = {row[1] for row in db.execute("PRAGMA table_info(profiles)")}
                for name, definition in {
                    "auto_share": "INTEGER CHECK(auto_share IN (0,1))",
                    "share_hotkey": "TEXT",
                    "share_x": "INTEGER CHECK(share_x BETWEEN -1 AND 2147483647)",
                    "share_y": "INTEGER CHECK(share_y BETWEEN -1 AND 2147483647)",
                    "announce_songs": "INTEGER CHECK(announce_songs IN (0,1))",
                    "start_videos_paused": "INTEGER CHECK(start_videos_paused IN (0,1))",
                }.items():
                    if name not in columns:
                        db.execute(f"ALTER TABLE profiles ADD COLUMN {name} {definition}")
                version = 27
            if version == 27:
                remote.upgrade(db)
                version = 28
            if version == 28:
                db.execute("""
                    CREATE TABLE IF NOT EXISTS composition_libraries (
                        profile_id TEXT PRIMARY KEY REFERENCES profiles(id) ON DELETE CASCADE,
                        revision INTEGER NOT NULL CHECK (revision > 0),
                        library TEXT NOT NULL CHECK (json_valid(library))
                    ) STRICT
                """)
                version = 29
            if version == 29:
                room.upgrade(db)
                version = 30
            if version == 30:
                admissions.upgrade(db)
                version = 31
            if version == 31:
                distribution.upgrade(db)
                version = 32
            if version == 32:
                automation.upgrade(db)
                obs.upgrade(db)
                version = 33
            if version == 33:
                obs.upgrade_to_v34(db)
                version = 34
            if version == 34:
                db.execute("""
                    CREATE TABLE IF NOT EXISTS window_placements (
                        profile_id TEXT PRIMARY KEY REFERENCES profiles(id) ON DELETE CASCADE,
                        screen TEXT NOT NULL,
                        x INTEGER NOT NULL,
                        y INTEGER NOT NULL,
                        width INTEGER NOT NULL CHECK (width > 0),
                        height INTEGER NOT NULL CHECK (height > 0),
                        state TEXT NOT NULL CHECK (state IN ('normal', 'maximized', 'fullscreen'))
                    ) STRICT
                """)
                version = 35
            if version == 35:
                videos.create_tables(db)
                version = 36
            if version == 36:
                _add_panel_sizes(db, "right_panel_width", "bottom_panel_height")
                version = 37
            if version == 37:
                columns = {row[1] for row in db.execute("PRAGMA table_info(profiles)")}
                for name, choices in (("timer_in_rail", "0, 1"), ("timer_dock", "0, 1, 2")):
                    if name not in columns:
                        db.execute(
                            f"ALTER TABLE profiles ADD COLUMN {name} INTEGER NOT NULL DEFAULT 0 "
                            f"CHECK ({name} IN ({choices}))"
                        )
                version = 38
            if version == 38:
                if "panel_order" not in {row[1] for row in db.execute("PRAGMA table_info(profiles)")}:
                    db.execute(
                        "ALTER TABLE profiles ADD COLUMN panel_order TEXT NOT NULL DEFAULT '' "
                        "CHECK (panel_order NOT GLOB '*[^a-z ]*')"
                    )
                version = 39
            if version == 39:
                columns = {row[1] for row in db.execute("PRAGMA table_info(profiles)")}
                for name in ("right_panel_tool", "bottom_panel_tool"):
                    if name not in columns:
                        db.execute(
                            f"ALTER TABLE profiles ADD COLUMN {name} TEXT NOT NULL DEFAULT '' "
                            f"CHECK ({name} NOT GLOB '*[^a-z]*')"
                        )
                version = 40
            if version == 40:
                if "sidebar_layout" not in {row[1] for row in db.execute("PRAGMA table_info(profiles)")}:
                    db.execute(
                        "ALTER TABLE profiles ADD COLUMN sidebar_layout TEXT NOT NULL DEFAULT '' "
                        "CHECK (sidebar_layout NOT GLOB '*[^a-z/ ]*')"
                    )
                version = 41
            if version == 41:
                columns = {row[1] for row in db.execute("PRAGMA table_info(profiles)")}
                for name, default in (("media_in_rail", 1), ("media_dock", 0)):
                    if name not in columns:
                        db.execute(
                            f"ALTER TABLE profiles ADD COLUMN {name} INTEGER NOT NULL DEFAULT {default} "
                            f"CHECK ({name} IN (0, 1))"
                        )
                media_panel.create_tables(db)
                version = 42
            if version == 42:
                obs.upgrade_to_v43(db)
                version = 43
            if version == 43:
                remote.upgrade_to_v44(db)
                version = 44
            if version == 44:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS source_imports ("
                    "source TEXT PRIMARY KEY, revision INTEGER NOT NULL CHECK (revision > 0)) STRICT"
                )
                db.execute(
                    "INSERT OR IGNORE INTO source_imports SELECT 'profiles', max(revision) "
                    "FROM legacy_profiles HAVING count(*) > 0"
                )
                version = 45
            if version == 45:
                _add_panel_sizes(
                    db,
                    "scenes_panel_width",
                    "sources_panel_width",
                    "layers_panel_width",
                    "properties_panel_width",
                )
                version = 46
            if version == 46:
                bible.create_tables(db)
                version = 47
            if version == 47:
                _add_bible_preferences(db)
                version = 48
            if version == 48:
                if "windowed_preview" not in {row[1] for row in db.execute("PRAGMA table_info(profiles)")}:
                    db.execute(
                        "ALTER TABLE profiles ADD COLUMN windowed_preview INTEGER NOT NULL DEFAULT 0 "
                        "CHECK (windowed_preview IN (0, 1))"
                    )
                version = 49
            if version == 49:
                # Older readers reject the optional camera image field. Existing
                # catalogs already represent neutral settings and need no rewrite.
                version = 50
            if version == 50:
                _upgrade_bible_themes(db)
                _validate(db)
                db.execute(f"PRAGMA user_version = {_VERSION}")
                return
            if version != _VERSION:
                raise sqlite3.DatabaseError("Unsupported profile database version")
    _validate(db)


def _bible_theme_check(column: str) -> str:
    themes = ", ".join(f"'{theme}'" for theme in BIBLE_THEMES)
    return (
        f"CHECK ({column} IN ({themes}) OR (length({column}) = 32 "
        f"AND instr({column}, char(0)) = 0 AND {column} NOT GLOB '*[^0-9a-f]*'))"
    )


def _add_bible_preferences(db: sqlite3.Connection) -> None:
    columns = {row[1] for row in db.execute("PRAGMA table_info(profiles)")}
    if "bible_theme" not in columns:
        db.execute(
            f"ALTER TABLE profiles ADD COLUMN bible_theme TEXT NOT NULL DEFAULT '{BIBLE_DEFAULT_THEME}' "
            f"{_bible_theme_check('bible_theme')}"
        )
    if "bible_separate" not in columns:
        db.execute(
            "ALTER TABLE profiles ADD COLUMN bible_separate INTEGER NOT NULL DEFAULT 0 "
            "CHECK (bible_separate IN (0, 1))"
        )
    references = ", ".join(f"'{value}'" for value in BIBLE_REFERENCES)
    db.execute(f"""
        CREATE TABLE IF NOT EXISTS bible_fonts (
            profile_id TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
            theme TEXT NOT NULL {_bible_theme_check("theme")},
            family TEXT NOT NULL DEFAULT '' CHECK (
                length(family) <= {BIBLE_FAMILY_LIMIT} AND family = trim(family) AND instr(family, char(0)) = 0
            ),
            scale INTEGER NOT NULL DEFAULT {BIBLE_SCALE_DEFAULT}
                CHECK (scale BETWEEN {BIBLE_SCALE_MIN} AND {BIBLE_SCALE_MAX}),
            reference TEXT NOT NULL DEFAULT '{BIBLE_DEFAULT_REFERENCE}' CHECK (reference IN ({references})),
            PRIMARY KEY (profile_id, theme)
        ) STRICT
    """)


def _upgrade_bible_themes(db: sqlite3.Connection) -> None:
    # Databases upgraded from before v48 already received the current constraints.
    if "reference" not in {row[1] for row in db.execute("PRAGMA table_info(bible_fonts)")}:
        # Replace only the constrained column on the parent to preserve all dependent rows.
        db.execute("ALTER TABLE profiles RENAME COLUMN bible_theme TO previous_bible_theme")
        db.execute("ALTER TABLE bible_fonts RENAME TO previous_bible_fonts")
        _add_bible_preferences(db)
        db.execute("UPDATE profiles SET bible_theme = previous_bible_theme")
        db.execute("ALTER TABLE profiles DROP COLUMN previous_bible_theme")
        db.execute(
            "INSERT INTO bible_fonts(profile_id, theme, family, scale) "
            "SELECT profile_id, theme, family, scale FROM previous_bible_fonts"
        )
        db.execute("DROP TABLE previous_bible_fonts")
    db.execute("""
        CREATE TABLE IF NOT EXISTS bible_theme_libraries (
            profile_id TEXT PRIMARY KEY REFERENCES profiles(id) ON DELETE CASCADE,
            revision INTEGER NOT NULL CHECK (revision > 0),
            library TEXT NOT NULL CHECK (json_valid(library))
        ) STRICT
    """)


def _add_panel_sizes(db: sqlite3.Connection, *names: str) -> None:
    columns = {row[1] for row in db.execute("PRAGMA table_info(profiles)")}
    for name in names:
        if name not in columns:
            db.execute(
                f"ALTER TABLE profiles ADD COLUMN {name} INTEGER NOT NULL DEFAULT 0 "
                f"CHECK ({name} BETWEEN 0 AND 2147483647)"
            )


def _upgrade_playlists(db: sqlite3.Connection) -> None:
    for table, fields in {
        "profiles": {
            "playback_protection": "INTEGER NOT NULL DEFAULT 1 CHECK(playback_protection IN (0,1))",
            "public_talk_path": "TEXT NOT NULL DEFAULT ''",
        },
        "media_nodes": {"media_details": "TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(media_details))"},
    }.items():
        columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        for key, definition in fields.items():
            if key not in columns:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {key} {definition}")
    db.execute("""CREATE TABLE IF NOT EXISTS playlists(
        profile_id TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
        context TEXT NOT NULL, name TEXT NOT NULL, name_key TEXT NOT NULL,
        temporary INTEGER NOT NULL CHECK(temporary IN (0,1)),
        PRIMARY KEY(profile_id,context), UNIQUE(profile_id,name_key),
        FOREIGN KEY(profile_id,context) REFERENCES media_trees(profile_id,context) ON DELETE CASCADE
    ) STRICT""")
    db.execute("DELETE FROM media_trees WHERE context='workspace'")
    db.execute("""UPDATE media_nodes AS n SET media_details=(
        SELECT json_object('start_trim_ticks',coalesce(json_extract(payload,'$.start_trim_ticks'),0),
                           'end_trim_ticks',coalesce(json_extract(payload,'$.end_trim_ticks'),0))
        FROM meeting_origins o WHERE o.profile_id=n.profile_id AND o.context=n.context AND o.node_id=n.id)
        WHERE EXISTS(SELECT 1 FROM meeting_origins o WHERE o.profile_id=n.profile_id AND o.context=n.context
            AND o.node_id=n.id AND (json_extract(payload,'$.start_trim_ticks')>0 OR json_extract(payload,'$.end_trim_ticks')>0))""")


def _upgrade_background_song(db: sqlite3.Connection) -> None:
    # Extend the Zoom key constraint without losing explicit choices, including defaults.
    db.execute("""
        CREATE TABLE new_zoom_preferences (
            profile_id TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
            setting TEXT NOT NULL CHECK (setting IN (
                'enabled', 'mute_during_playback', 'monitoring', 'timer_integration', 'dock',
                'background_song_link'
            )),
            value INTEGER NOT NULL CHECK (value IN (0, 1)),
            PRIMARY KEY (profile_id, setting)
        ) STRICT
    """)
    db.execute("INSERT INTO new_zoom_preferences SELECT profile_id, setting, value FROM zoom_preferences")
    db.execute("DROP TABLE zoom_preferences")
    db.execute("ALTER TABLE new_zoom_preferences RENAME TO zoom_preferences")
    db.execute("""
        CREATE TABLE IF NOT EXISTS background_song_preferences (
            profile_id TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
            setting TEXT NOT NULL,
            value INTEGER NOT NULL CHECK (
                (setting = 'enabled' AND value IN (0, 1)) OR
                (setting = 'volume' AND value BETWEEN 0 AND 100) OR
                (setting = 'fade_seconds' AND value BETWEEN 0 AND 30) OR
                (setting = 'stop_before_seconds' AND value BETWEEN 0 AND 300)
            ),
            PRIMARY KEY (profile_id, setting)
        ) STRICT
    """)


def _upgrade_scene_operator(db: sqlite3.Connection) -> None:
    # SQLite requires rebuilding the table to extend the kind and value constraints.
    db.execute("""
        CREATE TABLE new_scene_operator (
            profile_id TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
            kind TEXT NOT NULL,
            key TEXT NOT NULL,
            value TEXT NOT NULL,
            CHECK (CASE WHEN kind = 'dock' THEN key = '' AND value IN ('0','1','2')
                        WHEN kind = 'card_mode' THEN key = '' AND value IN ('both','direct','controls')
                        ELSE kind IN ('windows', 'pictures') AND length(key) > 0 END),
            PRIMARY KEY (profile_id, kind, key)
        ) STRICT
    """)
    db.execute("INSERT INTO new_scene_operator SELECT profile_id, kind, key, value FROM scene_operator")
    db.execute("DROP TABLE scene_operator")
    db.execute("ALTER TABLE new_scene_operator RENAME TO scene_operator")


def _validate(db: sqlite3.Connection) -> None:
    db.execute("SELECT source,revision FROM source_imports LIMIT 0")
    db.execute("SELECT installation,beta,history_beta,last_version FROM distribution LIMIT 0")
    db.execute("SELECT profile_id,key,severity,title,detail,url,label,seen FROM notices LIMIT 0")
    strict = {row[1] for row in db.execute("PRAGMA main.table_list") if row[5]}
    for table, required in _UNIQUE_KEYS.items():
        if table not in strict:
            raise sqlite3.DatabaseError(f"Missing strict table: {table}")
        unique = {
            tuple(
                row[0]
                for row in db.execute("SELECT name FROM pragma_index_info(?) ORDER BY seqno", (index[1],))
            )
            for index in db.execute(f"PRAGMA index_list({table})")
            if index[2] and not index[4]
        }
        if not required <= unique:
            raise sqlite3.DatabaseError(f"Missing unique constraint: {table}")
        if table in ("media_nodes", "linked_documents"):
            _require_foreign_key(db, table, "media_trees", ("profile_id", "context"))
            if table == "media_nodes":
                for column, action in (("parent_id", "CASCADE"), ("previous_id", "NO ACTION")):
                    _require_foreign_key(db, table, table, ("profile_id", "context", column), action)
        elif table == "media_panel_groups":
            _require_foreign_key(db, table, "media_nodes", ("profile_id", "context", "id"))
        elif table in ("timer_entries", "timer_transitions", "timer_reached"):
            _require_foreign_key(db, table, "timer_schedules", ("schedule_id",))
        elif table == "bible_markers":
            _require_foreign_key(db, table, "bible_recordings", ("recording_id",), referenced=("id",))
        elif table == "music_tracks":
            _require_foreign_key(db, table, "music_collections", ("collection_id",), referenced=("id",))
        elif table == "music_variants":
            columns = ("collection_id", "position")
            _require_foreign_key(db, table, "music_tracks", columns, referenced=columns)
        elif table not in (
            "distribution",
            "source_imports",
            "profiles",
            "yeartext_cache",
            "bible_books",
            "bible_recordings",
            "music_collections",
        ):
            action = "SET NULL" if table in ("legacy_profiles", "remote_codes") else "CASCADE"
            _require_foreign_key(db, table, "profiles", ("profile_id",), action)
    _require_foreign_key(
        db,
        "timer_selection",
        "timer_schedules",
        ("profile_id", "custom_id"),
        referenced=("profile_id", "custom_id"),
    )
    # Check non-key columns before committing a schema upgrade.
    db.execute(
        "SELECT name, language, theme, volume, rate, play_order, loop, meetings_auto_download, media_language, "
        "browser_zoom, windowed_preview, match_projection_aspect, constrain_to_frame, video_quality, "
        "download_sort FROM profiles LIMIT 0"
    )
    db.execute("SELECT owner FROM monitor_allocations LIMIT 0")
    db.execute("SELECT bible_theme, bible_separate FROM profiles LIMIT 0")
    db.execute("SELECT family, scale, reference FROM bible_fonts LIMIT 0")
    db.execute("SELECT revision, library FROM bible_theme_libraries LIMIT 0")
    db.execute("SELECT value FROM zoom_preferences LIMIT 0")
    db.execute("SELECT value FROM background_song_preferences LIMIT 0")
    db.execute("SELECT revision, catalog FROM scene_workspaces LIMIT 0")
    db.execute("SELECT document FROM scene_collections LIMIT 0")
    db.execute("SELECT value FROM scene_operator LIMIT 0")
    db.execute("SELECT config FROM scene_recording LIMIT 0")
    db.execute("SELECT id, destination FROM recording_journal LIMIT 0")
    db.execute("SELECT quote, reference FROM yeartext_cache LIMIT 0")
    db.execute("SELECT quote, reference FROM yeartext_overrides LIMIT 0")
    db.execute("SELECT day, time FROM schedules LIMIT 0")
    automation.validate(db)
    obs.validate(db)
    db.execute("SELECT screen,x,y,width,height,state FROM window_placements LIMIT 0")
    db.execute("SELECT revision FROM legacy_profiles LIMIT 0")
    db.execute("SELECT revision FROM media_trees LIMIT 0")
    db.execute("SELECT playback_protection, public_talk_path, linked_folder_path FROM profiles LIMIT 0")
    db.execute(
        "SELECT auto_share, share_hotkey, share_x, share_y, announce_songs, start_videos_paused, "
        "scenes_panel_width, sources_panel_width, layers_panel_width, properties_panel_width, "
        "right_panel_width, bottom_panel_height, timer_in_rail, timer_dock, panel_order, "
        "right_panel_tool, bottom_panel_tool, sidebar_layout, media_in_rail, media_dock FROM profiles LIMIT 0"
    )
    db.execute("SELECT media_details FROM media_nodes LIMIT 0")
    db.execute("SELECT collapsed FROM media_panel_groups LIMIT 0")
    db.execute("SELECT name, temporary FROM playlists LIMIT 0")
    db.execute(
        "SELECT kind, title, color, collapsed, path, media_type, duration, artwork, "
        "framing_zoom, framing_x, framing_y FROM media_nodes LIMIT 0"
    )
    db.execute("SELECT revision, pacing_mode, visible, last_meeting_type FROM timer_state LIMIT 0")
    db.execute("SELECT presentation, enabled, lead_seconds FROM timer_countdown LIMIT 0")
    db.execute(
        "SELECT mode, analog_style, hour_format_24h, show_ampm, show_seconds, direction, "
        "part_timer_display, text_scale_pct, freeze_seconds FROM timer_clock LIMIT 0"
    )
    db.execute(
        "SELECT id, assignment_setup, workbook_title_language, title, revision, start_time, end_time, "
        "untracked_seconds, closing_seconds, boundary_epoch, completed_projection_epoch, start_epoch, "
        "end_epoch, run_untracked_seconds, run_closing_seconds FROM timer_schedules LIMIT 0"
    )
    db.execute(
        "SELECT title, icon, color, section, kind, planned_seconds, state, started_at_epoch, "
        "first_started_epoch, accumulated_seconds, title_override, workbook_title, exclude_from_numbering, "
        "adjustment_weight, actual_started_epoch, actual_stopped_epoch, run_target_seconds "
        "FROM timer_entries LIMIT 0"
    )
    db.execute("SELECT seconds FROM timer_transitions LIMIT 0")
    db.execute("SELECT revision, library FROM composition_libraries LIMIT 0")
    remote.validate(db)
    room.validate(db)
    admissions.validate(db)
    bible.validate(db)
    music.validate(db)
    videos.validate(db)
    meetings.validate(db)
    validate_catalog(db)


def _require_foreign_key(
    db: sqlite3.Connection,
    table: str,
    target: str,
    columns: tuple[str, ...],
    action: str = "CASCADE",
    *,
    referenced: tuple[str, ...] | None = None,
) -> None:
    keys: dict[int, list[tuple[str, str]]] = {}
    for key, _, parent, source, destination, _, on_delete, _ in db.execute(
        f"PRAGMA foreign_key_list({table})"
    ):
        if parent == target and on_delete == action:
            keys.setdefault(key, []).append((source, destination))
    targets = {
        "profiles": ("id",),
        "timer_schedules": ("id",),
        "media_trees": ("profile_id", "context"),
        "media_nodes": ("profile_id", "context", "id"),
    }
    if list(zip(columns, referenced or targets[target], strict=True)) not in keys.values():
        raise sqlite3.DatabaseError(f"Missing foreign key from {table} to {target}")
