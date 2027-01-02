"""A profile package is a reviewed copy, independent of the source and the current session."""

import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from threading import Event
from zipfile import ZipFile

import pytest
from PySide6.QtCore import QObject
from PySide6.QtGui import QGuiApplication, QImage

from solin.core.cameras import vault
from solin.core.hosted_meeting.settings import RoomSettings
from solin.core.media import managed_images
from solin.core.remote_control.settings import NetworkInterfaceSelection, RemoteControlSettingsSnapshot
from solin.features.automations.model import Automation, Binding, Rule
from solin.features.bible.projection.storage import PersonalTheme, ThemeRepository
from solin.features.bible.projection.themes import THEMES
from solin.features.compositions.model import Document, Layer, Preset
from solin.features.compositions.repository import Library, Repository
from solin.features.media_panel.storage import GroupCommand
from solin.features.meetings.model import Meeting, Schedule
from solin.features.obs.model import ObsSettings
from solin.features.profiles.model import (
    BackgroundSongOptions,
    BibleFont,
    Options,
    ProfileData,
    WindowPlacement,
    ZoomOptions,
)
from solin.features.profiles.repository import DuplicateName, ProfileRepository
from solin.features.profiles.worker import Command, StorageWorker
from tests.support.qt import dispose

DATA = ProfileData(
    options=Options("pt_BR", 2, 0.35, 1.25, media_language="T", video_quality=720, share_x=15, share_y=22),
    schedule=Schedule(weekend=Meeting(0, "10:30")),
    automation=Automation(
        (Binding("next", "media.next", "F2"),),
        (Rule("share", "media_started", "F4", True),),
    ),
    monitor_allocations=(("external", "timer"),),
    zoom=ZoomOptions(mute_during_playback=True),
    background_song=BackgroundSongOptions(enabled=True, volume=41),
    room=RoomSettings(hall_name="North", pinned=True),
    remote=RemoteControlSettingsSnapshot(
        location_name="North", network_selection=NetworkInterfaceSelection.create("local", "10.1.2.3")
    ),
    obs=ObsSettings(port=4456, default_scene="Welcome"),
    window=WindowPlacement("main", 30, 30, 980, 630, "maximized"),
    bible_fonts=(BibleFont("night", "Arial", 110, reference="chapter"),),
)


@pytest.fixture
def archive(tmp_path):
    path = tmp_path / "São Paulo #1.solinprofile"
    with closing(ProfileRepository(tmp_path / "local.sqlite")) as repo:
        key = repo.create("São Paulo", DATA)
        repo.export_profile(key, path)
        yield repo, path, key


def _rewrite(path: Path, edit):
    with ZipFile(path) as source:
        content = {name: source.read(name) for name in source.namelist()}
    manifest = json.loads(content["manifest.json"])
    edit(manifest)
    content["manifest.json"] = json.dumps(manifest).encode()
    with ZipFile(path, "w") as destination:
        for name, data in content.items():
            destination.writestr(name, data)


def test_confirmation_uses_only_reviewed_bytes_and_allocates_an_independent_identity(archive):
    repo, path, original = archive
    before = repo.load(original)
    preview = repo.inspect_profile(path)
    assert not preview.skipped and preview.name != "São Paulo"
    assert repo.load_catalog() == {original: "São Paulo"}
    repo.export_profile(repo.create("Another"), path)
    key, name = repo.confirm_import()
    assert key != original and name == preview.name
    repo.close()
    assert repo.load(key) == DATA == repo.load(original)
    assert repo.load(key).remote_code != before.remote_code
    with pytest.raises(ValueError):
        repo.confirm_import()


