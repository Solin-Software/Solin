import os
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import date, timedelta
from threading import Event
from time import time

import pytest

from solin.core.jw import bible, languages, publication_links
from solin.core.media.catalog import download_path
from solin.core.media.framing import IDENTITY_IMAGE_TRANSFORM, ImageTransform
from solin.features.media_tree.details import MediaDetails
from solin.features.media_tree.domain import Node
from solin.features.media_tree.repository import TreeCommand
from solin.features.meetings import preparation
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


def test_manual_passages_survive_reopen_refresh_and_restore_without_artwork_lookup(tmp_path):
    key = MeetingKey("mwb", date(2026, 12, 14), "E", False)
    week = WeekData(mwb_all_media=[MeetingMedia(key_symbol="x", track=1)])
    edition = Edition("Title", "1", "", MeetingTreeBuilder().build_midweek(week), [], True)
    with closing(ProfileRepository(tmp_path / "profiles.db")) as store:
        profile = store.create("Local")
        publish = MeetingCommand("publish", profile, "t", key, edition)
        read = TreeCommand(profile, key.context)
        store.meeting(publish)
        original = store.tree(read)
        section, *tail = original.nodes
        details = MediaDetails(
            1_000_001,
            4_000_000,
            60_000_009,
            "nwt",
            3,
            language="T",
            book_number=43,
            checksum="c" * 32,
            requested_verses=((16, 18),),
        )
        first = Node(
            "one",
            "media",
            "Edited",
            section.id,
            path="https://example.invalid/j.mp3",
            media_type="audio",
            duration=6000,
            details=details,
        )
        second = replace(first, id="two", details=replace(details, requested_verses=((20, 22),)))
        edited = (replace(section, title="Custom"), first, second, *tail)
        store.tree(replace(read, revision=original.revision, nodes=edited))
        store.close()
        for command in (MeetingCommand("read", profile, "t", key), publish):
            snapshot = store.meeting(command).snapshots[0]
            assert store.tree(read).nodes == edited
            passages = [s for s in snapshot.sources if s.url == first.path]
            assert len(passages) == 2
            assert all(not s.needs_resolution and s.checksum == details.checksum for s in passages)
        result = store.tree(replace(read, revision=store.tree(read).revision, restore=True))
        assert result.nodes == (section, first, second, *tail)


def test_pending_meeting_chapters_resolve_by_book_and_audio_language(tmp_path, monkeypatch):
    key = MeetingKey("mwb", date(2026, 12, 14), "S", True)
    edition = Edition("Title", "1", "", [], [], True)
    calls = []

    def chapter(language, book, number):
        calls.append((language, book, number))
        return publication_links.PubMediaFile(
            f"https://example.invalid/{language}-{book}.mp3",
            checksum=f"{book:032x}",
            duration_ticks=60_000_009,
        )

    monkeypatch.setattr(bible, "resolve", chapter)
    monkeypatch.setattr(publication_links, "read_json", lambda url: pytest.fail(url))
    with closing(ProfileRepository(tmp_path / "profiles.db")) as store:
        profile = store.create("Local")
        store.meeting(MeetingCommand("publish", profile, "t", key, edition))
        read = TreeCommand(profile, key.context)
        base = MediaDetails(1_000_001, 4_000_000, 60_000_009, key_symbol="nwt", track=3)
        nodes = tuple(
            Node(
                str(i),
                "media",
                "Custom",
                path=f"pending:{i}",
                media_type="audio",
                details=replace(base, language=language, book_number=book),
            )
            for i, (language, book) in enumerate([("T", 43), ("T", 43), ("E", 43), ("T", 42)])
        )
        stale = replace(
            nodes[0], id="old", path="pending:old", details=replace(nodes[0].details, checksum="b" * 32)
        )
        unverified = replace(
            nodes[0], id="cut", path="pending:cut", details=replace(nodes[0].details, base_duration_ticks=0)
        )
        store.tree(replace(read, revision=store.tree(read).revision, nodes=(*nodes, stale, unverified)))
        snapshot = store.meeting(MeetingCommand("read", profile, "t", key)).snapshots[0]
        patches = []
        preparation.resolve(
            key, tuple(s for s in snapshot.sources if s.needs_resolution), Event(), patches.extend, 720
        )
        assert calls == [("T", 43, 3), ("E", 43, 3), ("T", 42, 3)]
        store.meeting(MeetingCommand("resolve", profile, "t", key, patches=tuple(patches)))
        saved = store.tree(read).nodes
        assert saved[-2:] == (stale, unverified)
        for node in saved[:-2]:
            d = node.details
            assert node.path == f"https://example.invalid/{d.language}-{d.book_number}.mp3"
            assert d.checksum == f"{d.book_number:032x}"
            assert d.start_trim_ticks == base.start_trim_ticks and d.base_duration_ticks == 60_000_009


def test_meeting_does_not_bind_unverified_cuts_to_a_durationless_recording(tmp_path, monkeypatch):
    key = MeetingKey("mwb", date(2026, 12, 14), "E", False)
    edition = Edition("Title", "1", "", [], [], True)
    link = publication_links.PubMediaFile("https://example.invalid/chapter.mp3", checksum="a" * 32)
    monkeypatch.setattr(bible, "resolve", lambda *_: link)
    cut = MediaDetails(key_symbol="nwt", book_number=43, track=3, language="E").cut(
        10_000_000, 5_000_000, 600_000_001
    )
    pending = Node("a", "media", "Cut", path="pending:a", media_type="audio", details=cut)
    known = replace(pending, id="b", path="pending:b", details=replace(cut, checksum=link.checksum))
    with closing(ProfileRepository(tmp_path / "profiles.db")) as store:
        profile = store.create("Local")
        store.meeting(MeetingCommand("publish", profile, "t", key, edition))
        read = TreeCommand(profile, key.context)
        store.tree(replace(read, revision=store.tree(read).revision, nodes=(pending, known)))
        snapshot = store.meeting(MeetingCommand("read", profile, "t", key)).snapshots[0]
        patches = []
        preparation.resolve(key, snapshot.sources, Event(), patches.extend, 720)
        store.meeting(MeetingCommand("resolve", profile, "t", key, patches=tuple(patches)))
        store.close()
        unverified, verified = store.tree(read).nodes
        assert unverified == pending
        assert verified.path == link.url and verified.details.base_duration_ticks == cut.base_duration_ticks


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
