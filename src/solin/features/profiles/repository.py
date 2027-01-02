"""SQLite storage for the profile catalog and immutable session snapshots."""

from __future__ import annotations

import json
import sqlite3
import unicodedata
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import astuple, dataclass, fields, replace
from pathlib import Path
from threading import Event
from typing import NamedTuple
from uuid import UUID, uuid4

from solin.core.media.managed_images import collect

from ..automations.model import Automation
from ..bible.projection.storage import asset_directory as bible_asset_directory
from ..compositions.legacy import StagedLibrary, stage_library
from ..compositions.repository import asset_directory
from ..distribution import storage as distribution
from ..linked_folders import storage as linked
from ..media_panel import storage as media_panel
from ..media_tree import repository as trees
from ..media_tree.details import MediaDetails, ticks
from ..media_tree.domain import Node, named
from ..meetings import storage as meetings
from ..meetings.model import Meeting, Schedule
from ..playlists import repository as playlists
from ..playlists.mapping import decode as decode_playlist
from ..scenes.legacy import (
    ImportedWorkspace,
    ProgramSupplement,
    prepare_supplement,
    prepare_workspace,
    read_scene_source,
)
from ..scenes.store import credential_references
from ..timer import operations as timers
from ..timer.legacy import LegacyTimer, read_timer_source
from . import automation, obs, remote, room, transfer
from .legacy import LegacyProfile, LegacyRegistry, read_automation, read_obs
from .model import (
    BIBLE_DEFAULT_REFERENCE,
    BIBLE_SCALE_DEFAULT,
    BOTTOM_DOCK,
    BackgroundSongOptions,
    BibleFont,
    Changes,
    MonitorAllocations,
    Options,
    ProfileData,
    WindowPlacement,
    ZoomOptions,
)
from .schema import initialize

_DEFAULTS = ProfileData()
_IMPORT_REVISION = 19
# Compare earlier imports with the defaults they had before revision 19.
_PRE_19_OPTIONS = Options(volume=0.45, play_order=1)
_INSERT_ZOOM = (
    "INSERT INTO zoom_preferences (profile_id, setting, value) VALUES (?, ?, ?) "
    "ON CONFLICT(profile_id, setting) "
)
_INSERT_BACKGROUND_SONG = (
    "INSERT INTO background_song_preferences (profile_id, setting, value) VALUES (?, ?, ?) "
    "ON CONFLICT(profile_id, setting) "
)
_INSERT_MONITOR = (
    "INSERT INTO monitor_allocations (profile_id, screen_key, owner) VALUES (?, ?, ?) "
    "ON CONFLICT(profile_id, screen_key) DO NOTHING"
)
_INSERT_WINDOW = (
    "INSERT INTO window_placements(profile_id,screen,x,y,width,height,state) VALUES(?,?,?,?,?,?,?)"
)
_OPTION_COLUMNS = tuple(field.name for field in fields(Options))
_OPTIONS = ", ".join(_OPTION_COLUMNS)
_OPTION_FLAGS = frozenset(field.name for field in fields(Options) if type(field.default) is bool)
_SHARE_POSITION = ("share_x", "share_y")
_PLAYBACK_IMPORT = ("auto_share", "share_hotkey", *_SHARE_POSITION, "announce_songs", "start_videos_paused")
_NULLABLE_OPTIONS = frozenset(("linked_folder_path", *_PLAYBACK_IMPORT))
# NULL means the profile has never chosen a folder. Updates persist an explicit unlink as ''.
_OPTION_VALUES = ", ".join("nullif(?, '')" if key == "linked_folder_path" else "?" for key in _OPTION_COLUMNS)
_SCHEDULE = "kind, day, time"


class _Mapping(NamedTuple):
    profile_id: str | None
    revision: int
    workspace_revision: int | None


type _Playlist = tuple[str, tuple[Node, ...]]


@dataclass(frozen=True, slots=True)
class _Import:
    profile: LegacyProfile
    destination: str
    mapping: _Mapping | None
    workspace: ImportedWorkspace | ProgramSupplement | None = None
    recording: str | None = None
    timer: LegacyTimer | None = None
    playlists: tuple[_Playlist, ...] = ()
    compositions: StagedLibrary | None = None
    controls: Automation | None = None
    connection: obs.Pending | None = None