def test_future_options_report_exact_losses_preserving_supported_siblings(archive):
    repo, path, original = archive

    def extend(manifest):
        manifest["profile"]["solin"] = "99.10.0"
        settings = manifest["profile"]["settings"]
        settings["options"].update(theme=19, future_layout=True, share_x="unknown")
        settings["zoom"]["future_mode"] = 2
        settings["room"].update(quality="4K", hall_feed_mode="device", hall_feed_id="input")
        settings["schedule"]["weekend"]["day"] = 8
        settings["automation"]["rules"][0]["event"] = "future"
        settings["future_feature"] = {}

    _rewrite(path, extend)
    preview = repo.inspect_profile(path)
    assert set(preview.skipped) == {
        "options.theme",
        "options.future_layout",
        "options.share_x",
        "options.share_y",
        "zoom.future_mode",
        "room.quality",
        "schedule",
        "automation",
        "future_feature",
    }
    assert repo.load_catalog() == {original: "São Paulo"}
    key, _ = repo.confirm_import()
    expected = replace(DATA.options, theme=Options().theme, share_x=-1, share_y=-1)
    room = replace(DATA.room, hall_feed_mode="device", hall_feed_id="input")
    assert repo.load(key) == replace(
        DATA, options=expected, schedule=None, automation=Automation(), room=room
    )


def test_older_profile_uses_current_defaults_and_preserves_explicit_values(archive):
    repo, path, _ = archive

    def earlier(manifest):
        manifest["profile"].update(solin="25.1.0", settings={"options": {"theme": 1, "volume": 0}})

    _rewrite(path, earlier)
    with closing(ProfileRepository(path.with_name("destination.db"))) as destination:
        preview = destination.inspect_profile(path)
        assert not preview.skipped
        key, _ = destination.confirm_import()
        assert destination.load(key) == ProfileData(options=Options(theme=1, volume=0))


def test_worker_recovers_connection_without_losing_reviewed_import(archive, monkeypatch):
    _, path, _ = archive

    def fail_read(store, command):
        raise sqlite3.OperationalError

    monkeypatch.setattr(ProfileRepository, "panel_groups", fail_read)
    app = QGuiApplication.instance() or QGuiApplication([])
    owner = QObject(app)
    worker = StorageWorker(path.with_name("destination.sqlite3"), owner)
    worker.start()
    try:
        existing = worker.submit(Command("create", name="Local")).result(timeout=5).selected
        review = worker.submit(Command("profileRead", path=path)).result(timeout=5)
        assert review.preview is not None
        path.unlink()
        worker.submit_panel_groups(GroupCommand(existing, "meeting:1"))
        imported = worker.submit(Command("profileImport")).result(timeout=5)
        assert not imported.error
        catalog = worker.submit(Command("leave")).result(timeout=5).catalog
        assert catalog == {existing: "Local", imported.command.profile_id: review.preview.name}
    finally:
        worker.finish()
        dispose(owner)


def test_cancel_failed_inspection_and_name_race_never_reuse_a_pending_copy(archive):
    repo, path, original = archive
    repo.inspect_profile(path)
    repo.cancel_import()
    with pytest.raises(ValueError):
        repo.confirm_import()
    preview = repo.inspect_profile(path)
    other = repo.create(preview.name)
    with pytest.raises(DuplicateName):
        repo.confirm_import()
    repo.inspect_profile(path)
    path.write_bytes(b"Not a profile")
    with pytest.raises(ValueError):
        repo.inspect_profile(path)
    with pytest.raises(ValueError):
        repo.confirm_import()
    assert repo.load_catalog() == {original: "São Paulo", other: preview.name}


@pytest.mark.parametrize("defect", ["version", "format", "settings", "asset", "nonfinite", "name"])
def test_malformed_or_incompatible_packages_are_not_offered_for_partial_import(archive, defect):
    repo, path, key = archive

    def damage(manifest):
        profile = manifest["profile"]
        match defect:
            case "version":
                manifest["schema_version"] += 1
            case "format":
                manifest["format"] = "other"
            case "settings":
                profile["settings"] = {}
            case "asset":
                profile["images"] = ["../file.png"]
            case "nonfinite":
                profile["settings"]["options"]["volume"] = float("nan")
            case "name":
                profile["name"] = "  "

    _rewrite(path, damage)
    with pytest.raises(ValueError):
        repo.inspect_profile(path)
    assert repo.load_catalog() == {key: "São Paulo"}


