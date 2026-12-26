import os
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import date, timedelta
from threading import Event
from time import time

from solin.core.jw import languages
from solin.core.media.catalog import download_path
from solin.core.media.framing import IDENTITY_IMAGE_TRANSFORM, ImageTransform
from solin.features.media_tree.repository import TreeCommand
from solin.features.meetings.maintenance import collect
from solin.features.meetings.publication_models import MeetingMedia, WeekData
from solin.features.meetings.records import Edition, MeetingKey
from solin.features.meetings.storage import MeetingCommand
from solin.features.meetings.tree_builder import MeetingTreeBuilder
from solin.features.meetings.tree_types import iter_nodes
from solin.features.profiles.repository import ProfileRepository


def test_catalog_reuses_recent_entries_and_keeps_last_good_copy_offline(tmp_path, monkeypatch):
    def offline(url):
        raise OSError("offline")

    monkeypatch.setattr(
        languages,
        "read_json",
        lambda url: {
            "languages": [
                {"code": "ASL", "vernacular": "ASL", "isSignLanguage": True},
                {"code": "pair", "vernacular": "pair", "isLangPair": True},
            ]
        },
    )
    catalog = languages.load(tmp_path)
    assert catalog.signs == {"ASL"} and len(catalog.entries) == 1
    monkeypatch.setattr(languages, "read_json", offline)
    assert languages.load(tmp_path) == catalog
    old = time() - 31 * 86400
    os.utime(tmp_path / "languages.json", (old, old))
    assert languages.load(tmp_path) == replace(catalog, stale=True)


def test_refresh_respects_deletions_title_edits_and_expiry(tmp_path):
    database = tmp_path / "profiles.db"
    store = ProfileRepository(database)
    try:
        profile = store.create("Local")
        key = MeetingKey("mwb", date(2026, 12, 14), "E", False)

        def publish(count, *, complete=True):
            week = WeekData(
                mwb_all_media=[
                    MeetingMedia(multimedia_id=i, label=f"Video {i}", key_symbol="x", track=i)
                    for i in range(1, count + 1)
                ]
            )
            nodes = MeetingTreeBuilder().build_midweek(week)
            nodes[0]["children"][0]["resolved_url"] = "https://example.invalid/v.mp4"
            dependencies = [{"pub": "mwb", "issue": "1", "checksum": str(count)}]
            edition = Edition("Title", "1", "", nodes, dependencies, complete)
            return store.meeting(MeetingCommand("publish", profile, "t", key, edition)).snapshots[0]

        publish(2)
        tree = store.tree(TreeCommand(profile, key.context))
        section, first, second, *others = tree.nodes
        edited = (replace(section, title="Personal"), replace(first, title="Operator"), *others)
        store.tree(TreeCommand(profile, key.context, tree.revision, edited))
        snapshot = publish(3)
        refreshed = store.tree(TreeCommand(profile, key.context))
        assert len(snapshot.sources) == 2
        assert refreshed.nodes[0].title == "Personal"
        assert section.id not in snapshot.section_codes
        assert snapshot.section_codes
        partial = publish(1, complete=False)
        assert not partial.complete and partial.dependencies == snapshot.dependencies
        assert {s.key for s in partial.sources} == {s.key for s in snapshot.sources}
        assert second.id not in {n.id for n in refreshed.nodes}
        assert first.id in {n.id for n in refreshed.nodes if n.title == "Operator"}
        media = tmp_path / "media"
        media.mkdir()
        file = download_path(media, "https://example.invalid/v.mp4")
        file.write_bytes(b"video")
        old = time() - 3 * 86400
        os.utime(file, (old, old))
        original = media / "user.mp4"
        original.touch()
        os.utime(original, (old, old))
        collect(database, Event())
        assert file.exists()
        result = store.meeting(MeetingCommand("catalog", profile, "t", oldest=key.day + timedelta(days=7)))
        assert not result.snapshots
        collect(database, Event())
        assert file.exists() and original.exists()
    finally:
        store.close()


def test_unchanged_refresh_preserves_exact_framing_and_cannot_undo_a_reset(tmp_path):
    key = MeetingKey("wt", date(2026, 12, 14), "E", False)
    image = MeetingMedia(multimedia_id=1, mime_type="image/jpeg", file_path="image.jpg")
    nodes = MeetingTreeBuilder().build_weekend(WeekData(wt_all_media=[image]))
    with closing(ProfileRepository(tmp_path / "profiles.db")) as store:
        profile = store.create("Local")
        read = TreeCommand(profile, key.context)
        publish = MeetingCommand("publish", profile, "t", key, Edition("Title", "1", "", nodes, [], True))
        store.meeting(publish)
        original = store.tree(read)
        transform = ImageTransform(1.23456789)
        edited = tuple(
            replace(n, framing=transform) if n.media_type == "image" else n for n in original.nodes
        )
        saved = store.tree(replace(read, revision=original.revision, nodes=edited))
        assert store.meeting(publish).snapshots[0].revision == saved.revision
        assert store.tree(read).nodes == edited
        reset = store.tree(replace(read, revision=saved.revision, nodes=original.nodes))
        picture = next(n for n in iter_nodes(nodes) if n.get("media_type") == "image")
        picture["image_framing"] = transform.to_record()
        assert store.meeting(publish).snapshots[0].revision == reset.revision
        assert store.tree(read).nodes == original.nodes