def _normalize_duration(item: dict) -> None:
    """Convert legacy seconds in memory. A valid original tick count always wins."""
    if "duration_seconds" not in item:
        return
    seconds = item.pop("duration_seconds")
    if isinstance(seconds, bool) or (
        "base_duration_ticks" in item and MediaDetails.from_item(item).base_duration_ticks
    ):
        return
    try:
        item["base_duration_ticks"] = ticks(round(float(seconds) * 10_000_000))
    except (TypeError, ValueError, OverflowError):
        # Older stores can contain unavailable or non-numeric duration metadata.
        item.pop("base_duration_ticks", None)


def _read_playlists(root: Path) -> tuple[_Playlist, ...]:
    path = root / "playlists.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ()
    if not isinstance(data, dict) or not isinstance(records := data.get("playlists"), list):
        raise ValueError("Invalid legacy playlist store")
    version = data.get("version", 0)
    if type(version) is not int or version not in (0, 1):
        raise ValueError("Unsupported legacy playlist version")

    result: list[_Playlist] = []
    for record in records:
        if not isinstance(record, dict) or not isinstance(name := record.get("name"), str):
            raise ValueError("Invalid legacy playlist")
        for field in ("items", "sections", "markers"):
            rows = record.get(field, [])
            if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
                raise ValueError(f"Invalid legacy playlist {field}")
        for item in record.get("items", []):
            _normalize_duration(item)
        try:
            result.append((named(name), decode_playlist(record)))
        except (AttributeError, KeyError, TypeError, OverflowError) as exc:
            raise ValueError("Invalid legacy playlist data") from exc
    return tuple(result)


def _mapping(db: sqlite3.Connection, source: str) -> _Mapping | None:
    row = db.execute(
        "SELECT l.profile_id, l.revision, w.revision FROM legacy_profiles l "
        "LEFT JOIN scene_workspaces w ON w.profile_id = l.profile_id WHERE l.source_id = ?",
        (source,),
    ).fetchone()
    return _Mapping(*row) if row else None


def _stage_import(
    db: sqlite3.Connection,
    profile: LegacyProfile,
    destination: str,
    mapping: _Mapping | None,
    rollback: ExitStack,
    database: Path,
    staging: ExitStack,
) -> _Import:
    revision = mapping.revision if mapping else 0
    item = _Import(profile, destination, mapping)
    if revision < 18 and profile.integration_values:
        values = profile.integration_values
        controls = read_automation(values, automation.preferences(db, destination))
        pending = None
        if obs.read(db, destination) is None:
            settings = read_obs(values)
            if settings != _DEFAULTS.obs:
                pending = obs.stage(destination, None, _DEFAULTS.obs, settings, rollback)
        item = replace(item, controls=controls, connection=pending)
    if profile.profile_root is None:
        return item

    has_workspace = mapping is not None and mapping.workspace_revision is not None
    create = revision < 6 and not has_workspace
    supplement = revision == 6 and has_workspace
    recording = (
        revision < 8
        and not db.execute("SELECT 1 FROM scene_recording WHERE profile_id=?", (destination,)).fetchone()
    )
    timer = read_timer_source(profile.profile_root, profile.timer_values) if revision < 9 else None
    saved = _read_playlists(profile.profile_root) if revision < 12 else ()
    compositions = (
        stage_library(
            db,
            database,
            destination,
            profile.profile_root,
            profile.composition_palette,
            profile.composition_automatic,
            staging,
        )
        if revision < 16
        else None
    )
    workspace = None
    config = None
    if create or supplement or recording:
        source = read_scene_source(profile.profile_root)
        if create:
            workspace = prepare_workspace(source, destination, rollback)
        elif supplement:
            workspace = prepare_supplement(db, source, destination)
        if recording:
            config = source.recording
    return replace(
        item,
        workspace=workspace,
        recording=config,
        timer=timer,
        playlists=saved,
        compositions=compositions,
    )