def test_no_local_access_records_can_cross_either_boundary(archive, monkeypatch):
    repo, path, original = archive
    for method in ("resolve", "store", "discard"):
        monkeypatch.setattr(vault, method, lambda *args: pytest.fail("Credential vault accessed"))
    reference = "e" * 32
    with closing(sqlite3.connect(path.with_name("local.sqlite"))) as db, db:
        db.execute("UPDATE obs_preferences SET enabled=1,credential_ref=?", (reference,))
        db.execute("UPDATE room_preferences SET devices_json=?", ('[{"secret":"private"}]',))
    repo.export_profile(original, path)
    with ZipFile(path) as package:
        manifest = package.read("manifest.json")
        assert reference.encode() not in manifest and original.encode() not in manifest
        assert b"private" not in manifest and b"credentials" not in manifest

    def inject(manifest):
        settings = manifest["profile"]["settings"]
        settings["room"].update(devices_json="[]", links_json="{}")
        settings["remote"]["media_credentials"] = {}
        settings["obs"]["password"] = "secret"
        settings["remote_code"] = "ABCD"

    _rewrite(path, inject)
    assert set(repo.inspect_profile(path).skipped) == {
        "obs.password",
        "room.devices_json",
        "room.links_json",
        "remote.media_credentials",
        "remote_code",
    }
    key, _ = repo.confirm_import()
    assert repo.load(key) == DATA


def test_artwork_is_deduplicated_and_rolled_back_with_the_profile(archive):
    repo, path, original = archive
    database = path.with_name("local.sqlite")
    themes = ThemeRepository(database, original)
    compositions = Repository(database, original)
    source = path.with_name("picture.png")
    image = QImage(24, 18, QImage.Format.Format_RGB32)
    image.fill(0xFF123456)
    assert image.save(str(source))
    name = managed_images.store_image(source, themes.assets, Event())
    assert managed_images.store_image(source, compositions.assets, Event()) == name
    theme = PersonalTheme("1" * 32, "Custom", replace(THEMES["night"], image=name))
    themes.save(0, (theme,))
    document = Document((Layer("picture", "image", "Picture", source=name),))
    library = Library((Preset("id", "Mine", document),))
    compositions.save(library)
    repo.export_profile(original, path)
    with ZipFile(path) as package:
        assert package.namelist().count("assets/" + name) == 1
    target = path.with_name("other.sqlite")
    with closing(ProfileRepository(target)) as destination:
        assert not destination.inspect_profile(path).skipped
        with closing(sqlite3.connect(target)) as db, db:
            db.execute("""CREATE TRIGGER reject BEFORE INSERT ON bible_theme_libraries
                       BEGIN SELECT RAISE(ABORT, 'full'); END""")
        with pytest.raises(sqlite3.IntegrityError):
            destination.confirm_import()
        assert not destination.load_catalog()
        assert not list(target.parent.glob("other.sqlite.*/*"))
        with closing(sqlite3.connect(target)) as db, db:
            db.execute("DROP TRIGGER reject")
        destination.inspect_profile(path)
        path.unlink()
        key, _ = destination.confirm_import()
        copied = ThemeRepository(target, key)
        layouts = Repository(target, key)
        assert copied.load()[1] == (theme,) and layouts.load() == library
        for folder in (copied.assets, layouts.assets):
            assert not managed_images.load_image(folder, name).isNull()


def test_failed_replacement_preserves_the_previous_export(archive, monkeypatch):
    repo, path, original = archive
    before = path.read_bytes()

    def fail(*args):
        raise OSError("Read-only destination")

    monkeypatch.setattr("os.replace", fail)
    with pytest.raises(OSError):
        repo.export_profile(original, path)
    assert path.read_bytes() == before
    assert not list(path.parent.glob("*.part"))
