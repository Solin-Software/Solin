"""Room edits and migration through disposable profile databases."""

import json
import sqlite3
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pytest
from PySide6.QtCore import QObject, QSettings
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QSignalSpy

from solin.core.hosted_meeting.devices import ApprovedDevice, KeyKind, StaffRole, secret_hash
from solin.core.hosted_meeting.links import Link, LinkMode, LinksState
from solin.core.hosted_meeting.settings import (
    DEFAULT_WEB_PORT,
    HostedMeetingSettingsStore,
    MeetingQuality,
    RoomSettings,
)
from solin.features.meetings.model import Meeting, Schedule
from solin.features.profiles import legacy
from solin.features.profiles.controller import ProfileController
from solin.features.profiles.legacy import LegacyProfile, LegacySource
from solin.features.profiles.model import Changes, ProfileData
from solin.features.profiles.preferences import Preferences
from solin.features.profiles.repository import ProfileRepository
from solin.features.profiles.session import ProfileSession
from tests.support.qt import dispose
from tests.support.signals import wait_until


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "solin.sqlite3"


@pytest.fixture
def repository(path: Path) -> Iterator[ProfileRepository]:
    with closing(ProfileRepository(path)) as repo:
        yield repo


@pytest.fixture
def prefs() -> Iterator[Preferences]:
    owner = QObject()
    try:
        yield Preferences(ProfileData(), owner)
    finally:
        dispose(owner)


def _links() -> LinksState:
    state = LinksState(permanent=Link("k7m4p2", "123456"), secrets={"k7m4p2": "owner-secret"})
    return state.add_meeting(datetime(2030, 6, 9, 10, tzinfo=UTC), with_link=True)[0]


def _devices() -> list[dict[str, object]]:
    return [
        ApprovedDevice(
            "id", StaffRole.STAGE, "Stage", KeyKind.SECRET, secret_hash("example"), 123.0
        ).to_json()
    ]


def test_form_publishes_once_and_follows_current_schedule(prefs: Preferences) -> None:
    room = prefs.room
    assert not room.enabled() and not room.pinned() and room.schedule() is None
    assert room.quality() is MeetingQuality.SD and room.echo_cancellation()
    zoom = prefs.data.zoom
    changed = QSignalSpy(prefs.changed)
    updated = QSignalSpy(prefs.roomChanged)
    form = replace(room.snapshot, enabled=True, pinned=True, quality=MeetingQuality.HD, hall_name="East")
    assert room.apply(form)
    assert not room.apply(form)
    assert room.enabled() and room.pinned() and prefs.data.room == form
    assert (changed.count(), updated.count()) == (1, 1)
    schedule = Schedule(weekend=Meeting(0, "09:30"))
    prefs.setSchedule(schedule.as_map())
    assert room.schedule() == schedule
    prefs.setSchedule({})
    assert room.schedule() is None and updated.count() == 1
    prefs.frozen = True
    assert not room.apply(RoomSettings())
    room.set_pinned(False)
    assert room.snapshot == form and prefs.data.zoom == zoom


def test_worker_reads_are_detached_and_edits_require_owner(prefs: Preferences) -> None:
    room = prefs.room
    links, devices = _links(), _devices()
    room.set_links(links)
    room.set_devices(devices)
    devices.clear()
    links.secrets.clear()
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(room.links).result().secrets.clear()
        pool.submit(room.devices).result()[0].clear()
        with pytest.raises(RuntimeError):
            pool.submit(room.set_devices, []).result()
    assert room.links().secrets == {"k7m4p2": "owner-secret"}
    assert room.devices() == _devices()
    assert "owner-secret" not in repr(prefs.data)