class DuplicateName(ValueError):
    """Another profile already owns this normalized name."""


def normalize_name(name: str) -> str:
    """Canonicalize display text without changing its case or compatibility forms."""
    if not isinstance(name, str):
        raise ValueError("Expected a profile name")
    name = unicodedata.normalize("NFC", " ".join(name.split()))
    if not 1 <= len(name) <= 80 or any(unicodedata.category(c) in {"Cc", "Cs"} for c in name):
        raise ValueError("Invalid profile name")
    if all(c.isspace() or unicodedata.category(c) == "Cf" for c in name):
        raise ValueError("Empty profile name")
    return name


def name_key(name: str) -> str:
    """Use the same locale-independent comparison in the editor and SQLite."""
    return " ".join(unicodedata.normalize("NFKC", name).casefold().split())


def _available_name(name: str, taken: set[str]) -> str:
    """Preserve distinct source identities even when normalized display names collide."""
    base = unicodedata.normalize("NFC", " ".join(name.split()))
    candidate = normalize_name(base[:80])
    number = 2
    while name_key(candidate) in taken:
        suffix = f" ({number})"
        candidate = normalize_name(base[: 80 - len(suffix)] + suffix)
        number += 1
    return candidate


def _schedule(rows: sqlite3.Cursor) -> Schedule | None:
    slots = {kind: Meeting(day, time) for kind, day, time in rows}
    return Schedule(**slots) if slots else None


def _boolean(value: int) -> bool:
    if type(value) is not int or value not in (0, 1):
        raise ValueError("Invalid stored flag")
    return bool(value)


def _write_preferences(
    db: sqlite3.Connection,
    key: str,
    insert: str,
    before: ZoomOptions | BackgroundSongOptions,
    after: ZoomOptions | BackgroundSongOptions,
) -> None:
    if before != after:
        db.executemany(
            insert + "DO UPDATE SET value = excluded.value",
            (
                (key, field.name, getattr(after, field.name))
                for field in fields(after)
                if getattr(before, field.name) != getattr(after, field.name)
            ),
        )


