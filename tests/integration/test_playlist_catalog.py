from contextlib import closing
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