def test_reopen_retry_isolation_and_delete(
    repository: ProfileRepository, path: Path, prefs: Preferences
) -> None:
    key = repository.create("East")
    other = repository.create("West")
    store = prefs.room
    store.set_enabled(True)
    store.set_pinned(True)
    store.set_link_mode(LinkMode.PER_MEETING)
    store.set_links(_links())
    store.set_devices(_devices())
    store.set_hall_name("  Main    Hall ")
    store.set_hall_level("12")
    store.set_hall_feed("device", "input", "Mixer")
    store.set_hall_feed_delay_ms(5500)
    store.set_remote_audio_device("output", "Speakers")
    submitted = prefs.take_changes()
    store.set_quality(MeetingQuality.AUDIO)
    store.set_echo_cancellation(False)
    store.set_web_port(65535)
    prefs.restore(submitted)
    repository.update(key, prefs.take_changes())
    repository.close()
    saved = repository.load(key)
    assert saved.room == store.snapshot
    assert saved.room.hall_name == "Main Hall" and saved.room.hall_feed_delay_ms == 5000
    assert saved.room.quality is MeetingQuality.AUDIO
    assert saved.room.link_mode is LinkMode.PER_MEETING
    assert repository.load(other).room == RoomSettings()
    repository.remove(key)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT profile_id FROM room_preferences").fetchall() == []


def test_stale_room_edit_cannot_restore_access_or_commit_other_changes(repository: ProfileRepository) -> None:
    room = HostedMeetingSettingsStore()
    room.set_devices(_devices())
    key = repository.create("East", ProfileData(room=room.snapshot))
    old = repository.load(key)
    revoked = replace(old, room=RoomSettings())
    repository.update(key, Changes(old, revoked))
    stale = replace(old, room=replace(old.room, pinned=True), options=replace(old.options, theme=1))
    with pytest.raises(ValueError):
        repository.update(key, Changes(old, stale))
    assert repository.load(key) == revoked


def test_explicit_import_reads_only_profile_projection_preferences(
    repository: ProfileRepository, path: Path
) -> None:
    registry = path.with_name("profiles.json")
    registry.write_text(
        '{"profiles":[{"id":"east","name":"East"},{"id":"west","name":"West"}]}', encoding="utf-8"
    )

    def settings(organization: str, application: str) -> QSettings:
        return QSettings(str(path.with_name(f"{organization}.{application}.ini")), QSettings.Format.IniFormat)

    source = settings("Solin_east", "ProjectionPrefs")
    links = _links()
    for name, value in {
        "provider": "solin",
        "panel_docked": "true",
        "hall_name": "East",
        "quality": "720p",
        "link_mode": "per_meeting",
        "link": json.dumps(links.to_json()),
        "devices": json.dumps(_devices()),
        "hall_level": "18",
        "hall_feed_delay_ms": "177",
        "hall_feed": json.dumps({"mode": "device", "device_id": "input", "display_name": "Mixer"}),
        "echo_cancellation": "false",
        "remote_audio_device": json.dumps({"id": "output", "name": "PA"}),
        "web_port": "9000",
    }.items():
        source.setValue(f"hosted_meeting/{name}", value)
    source.sync()
    original = Path(source.fileName()).read_bytes()
    with patch.object(legacy, "QSettings", side_effect=settings):
        profiles = LegacySource(lambda: registry, legacy._QtPreferences()).read()
    repository.import_profiles(profiles)
    keys = {name: key for key, name in repository.load_catalog().items()}
    east = repository.load(keys["East"])
    store = HostedMeetingSettingsStore(east.room)
    assert store.enabled() and store.pinned() and east.zoom.enabled
    assert store.quality() is MeetingQuality.HD and store.link_mode() is LinkMode.PER_MEETING
    assert store.hall_name() == "East" and store.web_port() == 9000
    assert store.hall_feed() == {"mode": "device", "device_id": "input", "display_name": "Mixer"}
    assert store.hall_level() == "18" and store.hall_feed_delay_ms() == 177
    assert not store.echo_cancellation() and store.remote_audio_device() == {"id": "output", "name": "PA"}
    assert store.links() == links and store.devices() == _devices()
    assert repository.load(keys["West"]).room == RoomSettings()
    assert Path(source.fileName()).read_bytes() == original