def test_image_framing_follows_compatible_occurrences_through_refresh_hide_and_restore(tmp_path):
    database = tmp_path / "profiles.db"
    key = MeetingKey("mwb", date(2026, 12, 14), "E", False)
    source = {"pub": "mwb", "issue": "1", "language": "E", "member": "picture.jpg"}
    image = MeetingMedia(
        multimedia_id=1, mime_type="image/jpeg", file_path="old.jpg", publication_source=source
    )
    with closing(ProfileRepository(database)) as store:
        profile = store.create("Local")
        read = TreeCommand(profile, key.context)

        def publish(item):
            nodes = MeetingTreeBuilder().build_midweek(WeekData(mwb_all_media=[item]))
            edition = Edition("Title", "1", "", nodes, [], True)
            return store.meeting(MeetingCommand("publish", profile, "t", key, edition)).snapshots[0]

        def edit(**changes):
            tree = store.tree(read)
            nodes = tuple(replace(n, **changes) if n.media_type == "image" else n for n in tree.nodes)
            return store.tree(replace(read, revision=tree.revision, nodes=nodes))

        publish(image)
        transform = ImageTransform(1.5, 0.1, -0.2)
        saved = edit(framing=transform)
        assert not publish(replace(image, file_path="new.jpg")).can_restore
        refreshed = store.tree(read)
        picture = next(n for n in refreshed.nodes if n.media_type == "image")
        assert picture.path == "new.jpg" and picture.framing == transform
        assert picture.id in saved.tree.by_id
        hidden = store.tree(replace(read, revision=refreshed.revision, nodes=()))
        store.close()
        assert publish(image).can_restore
        restored = store.tree(replace(read, revision=hidden.revision, restore=True))
        assert restored.tree.by_id[picture.id].framing == transform
        edit(title="Renamed")
        reset = edit(framing=IDENTITY_IMAGE_TRANSFORM)
        restored = store.tree(replace(read, revision=reset.revision, restore=True))
        assert restored.tree.by_id[picture.id].framing == IDENTITY_IMAGE_TRANSFORM
        with closing(sqlite3.connect(database)) as db:
            assert not db.execute(
                "SELECT 1 FROM meeting_origins WHERE payload LIKE '%image_framing%'"
            ).fetchall()
            assert "image_framing" not in db.execute("SELECT canonical FROM meetings").fetchone()[0]
        edit(framing=transform)
        publish(replace(image, publication_source=dict(source, member="other.jpg")))
        assert store.tree(read).tree.by_id[picture.id].framing == IDENTITY_IMAGE_TRANSFORM


def test_restore_is_revision_checked_and_survives_reopen_and_publication_refresh(tmp_path):
    database = tmp_path / "profiles.db"
    key = MeetingKey("mwb", date(2026, 12, 14), "E", False)
    week = WeekData(
        mwb_all_media=[MeetingMedia(key_symbol="x", track=track, label=str(track)) for track in (1, 2)]
    )
    edition = Edition("Title", "1", "", MeetingTreeBuilder().build_midweek(week), [], True)
    store = ProfileRepository(database)
    try:
        profile = store.create("Local")
        publish = MeetingCommand("publish", profile, "t", key, edition)
        read = MeetingCommand("read", profile, "t", key)
        assert not store.meeting(publish).snapshots[0].can_restore
        original = store.tree(TreeCommand(profile, key.context))
        section, first, second, *tail = original.nodes
        alongside = replace(first, id="extra", path="extra.mp4", title="Extra")
        folded = replace(section, collapsed=True)
        layout = (folded, first, alongside, second, *tail)
        saved = store.tree(TreeCommand(profile, key.context, original.revision, layout))
        assert not store.meeting(read).snapshots[0].can_restore
        moved = store.tree(
            TreeCommand(profile, key.context, saved.revision, (folded, second, alongside, first, *tail))
        )
        assert store.meeting(read).snapshots[0].can_restore
        edited = store.tree(
            TreeCommand(
                profile,
                key.context,
                moved.revision,
                (replace(folded, title="Local"), alongside, second, *tail),
            )
        )
        stale = store.tree(TreeCommand(profile, key.context, moved.revision, restore=True))
        assert stale.error == "conflict"
        store.close()
        assert store.meeting(read).snapshots[0].can_restore
        result = store.tree(TreeCommand(profile, key.context, edited.revision, restore=True))
        assert result.nodes == layout
        assert not store.meeting(read).snapshots[0].can_restore
        assert not store.meeting(publish).snapshots[0].can_restore
        assert store.tree(TreeCommand(profile, key.context)).nodes == layout
    finally:
        store.close()
