from contextlib import closing
from dataclasses import replace
from pathlib import Path
from threading import Event

import pytest

from solin.features.ingest.pipeline import export, prepare
from solin.features.media_tree.details import MediaDetails
from solin.features.media_tree.domain import Node
from solin.features.media_tree.repository import TreeCommand
from solin.features.playlists.repository import CatalogCommand
from solin.features.profiles.repository import ProfileRepository


@pytest.mark.parametrize("suffix", [".solinplaylist", ".jwlplaylist"])
def test_catalog_roundtrip_preserves_duplicate_cuts_and_owns_embedded_bytes(tmp_path, suffix):
    db = tmp_path / "profiles.db"
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"video")
    nodes = (
        Node("s", "section", "First", color="#9c4354"),
        Node("g", "subsection", "Group", "s"),
        Node("t", "marker", "Marker", "g"),
        Node(
            "a",
            "media",
            "A",
            "g",
            path=str(path),
            media_type="video",
            details=MediaDetails(1000001, 0, 20000000),
        ),
        Node(
            "b", "media", "B", path=str(path), media_type="video", details=MediaDetails(0, 2000001, 20000000)
        ),
    )
    with closing(ProfileRepository(db)) as repo:
        profile = repo.create("Profile")
        created = repo.playlists(CatalogCommand(profile, "create", name="Test", nodes=nodes))
        (entry,) = created.entries
        assert entry.count == 2 and entry.cover and entry.cover.title == "A"
        temp = tmp_path / ("test" + suffix)
        assert export(db, profile, created.context, entry.name, temp, Event())
        batch = prepare((str(temp),), {}, tmp_path / "storage" / "stage", 720, Event())
        a, b = [n for n in batch.nodes if n.kind == "media"]
        assert a.path == b.path and Path(a.path).read_bytes() == b"video"
        assert a.details.start_trim_ticks == 1000001 and b.details.end_trim_ticks == 2000001
        if suffix == ".solinplaylist":
            assert [n.title for n in batch.nodes] == [n.title for n in nodes]
            assert a.parent == batch.nodes[1].id and not b.parent


@pytest.mark.parametrize(
    ("suffix", "symbol"), [(".solinplaylist", "nwt"), (".jwlplaylist", "nwt"), (".jwlplaylist", " NWT ")]
)
def test_chapter_and_passages_keep_distinct_books_and_exact_cuts(tmp_path, suffix, symbol):
    from solin.features.playlists.mapping import decode
    from solin.features.playlists.transfer import import_native_playlist, read_jwlplaylist

    db = tmp_path / "profiles.db"
    details = MediaDetails(
        base_duration_ticks=600_000_001,
        key_symbol=symbol,
        language="T",
        meps_language=5,
        source_url="https://example.invalid/chapter.mp3",
        book_number=43,
        track=3,
        checksum="a" * 32,
    )
    chapter = Node(
        "a",
        "media",
        "Chapter",
        path=details.source_url,
        media_type="audio",
        duration=60000,
        details=details,
    )
    cut = replace(
        details.cut(50_000_001, 450_000_000, details.base_duration_ticks),
        requested_verses=((16, 18), (20, 22)),
    )
    nodes = (
        chapter,
        replace(chapter, id="b", title="Cut", details=cut),
        replace(chapter, id="c", path="pending:c", details=replace(details, book_number=42, source_url="")),
    )
    with closing(ProfileRepository(db)) as repo:
        profile = repo.create("Local")
        created = repo.playlists(CatalogCommand(profile, "create", name="Study", nodes=nodes))
        assert repo.tree(TreeCommand(profile, created.context)).nodes == nodes
        path = tmp_path / ("study" + suffix)
        assert export(db, profile, created.context, "Study", path, Event())
    native = suffix == ".solinplaylist"
    read = import_native_playlist if native else read_jwlplaylist
    a, b, c = decode(read(path, tmp_path / "stage"))
    assert len({a.id, b.id, c.id}) == 3
    assert [n.details.book_number for n in (a, b, c)] == [43, 43, 42]
    assert all(n.details.track == 3 and n.details.language == "T" for n in (a, b, c))
    assert c.pending and not a.details.trimmed
    assert b.details.start_trim_ticks == cut.start_trim_ticks
    assert b.details.end_trim_ticks == cut.end_trim_ticks
    assert b.details.base_duration_ticks == cut.base_duration_ticks
    if native:
        assert a.path == b.path == chapter.path
        assert b.details == cut
        assert all(n.details.checksum == details.checksum for n in (a, b, c))
    else:
        assert a.pending and b.pending