@pytest.mark.parametrize("with_room_devices", [False, True])
def test_import_separates_old_remote_approvals_from_room_devices(
    repository: ProfileRepository, with_room_devices: bool
) -> None:
    (stage,) = _devices()
    moderator = stage | {"device_id": "moderator", "role": "moderator"}
    remote = stage | {"device_id": "phone", "role": "remote"}
    approvals = [stage, moderator] if with_room_devices else []
    source = LegacyProfile(
        "east",
        "East",
        None,
        room_values={"provider": "solin", "devices": json.dumps([remote, *approvals])},
    )
    repository.import_profiles((source,))
    (profile,) = repository.load_catalog()
    imported = repository.load(profile)
    assert imported.room.enabled
    assert HostedMeetingSettingsStore(imported.room).devices() == approvals
    assert imported.remote == ProfileData().remote
    assert not repository.needs_profile_import()


@pytest.mark.parametrize(
    "invalid",
    [None, {"role": "stage"}, _devices()[0] | {"device_id": "other", "role": "unknown"}, *_devices()],
)
def test_remote_approval_does_not_mask_invalid_or_duplicate_room_entries(
    repository: ProfileRepository, invalid: object
) -> None:
    (stage,) = _devices()
    remote = stage | {"device_id": "phone", "role": "remote"}
    records = json.dumps([remote, stage, invalid])
    with pytest.raises(ValueError):
        repository.import_profiles((LegacyProfile("east", "East", None, room_values={"devices": records}),))
    assert repository.needs_profile_import()
    assert not repository.load_catalog()


def test_v29_upgrade_and_revision_17_retry_preserve_local_resets(
    repository: ProfileRepository, path: Path
) -> None:
    a, b = repository.create("East"), repository.create("West")
    source = LegacyProfile("east", "East", None, room_values={"provider": "solin"})
    other = replace(source, key="west", name="West", room_values={"link": "invalid"})
    repository.close()
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TABLE room_preferences")
        db.execute("PRAGMA user_version = 29")
        db.executemany(
            "INSERT INTO legacy_profiles VALUES (?, ?, 16)", [(source.source_id, a), (other.source_id, b)]
        )
    before = repository.load(a)
    assert before.room == RoomSettings()
    with pytest.raises(ValueError):
        repository.import_profiles((source, other))
    assert repository.load(a) == before
    local = repository.load(b)
    changed = replace(local, room=RoomSettings(enabled=True))
    repository.update(b, Changes(local, changed))
    repository.update(b, Changes(changed, local))
    repository.import_profiles((source, other))
    assert repository.load(a).room.enabled and repository.load(b) == local
    repository.import_profiles((replace(source, room_values={"link": "invalid"}),))
    repository.remove(a)
    repository.import_profiles((source,))
    assert repository.load_catalog() == {b: "West"}


def test_invalid_options_do_not_open_an_unintended_input() -> None:
    store = HostedMeetingSettingsStore()
    store.set_hall_feed("none")
    with pytest.raises(ValueError):
        store.set_hall_feed("device")
    assert store.hall_feed()["mode"] == "none"
    store.set_hall_feed_delay_ms(-1)
    store.set_web_port(65536)
    store.set_hall_level("loud")
    assert store.web_port() == DEFAULT_WEB_PORT and store.hall_feed_delay_ms() == 0
    assert store.hall_level() == "auto"


def test_links_prepared_during_activation_are_saved_without_another_edit(
    repository: ProfileRepository, path: Path
) -> None:
    app = QGuiApplication.instance() or QGuiApplication([])
    key = repository.create("East", ProfileData(room=RoomSettings(enabled=True)))
    owner = QObject()
    controller = ProfileController(path, owner)
    try:
        with (
            patch.object(ProfileSession, "start"),
            patch("solin.core.hosted_meeting.service.resolve_hub", return_value=None),
            patch("solin.core.hosted_meeting.service.lan_address", return_value="127.0.0.1"),
        ):
            controller.start()
            assert wait_until(controller.succeeded, lambda: controller.activeId == key)
            session = controller.session
            assert isinstance(session, ProfileSession)
            room = session.settings.room
            assert room.links().permanent is not None
            assert wait_until(session.storage.completed, lambda: repository.load(key).room == room.snapshot)
    finally:
        controller.shutdown()
        dispose(owner)
        del app