class ProfileRepository:
    """Own one lazy connection and read each multi-table snapshot in one transaction."""

    def __init__(self, path: Path, *, stop: Event | None = None) -> None:
        self._path = path
        self._stop = stop or Event()
        self._staging = ExitStack()
        self._pending: transfer.ImportPlan | None = None
        self._connection: sqlite3.Connection | None = None

    def close(self) -> None:
        self.cancel_import()
        self.reset_connection()

    def reset_connection(self) -> None:
        """Reopen SQLite on the next request without discarding a staged profile."""
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    @property
    def _db(self) -> sqlite3.Connection:
        if self._connection is None:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(self._path, isolation_level=None)
            try:
                initialize(db)
            except sqlite3.Error:
                db.close()
                raise
            self._connection = db
        return self._connection

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        with self._db as db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def tree(self, command: trees.TreeCommand) -> trees.TreeResult:
        if not command.restore and command.nodes is None:
            return trees.execute(self._db, command)
        with self._write() as db:
            result = (
                meetings.restore(db, command)
                if command.restore
                else trees.in_transaction(db, command, on_edit=meetings.sync_edit)
            )
            if not result.error:
                linked.edited(
                    db,
                    command.profile_id,
                    command.context,
                    restore=command.restore,
                    removals=command.removals,
                )
            return result

    def playlists(self, command: playlists.CatalogCommand) -> playlists.CatalogResult:
        return playlists.execute(self._db, command)

    def panel_groups(self, command: media_panel.GroupCommand) -> media_panel.GroupResult:
        with self._write() as db:
            return media_panel.execute(db, command)

    def meeting(self, command: meetings.MeetingCommand) -> meetings.MeetingResult:
        return meetings.execute(self._db, command)

    def timer(self, request: timers.TimerRequest) -> timers.TimerResult:
        with self._write() as db:
            return timers.execute(db, request)

    def load_catalog(self) -> dict[str, str]:
        catalog: dict[str, str] = {}
        keys: set[str] = set()
        for profile_id, name, key in self._db.execute("SELECT id, name, name_key FROM profiles"):
            if not isinstance(profile_id, str) or str(UUID(profile_id)) != profile_id:
                raise ValueError("Invalid profile identifier")
            if normalize_name(name) != name or name_key(name) != key:
                raise ValueError("Invalid profile name in catalog")
            if profile_id in catalog or key in keys:
                raise ValueError("Conflicting profiles in catalog")
            catalog[profile_id] = name
            keys.add(key)
        return catalog

    def load(self, profile_id: str) -> ProfileData:
        with self._db as db:
            db.execute("BEGIN")
            data = self._read(db, profile_id)
            connection = obs.read(db, profile_id)
        return replace(data, obs=obs.resolve(profile_id, connection)) if connection else data

    @staticmethod
    def _read(db: sqlite3.Connection, profile_id: str) -> ProfileData:
        key = (profile_id,)
        row = db.execute(f"SELECT {_OPTIONS} FROM profiles WHERE id = ?", key).fetchone()
        if row is None:
            raise KeyError(profile_id)
        values = dict(zip(_OPTION_COLUMNS, row, strict=True))
        # Omit untouched nullable settings so the snapshot supplies their defaults.
        for name in _NULLABLE_OPTIONS:
            if values[name] is None:
                del values[name]
        for flag in _OPTION_FLAGS:
            if flag in values:
                values[flag] = _boolean(values[flag])
        options = Options(**values)
        code, access = remote.load(db, profile_id)
        room_settings = room.load(db, profile_id)
        zoom_values = {
            setting: value if setting == "dock" else _boolean(value)
            for setting, value in db.execute(
                "SELECT setting, value FROM zoom_preferences WHERE profile_id = ?", key
            )
        }
        song_values = {
            setting: _boolean(value) if setting == "enabled" else value
            for setting, value in db.execute(
                "SELECT setting, value FROM background_song_preferences WHERE profile_id = ?", key
            )
        }
        schedule = _schedule(db.execute(f"SELECT {_SCHEDULE} FROM schedules WHERE profile_id = ?", key))
        allocations = tuple(
            db.execute("SELECT screen_key, owner FROM monitor_allocations WHERE profile_id = ?", key)
        )
        fonts = tuple(
            BibleFont(theme, family, scale, reference=reference)
            for theme, family, scale, reference in db.execute(
                "SELECT theme, family, scale, reference FROM bible_fonts WHERE profile_id = ?", key
            )
        )
        controls = automation.load(db, profile_id)
        placement = db.execute(
            "SELECT screen,x,y,width,height,state FROM window_placements WHERE profile_id=?", key
        ).fetchone()
        return ProfileData(
            options,
            schedule,
            automation=controls,
            window=WindowPlacement(*placement) if placement else None,
            monitor_allocations=allocations,
            bible_fonts=fonts,
            remote_code=code,
            remote=access,
            room=room_settings,
            zoom=ZoomOptions(**zoom_values) if zoom_values else _DEFAULTS.zoom,
            background_song=BackgroundSongOptions(**song_values)
            if song_values
            else _DEFAULTS.background_song,
        )

    def export_profile(self, key: str, path: Path) -> None:
        with self._db as db:
            db.execute("BEGIN")
            data = self._read(db, key)
            name = db.execute("SELECT name FROM profiles WHERE id=?", (key,)).fetchone()[0]
            if connection := obs.read(db, key):
                # Do not query the credential vault or start passwordless access on the destination.
                if connection.reference:
                    connection = connection._replace(reference="", enabled=0)
                data = replace(data, obs=obs.resolve(key, connection))
            record = transfer.snapshot(db, key, name, data)
        transfer.write(self._path, key, path, record, self._stop)

    def inspect_profile(self, path: Path) -> transfer.Preview:
        self.cancel_import()
        with ExitStack() as staging:
            plan = staging.enter_context(transfer.stage(path, self._stop))
            name = _available_name(
                normalize_name(plan.preview.name), {name_key(n) for n in self.load_catalog().values()}
            )
            preview = replace(plan.preview, name=name)
            self._pending = replace(plan, preview=preview)
            self._staging = staging.pop_all()
        return preview

    def cancel_import(self) -> None:
        self._pending = None
        self._staging.close()

    def confirm_import(self) -> tuple[str, str]:
        plan, self._pending = self._pending, None
        if plan is None:
            raise ValueError("No pending profile import")
        with self._staging, ExitStack() as rollback:
            key = str(uuid4())
            plan.install(self._path, key, rollback, self._stop)
            if self._stop.is_set():
                raise InterruptedError
            name = plan.preview.name
            with self._create(key, name, plan.data) as db:
                plan.apply(db, key)
            rollback.pop_all()
        return key, name

    def create(self, name: str, data: ProfileData = _DEFAULTS) -> str:
        key = str(uuid4())
        with self._create(key, name, data):
            return key

    @contextmanager
    def _create(self, key: str, name: str, data: ProfileData) -> Iterator[sqlite3.Connection]:
        changes = Changes(_DEFAULTS, data)
        with self._edit(key, changes) as db:
            self._insert(db, key, name, data)
            remote.allocate(db, key)
            self._write_details(db, key, changes)
            yield db

    @staticmethod
    def _insert(db: sqlite3.Connection, profile_id: str, name: str, data: ProfileData) -> None:
        name = normalize_name(name)
        inserted = db.execute(
            f"INSERT INTO profiles (id, name, name_key, {_OPTIONS}) VALUES (?, ?, ?, {_OPTION_VALUES}) "
            "ON CONFLICT(name_key) DO NOTHING",
            (profile_id, name, name_key(name), *astuple(data.options)),
        )
        if not inserted.rowcount:
            raise DuplicateName(name)

    def needs_profile_import(self) -> bool:
        """An empty registry is also a completed first run."""
        return self._db.execute("SELECT 1 FROM source_imports WHERE source='profiles'").fetchone() is None

    def import_profiles(self, profiles: tuple[LegacyProfile, ...] | LegacyRegistry) -> None:
        """Apply each source revision once. A deleted destination stays deleted."""
        registry = profiles if isinstance(profiles, LegacyRegistry) else LegacyRegistry(profiles)
        retired = registry.retired_remote_codes
        with ExitStack() as staging, ExitStack() as rollback:
            batch = []
            for profile in profiles:
                mapping = _mapping(self._db, profile.source_id)
                if mapping is None:
                    destination = str(uuid4())
                elif mapping.profile_id is None or mapping.revision >= _IMPORT_REVISION:
                    continue
                else:
                    destination = mapping.profile_id
                batch.append(
                    _stage_import(self._db, profile, destination, mapping, rollback, self._path, staging)
                )
            codes = {p.remote_code for p in profiles if p.remote_code is not None}
            with self._write() as db:
                remote.reserve(db, retired)
                if batch:
                    if (
                        registry.receive_beta
                        and not db.execute("SELECT 1 FROM legacy_profiles WHERE revision >= 19").fetchone()
                    ):
                        distribution.enable_beta(db)
                    self._apply_import(db, batch, rollback)
                # Addresses of skipped or deleted destinations remain unavailable.
                remote.reserve(db, codes)
                if batch:
                    remote.allocate_missing(db)
                db.execute(
                    "INSERT INTO source_imports VALUES ('profiles', ?) "
                    "ON CONFLICT(source) DO UPDATE SET revision=excluded.revision",
                    (_IMPORT_REVISION,),
                )
            rollback.pop_all()

    def _apply_import(self, db: sqlite3.Connection, batch: list[_Import], rollback: ExitStack) -> None:
        taken = {name_key(name) for name in self.load_catalog().values()}
        for item in batch:
            profile, profile_id, mapping = item.profile, item.destination, item.mapping
            source = profile.source_id
            # A concurrent import, deletion or editor open must win over staged writes.
            if _mapping(db, source) != mapping:
                raise ValueError("Profile import destination changed")
            options = Options(
                meetings_auto_download=profile.meetings_auto_download,
                media_language=profile.media_language,
                browser_zoom=profile.browser_zoom,
                match_projection_aspect=profile.match_projection_aspect,
                constrain_to_frame=profile.constrain_to_frame,
                playback_protection=profile.playback_protection,
                public_talk_path=profile.public_talk_path,
                linked_folder_path=profile.linked_folder_path,
                auto_share=profile.auto_share,
                share_hotkey=profile.share_hotkey,
                share_x=profile.share_x,
                share_y=profile.share_y,
                announce_songs=profile.announce_songs,
                start_videos_paused=profile.start_videos_paused,
            )
            options = replace(options, **profile.choices)
            if mapping is None:
                name = _available_name(profile.name, taken)
                initial = ProfileData(options, profile.schedule, window=profile.window)
                self._insert(db, profile_id, name, initial)
                self._write_details(db, profile_id, Changes(_DEFAULTS, initial))
                taken.add(name_key(name))
            else:
                revision = mapping.revision
                if revision < 2:
                    db.execute(
                        "UPDATE profiles SET meetings_auto_download = meetings_auto_download OR ?, "
                        "media_language = coalesce(nullif(media_language, ''), ?) WHERE id = ?",
                        (options.meetings_auto_download, options.media_language, profile_id),
                    )
                if revision < 3:
                    db.execute(
                        "UPDATE profiles SET browser_zoom = ? WHERE id = ? AND browser_zoom = ?",
                        (options.browser_zoom, profile_id, _DEFAULTS.options.browser_zoom),
                    )
                if revision < 4:
                    db.execute(
                        "UPDATE profiles SET match_projection_aspect = ?, constrain_to_frame = ? "
                        "WHERE id = ? AND match_projection_aspect = 0 AND constrain_to_frame = 0",
                        (options.match_projection_aspect, options.constrain_to_frame, profile_id),
                    )
                if revision < 13 and options.linked_folder_path:
                    db.execute(
                        "UPDATE profiles SET linked_folder_path = ? WHERE id = ? AND linked_folder_path IS NULL",
                        (options.linked_folder_path, profile_id),
                    )
                if revision < 14:
                    assignments = ", ".join(f"{key} = coalesce({key}, ?)" for key in _PLAYBACK_IMPORT)
                    values = [getattr(options, key) for key in _PLAYBACK_IMPORT]
                    db.execute(f"UPDATE profiles SET {assignments} WHERE id = ?", (*values, profile_id))
                if revision < 19:
                    for key in profile.choices:
                        db.execute(
                            f"UPDATE profiles SET {key} = ? WHERE id = ? AND {key} = ?",
                            (getattr(options, key), profile_id, getattr(_PRE_19_OPTIONS, key)),
                        )
                    if profile.window:
                        db.execute(
                            _INSERT_WINDOW + " ON CONFLICT(profile_id) DO NOTHING",
                            (profile_id, *astuple(profile.window)),
                        )
            if profile.monitor_allocations and (mapping is None or mapping.revision < 5):
                db.executemany(
                    _INSERT_MONITOR,
                    ((profile_id, screen, owner) for screen, owner in profile.monitor_allocations),
                )
            if mapping is None or mapping.revision < 2:
                for meeting in profile.meetings:
                    key = meeting.key
                    meetings.import_meeting(
                        db,
                        profile_id,
                        key.kind,
                        key.day,
                        key.language,
                        key.sign,
                        meeting.issue,
                        meeting.record,
                    )
            if item.workspace is not None:
                item.workspace.apply(db, profile_id)
            if item.recording is not None:
                # An operator may have saved an explicit choice while the source was being read.
                db.execute(
                    "INSERT INTO scene_recording(profile_id, config) VALUES (?, ?) "
                    "ON CONFLICT(profile_id) DO NOTHING",
                    (profile_id, item.recording),
                )
            if item.timer is not None:
                item.timer.apply(db, profile_id)
            # Never replay earlier settings. A stored default is an explicit local choice.
            revision = mapping.revision if mapping else 0
            if revision < 10 and profile.zoom != _DEFAULTS.zoom:
                db.executemany(
                    _INSERT_ZOOM + "DO NOTHING",
                    (
                        (profile_id, name, getattr(profile.zoom, name))
                        for name in ("enabled", "mute_during_playback", "monitoring", "timer_integration")
                    ),
                )
            if revision < 11:
                if profile.zoom.background_song_link:
                    db.execute(_INSERT_ZOOM + "DO NOTHING", (profile_id, "background_song_link", True))
                if profile.background_song != _DEFAULTS.background_song:
                    db.executemany(
                        _INSERT_BACKGROUND_SONG + "DO NOTHING",
                        (
                            (profile_id, field.name, getattr(profile.background_song, field.name))
                            for field in fields(BackgroundSongOptions)
                        ),
                    )
            if revision < 15:
                remote.import_settings(db, profile_id, profile.remote_code, profile.remote)
            if item.compositions is not None:
                item.compositions.apply(db, profile_id, rollback)
            if revision < 17:
                room.import_settings(db, profile_id, profile.room_values)
            if revision < 19 and profile.scenes_docked:
                db.execute(
                    "INSERT INTO scene_operator(profile_id,kind,key,value) VALUES(?,'dock','',?) "
                    "ON CONFLICT(profile_id,kind,key) DO NOTHING",
                    (profile_id, str(BOTTOM_DOCK)),
                )
            if item.controls is not None:
                # Recheck both groups under the write lock. A local reset also owns its group.
                local = automation.preferences(db, profile_id)
                controls = item.controls
                if "background" in local:
                    controls = replace(controls, bindings=(), background=_DEFAULTS.automation.background)
                if "enabled" in local:
                    controls = replace(controls, rules=(), enabled=_DEFAULTS.automation.enabled)
                automation.update(db, profile_id, _DEFAULTS.automation, controls)
            if item.connection is not None:
                item.connection.apply(db, profile_id)
            if item.playlists:
                playlists.import_playlists(db, profile_id, item.playlists)
            db.execute(
                "INSERT INTO legacy_profiles(source_id, profile_id, revision) VALUES (?, ?, ?) "
                "ON CONFLICT(source_id) DO UPDATE SET revision = excluded.revision",
                (source, profile_id, _IMPORT_REVISION),
            )

    @contextmanager
    def _edit(self, key: str, changes: Changes) -> Iterator[sqlite3.Connection]:
        before, after = changes.before.obs, changes.after.obs
        if before == after:
            with self._write() as db:
                yield db
            return
        with ExitStack() as rollback:
            pending = obs.stage(key, obs.read(self._db, key), before, after, rollback)
            with self._write() as db:
                yield db
                pending.apply(db, key)
            rollback.pop_all()
        pending.committed(key)

    def update(self, profile_id: str, changes: Changes) -> None:
        before, after = changes.before.options, changes.after.options
        # Only internal dataclass fields can become SQL identifiers. Values are always bound.
        # A click target is one edit even if only one axis changed in a stale snapshot.
        moved = (before.share_x, before.share_y) != (after.share_x, after.share_y)
        columns = [
            key
            for key in _OPTION_COLUMNS
            if (moved and key in _SHARE_POSITION) or getattr(before, key) != getattr(after, key)
        ]
        with self._edit(profile_id, changes) as db:
            if columns:
                assignments = ", ".join(f"{key} = ?" for key in columns)
                values = [getattr(after, key) for key in columns]
                if not db.execute(
                    f"UPDATE profiles SET {assignments} WHERE id = ?", (*values, profile_id)
                ).rowcount:
                    raise KeyError(profile_id)
            elif not db.execute("SELECT 1 FROM profiles WHERE id = ?", (profile_id,)).fetchone():
                raise KeyError(profile_id)
            self._write_details(db, profile_id, changes)

    @staticmethod
    def _write_details(db: sqlite3.Connection, key: str, changes: Changes) -> None:
        before, after = changes.before, changes.after
        remote.update(db, key, before.remote, after.remote)
        room.update(db, key, before.room, after.room)
        if before.window != after.window:
            db.execute("DELETE FROM window_placements WHERE profile_id=?", (key,))
            if after.window:
                db.execute(_INSERT_WINDOW, (key, *astuple(after.window)))
        if before.schedule != after.schedule:
            previous = _schedule(
                db.execute(f"DELETE FROM schedules WHERE profile_id = ? RETURNING {_SCHEDULE}", (key,))
            )
            if previous != before.schedule:
                raise ValueError("Meeting schedule changed in another session")
            if after.schedule:
                db.executemany(
                    f"INSERT INTO schedules (profile_id, {_SCHEDULE}) VALUES (?, ?, ?, ?)",
                    ((key, kind, slot.day, slot.time) for kind, slot in after.schedule.meetings()),
                )
        if before.monitor_allocations != after.monitor_allocations:
            ProfileRepository._write_monitors(db, key, before.monitor_allocations, after.monitor_allocations)
        if before.bible_fonts != after.bible_fonts:
            ProfileRepository._write_bible_fonts(db, key, before, after)
        _write_preferences(db, key, _INSERT_ZOOM, before.zoom, after.zoom)
        _write_preferences(db, key, _INSERT_BACKGROUND_SONG, before.background_song, after.background_song)
        automation.update(db, key, before.automation, after.automation)

    @staticmethod
    def _write_bible_fonts(db: sqlite3.Connection, key: str, before: ProfileData, after: ProfileData) -> None:
        previous = {font.theme: font for font in before.bible_fonts}
        current = {font.theme: font for font in after.bible_fonts}
        for theme in previous.keys() | current.keys():
            old = previous.get(theme) or BibleFont(theme)
            new = current.get(theme) or BibleFont(theme)
            if old == new:
                continue
            # Omit unchanged fields even on insert: another session may have reset the row.
            edits = {
                field: getattr(new, field)
                for field in ("family", "scale", "reference")
                if getattr(old, field) != getattr(new, field)
            }
            columns = ", ".join(edits)
            placeholders = ", ".join("?" for _ in edits)
            assignments = ", ".join(f"{field} = excluded.{field}" for field in edits)
            merged = db.execute(
                f"INSERT INTO bible_fonts (profile_id, theme, {columns}) VALUES (?, ?, {placeholders}) "
                f"ON CONFLICT(profile_id, theme) DO UPDATE SET {assignments} RETURNING family, scale, reference",
                (key, theme, *edits.values()),
            ).fetchone()
            if merged == ("", BIBLE_SCALE_DEFAULT, BIBLE_DEFAULT_REFERENCE):
                db.execute("DELETE FROM bible_fonts WHERE profile_id = ? AND theme = ?", (key, theme))

    @staticmethod
    def _write_monitors(
        db: sqlite3.Connection, key: str, old: MonitorAllocations, new: MonitorAllocations
    ) -> None:
        previous, current = set(old), set(new)
        removed, added = previous - current, current - previous
        deleted = db.executemany(
            "DELETE FROM monitor_allocations WHERE profile_id = ? AND screen_key = ? AND owner = ?",
            ((key, screen, owner) for screen, owner in removed),
        )
        inserted = db.executemany(_INSERT_MONITOR, ((key, screen, owner) for screen, owner in added))
        if deleted.rowcount != len(removed) or inserted.rowcount != len(added):
            raise ValueError("Monitor allocation changed in another session")

    def rename(self, profile_id: str, name: str) -> None:
        name = normalize_name(name)
        with self._write() as db:
            try:
                result = db.execute(
                    "UPDATE profiles SET name = ?, name_key = ? WHERE id = ?",
                    (name, name_key(name), profile_id),
                )
            except sqlite3.IntegrityError as exc:
                if exc.sqlite_errorcode == sqlite3.SQLITE_CONSTRAINT_UNIQUE:
                    raise DuplicateName(name) from exc
                raise
            if not result.rowcount:
                raise KeyError(profile_id)

    def remove(self, profile_id: str) -> tuple[str, ...]:
        with self._write() as db:
            references = credential_references(db, profile_id)
            connection = obs.read(db, profile_id)
            if not db.execute("DELETE FROM profiles WHERE id = ?", (profile_id,)).rowcount:
                raise KeyError(profile_id)
        obs.discard(profile_id, connection)
        collect(asset_directory(self._path, profile_id), set())
        collect(bible_asset_directory(self._path, profile_id), set())
        return references