@pytest.mark.parametrize("invalid", [[(3, 1)], [[1, 3], [3, 4]], [[True, 2]], [[1]], [[1, 1000]]])
def test_invalid_verse_ranges_do_not_become_whole_chapter_selections(invalid):
    with pytest.raises(ValueError):
        MediaDetails.from_item(dict(key_symbol="nwt", book_number=43, track=3, requested_verses=invalid))


def test_profile_scoped_temporary_save_and_stale_removal(tmp_path):
    with closing(ProfileRepository(tmp_path / "profiles.db")) as repo:
        p = repo.create("A")
        q = repo.create("B")
        (entry,) = repo.playlists(CatalogCommand(p, "create", name="Test", temporary=True)).entries
        assert not repo.playlists(CatalogCommand(q)).entries
        assert not repo.playlists(
            CatalogCommand(p, "save", entry.context, "List", revision=entry.revision)
        ).error
        assert repo.playlists(CatalogCommand(p, "create", name=" LIST ")).error == "duplicate"
        repo.playlists(CatalogCommand(p, "create", name="Other", temporary=True))
        repo.tree(TreeCommand(p, entry.context, entry.revision, (Node("s", "section", "Name"),)))
        assert (
            repo.playlists(CatalogCommand(p, "remove", entry.context, revision=entry.revision)).error
            == "conflict"
        )
        (saved,) = repo.playlists(CatalogCommand(p, "start")).entries
        assert saved.name == "List" and not saved.temporary


def test_collection_waits_for_last_profile_and_leaves_other_files_alone(tmp_path):
    from solin.features.ingest.assets import collect, promote_asset

    stage = tmp_path / "playlist_media" / "stage"
    stage.mkdir(parents=True)
    staged = stage / "one.jpg"
    staged.write_bytes(b"shared")
    path = Path(promote_asset(str(staged), stage, Event()))
    unrelated = path.with_name("photo.jpg")
    unrelated.write_bytes(b"original")
    database = tmp_path / "profiles.db"
    with closing(ProfileRepository(database)) as repo:
        contexts = []
        for name in ("First", "Other"):
            profile = repo.create(name)
            nodes = (Node("1", "media", "Cover", path=str(path), media_type="image"),)
            context = repo.playlists(CatalogCommand(profile, "create", name=name, nodes=nodes)).context
            contexts.append((profile, context))
        for profile, context in contexts:
            collect(database)
            assert path.is_file()
            assert not repo.playlists(CatalogCommand(profile, "remove", context, revision=1)).error
        collect(database)
        assert not path.exists() and unrelated.read_bytes() == b"original"


def test_upgrade_removes_only_the_discarded_validation_tree(tmp_path):
    import sqlite3

    database = tmp_path / "profiles.db"
    with closing(ProfileRepository(database)) as repo:
        profile = repo.create("First")
        source = tmp_path / "one.png"
        source.write_bytes(b"original")
        nodes = (Node("file", "media", "Cover", path=str(source), media_type="image"),)
        for context in ("workspace", "unrelated"):
            repo.tree(TreeCommand(profile, context, nodes=nodes))
    with closing(sqlite3.connect(database)) as db:
        db.execute("PRAGMA user_version=24")
    with closing(ProfileRepository(database)) as repo:
        assert not repo.tree(TreeCommand(profile, "workspace")).revision
        assert repo.tree(TreeCommand(profile, "unrelated")).nodes == nodes
        assert source.read_bytes() == b"original"
