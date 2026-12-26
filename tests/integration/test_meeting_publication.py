"""Worker contract using synthetic JWPUB packages, with no profile or network access."""

import hashlib
import sqlite3
from concurrent.futures import CancelledError
from contextlib import closing
from dataclasses import replace
from datetime import date
from io import BytesIO
from pathlib import Path
from threading import Event
from urllib.parse import parse_qs, urlsplit
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from solin.core.jw import archive, publication_links
from solin.core.jw.publication_links import PubMediaFile
from solin.core.media.publication_assets import PublicationAssetStore
from solin.features.media_tree.repository import TreeCommand
from solin.features.meetings import preparation, publication
from solin.features.meetings.maintenance import collect
from solin.features.meetings.memorial_calendar import memorial_date_for_year
from solin.features.meetings.policy import MeetingContentPolicy, Operation
from solin.features.meetings.records import Edition, MeetingKey
from solin.features.meetings.storage import MeetingCommand
from solin.features.meetings.tree_types import iter_nodes
from solin.features.profiles.repository import ProfileRepository
from tests.support.storage import create_database

MONDAY = date(2026, 12, 14)
BASE = "https://cfp2.jw-cdn.org/"
SCHEMA = """
CREATE TABLE DatedText(FirstDateOffset,DocumentId);
CREATE TABLE Document(DocumentId,Class,MepsDocumentId,Title);
CREATE TABLE Multimedia(MultimediaId, FilePath, MimeType, CategoryType, Label, Caption, KeySymbol, Track, IssueTagNumber, MepsDocumentId);
CREATE TABLE DocumentMultimedia(DocumentId, MultimediaId, BeginParagraphOrdinal);
"""
WEEK = """
INSERT INTO DatedText VALUES (20261214,1);
INSERT INTO Document VALUES (1,40,123,'Study');
INSERT INTO Multimedia VALUES
(1,'cover.jpg','image/jpeg',9,'','','',0,0,0),
(2,'','video/mp4',-1,'','','sjjm',14,0,0),
(3,'graphic.svg','image/svg+xml',0,'','','',0,0,0);
INSERT INTO DocumentMultimedia VALUES (1,1,1),(1,2,2),(1,2,3),(1,3,4);
"""
REFERENCES = """
CREATE TABLE DocumentExtract(DocumentId,ExtractId,BeginParagraphOrdinal);
CREATE TABLE Extract(ExtractId,Caption,RefMepsDocumentId,RefPublicationId);
CREATE TABLE RefPublication(RefPublicationId,UndatedSymbol,IssueTagNumber,PublicationType,Title);
INSERT INTO DocumentExtract VALUES(1,2,30),(1,3,31);
INSERT INTO Extract VALUES(2,'First',100,7),(3,'Second',101,7);
INSERT INTO RefPublication VALUES(7,'book',123,'Book','Book');
"""
BOOK = """
INSERT INTO Document VALUES(3,0,100,'A'),(4,0,101,'B');
INSERT INTO Multimedia VALUES(4,'picture.jpg','image/jpeg',0,'','','',0,0,0);
INSERT INTO DocumentMultimedia VALUES(3,4,1),(4,4,1);
"""


def _zip(entries: dict[str, bytes]) -> bytes:
    data = BytesIO()
    with ZipFile(data, "w", ZIP_DEFLATED) as z:
        for name, payload in entries.items():
            z.writestr(name, payload)
    return data.getvalue()


def _package(sql: str, **images: bytes) -> bytes:
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(SCHEMA + sql)
        contents = _zip({"publication.db": db.serialize(), **images})
    return _zip({"contents": contents})


class _Response(BytesIO):
    def __init__(self, payload: bytes):
        super().__init__(payload)
        self.headers = {"Content-Length": str(len(payload))}


@pytest.fixture
def packages(monkeypatch):
    files = {}

    def lookup(pub, language, issue, **kwargs):
        data = files.get((pub, issue))
        if data:
            return PubMediaFile(
                BASE + pub + "/" + issue, checksum=hashlib.md5(data, usedforsecurity=False).hexdigest()
            )
        return None

    def download(url):
        pub, issue = url.split("/")[-2:]
        return _Response(files[pub, issue])

    monkeypatch.setattr(publication, "archive_link", lookup)
    monkeypatch.setattr(archive, "open_resource", download)
    return files


def _fetch(root, kind="mwb", day=MONDAY, **kwargs):
    return publication.fetch(
        day,
        kind,
        "E",
        False,
        PublicationAssetStore(create_database(root / "managed")),
        lambda: False,
        lambda _: None,
        cache=root / "scratch",
        **kwargs,
    )


def test_week_with_references_uses_distinct_cache_and_revalidates_every_revision(
    tmp_path, packages, monkeypatch
):
    packages["mwb", "20261100"] = _package(WEEK + REFERENCES, **{"cover.jpg": b"cover"})
    packages["book", "0"] = _package(BOOK, **{"picture.jpg": b"image"})
    result = _fetch(tmp_path)
    assert result.status == "ready" and result.complete and result.cover == b"cover"
    refs = [n["media_ref"] for n in iter_nodes(result.nodes) if n["type"] == "media"]
    assert sum(ref["is_song"] for ref in refs) == 1
    pictures = [ref for ref in refs if ref["mime_type"] == "image/jpeg"]
    assert len(pictures) == 2 and pictures[0]["file_path"] == pictures[1]["file_path"]
    path = Path(pictures[0]["file_path"])
    assert path.parent == tmp_path / "managed" / "media_assets" and path.read_bytes() == b"image"
    assert pictures[0]["publication_source"] == dict(result.dependencies[1], member="picture.jpg")
    assert not list((tmp_path / "managed").rglob("*.jwpub"))
    assert len(list((tmp_path / "scratch").rglob("*.jwpub"))) == 2
    with monkeypatch.context() as patch:
        patch.setattr(publication, "open_archive", lambda *a: pytest.fail("Materialized unchanged edition"))
        unchanged = _fetch(tmp_path, dependencies=result.dependencies)
        assert unchanged.status == "unchanged" and not unchanged.nodes
    path.unlink()
    with monkeypatch.context() as patch:
        patch.setattr(archive, "open_resource", lambda *a: pytest.fail("Redownloaded cached archive"))
        _fetch(tmp_path)
        assert path.read_bytes() == b"image"
    packages["book", "0"] = _package(BOOK, **{"picture.jpg": b"revised"})
    updated = _fetch(tmp_path, dependencies=result.dependencies)
    assert updated.status == "ready" and updated.dependencies != result.dependencies
    assert path.read_bytes() == b"image"
    del packages["book", "0"]
    assert not _fetch(tmp_path, dependencies=updated.dependencies).complete
    assert _fetch(tmp_path).complete


@pytest.mark.parametrize(("kind", "pub", "issue"), [("mwb", "mwb", "20261100"), ("wt", "w", "20261000")])
def test_cover_belongs_to_the_week_document_not_the_issue_or_another_week(
    tmp_path, packages, kind, pub, issue
):
    sql = (
        WEEK
        + """
        INSERT INTO Document VALUES (0,39,100,'Issue'),(2,40,124,'Next');
        INSERT INTO DatedText VALUES(20261221,2);
        UPDATE DocumentMultimedia SET DocumentId=0 WHERE MultimediaId=1;
        INSERT INTO Multimedia VALUES
        (4,'first.jpg','image/jpeg',9,'','','',0,0,0),
        (5,'next.jpg','image/jpeg',9,'','','',0,0,0);
        INSERT INTO DocumentMultimedia VALUES (1,4,NULL),(2,5,NULL);
    """
    )
    if kind == "wt":
        sql += "UPDATE DatedText SET DocumentId=0;"
    files = {"cover.jpg": b"issue", "first.jpg": b"first", "next.jpg": b"next"}
    packages[pub, issue] = _package(sql, **files)
    assert _fetch(tmp_path, kind).cover == b"first"
    assert _fetch(tmp_path, kind, date(2026, 12, 21)).cover == b"next"
    del files["first.jpg"]
    packages[pub, issue] = _package(sql, **files)
    assert _fetch(tmp_path, kind).cover is None


def test_saved_issue_cover_is_repaired_offline_without_republishing_the_tree(tmp_path, packages, monkeypatch):
    packages["mwb", "20261100"] = _package(WEEK, **{"cover.jpg": b"weekly"})
    result = _fetch(tmp_path)
    previous = dict(result.dependencies[0])
    previous.pop("cover_member")
    key = MeetingKey("mwb", MONDAY, "E", False)
    edition = Edition(result.title, result.issue, "file:///issue.img", result.nodes, [previous], True)
    with closing(ProfileRepository(tmp_path / "managed" / "profiles.db")) as db:
        profile = db.create("Local")
        (saved,) = db.meeting(MeetingCommand("publish", profile, "t", key, edition)).snapshots
        assert not saved.cover
        with monkeypatch.context() as offline:
            offline.setattr(publication, "archive_link", lambda *a, **kw: pytest.fail("Unexpected lookup"))
            offline.setattr(archive, "open_resource", lambda *a: pytest.fail("Unexpected download"))
            repair = preparation.prepare(
                key,
                saved,
                tmp_path / "managed" / "profiles.db",
                tmp_path / "scratch",
                Event(),
                lambda _: None,
            )
        assert repair.cover and repair.cover.member == "cover.jpg"
        command = MeetingCommand("cover", profile, "t", key, cover=repair.cover)
        (updated,) = db.meeting(command).snapshots
        assert updated.revision == saved.revision and updated.sources == saved.sources
        assert Path.from_uri(updated.cover).read_bytes() == b"weekly"
        assert updated.dependencies == tuple(result.dependencies)
        assert (
            preparation.prepare(
                key,
                updated,
                tmp_path / "managed" / "profiles.db",
                tmp_path / "scratch",
                Event(),
                lambda _: None,
            ).status
            == "unchanged"
        )
        stale = replace(repair.cover, checksum="0" * 32, uri="file:///obsolete.img")
        assert db.meeting(replace(command, cover=stale)).snapshots == (updated,)


def test_watchtower_search_matches_study_by_week_position(tmp_path, packages):
    packages["w", "20261100"] = _package(WEEK.replace("20261214", "20261207"))
    packages["w", "20261000"] = _package(
        WEEK + "INSERT INTO DatedText VALUES(20261207,77); INSERT INTO Document VALUES(0,40,1,'Previous');"
    )
    result = _fetch(tmp_path, "wt")
    assert result.status == "ready" and result.issue == "20261000" and result.title == "Study"
    assert len(result.dependencies) == 1


def test_memorial_calendar_availability_and_content(tmp_path, packages, monkeypatch):
    class Clock(date):
        now = date(2026, 3, 25)

        @classmethod
        def today(cls):
            return cls.now

    monkeypatch.setattr(publication, "date", Clock)
    day = date(2026, 3, 30)
    assert memorial_date_for_year(2026) == date(2026, 4, 2)
    assert memorial_date_for_year(2027) == date(2027, 3, 22)
    assert _fetch(tmp_path, "memorial", date(2026, 3, 23)).status == "empty"
    assert _fetch(tmp_path, "memorial", day).status == "not_yet"
    Clock.now = date(2026, 3, 26)
    assert _fetch(tmp_path, "memorial", day).status == "not_found"
    Clock.now = date(2026, 4, 4)
    assert _fetch(tmp_path, "memorial", day).status == "deleted"
    packages["mi26", "0"] = _package(
        """
        INSERT INTO Multimedia VALUES(1,'a.jpg','image/jpeg',26,'','','',0,0,0),
        (2,'','video/mp4',-1,'','','mi26',1,0,0),(3,'','video/mp4',-1,'','','mi26',2,0,0);
        INSERT INTO DocumentMultimedia VALUES(1,1,1),(1,2,NULL),(1,3,2);
    """,
        **{"a.jpg": b"cover", "a_univ_sqr.jpg": b"square"},
    )
    result = _fetch(tmp_path, "memorial", day)
    assert result.status == "ready" and result.cover == b"square"
    assert [n["media_type"] for n in iter_nodes(result.nodes) if n["type"] == "media"] == ["image", "video"]


@pytest.mark.parametrize("member", ["../escape.jpg", "C:/absolute.jpg", "//server/share.jpg"])
def test_unsafe_archive_never_replaces_valid_cache(tmp_path, packages, member):
    key = ("mwb", "20261100")
    valid = packages[key] = _package(WEEK)
    _fetch(tmp_path)
    packages[key] = _package(WEEK, **{member: b"unsafe"})
    with pytest.raises(ValueError):
        _fetch(tmp_path)
    assert [p.read_bytes() for p in (tmp_path / "scratch" / "archives").iterdir()] == [valid]


def test_cancel_during_transfer_and_checksum_mismatch_leave_no_files(tmp_path, packages, monkeypatch):
    packages["mwb", "20261100"] = _package(WEEK)
    progress = []
    with pytest.raises(CancelledError):
        publication.fetch(
            MONDAY,
            "mwb",
            "E",
            False,
            PublicationAssetStore(create_database(tmp_path / "managed")),
            lambda: bool(progress and progress[-1] > 1),
            progress.append,
            cache=tmp_path / "scratch",
        )
    monkeypatch.setattr(archive, "open_resource", lambda url: _Response(b"bad"))
    with pytest.raises(ValueError, match="checksum"):
        _fetch(tmp_path)
    assert {path for path in tmp_path.rglob("*") if path.is_file()} == {tmp_path / "managed" / "profiles.db"}


def test_resolution_uses_sign_songbook_quality_and_duration(monkeypatch):
    def response(url):
        params = parse_qs(urlsplit(url).query)
        assert params["pub"] == ["sjj"] and params["track"] == ["3"]
        return {
            "files": {
                "ASL": {
                    "MP4": [
                        {
                            "label": label,
                            "title": "Song",
                            "duration": 3.25,
                            "file": {"url": BASE + label, "checksum": "song-" + label},
                            "trackImage": {"url": BASE + "image.jpg"},
                        }
                        for label in ("720p", "1080p")
                    ]
                }
            }
        }

    monkeypatch.setattr(publication_links, "read_json", response)
    result = publication.resolve({"key_symbol": "sjjm", "track": 3}, "ASL", True, "video")
    assert result == {
        "url": BASE + "720p",
        "checksum": "song-720p",
        "title": "Song",
        "duration_ticks": 32500000,
        "thumbnail": BASE + "image.jpg",
    }


def test_video_quality_is_selected_within_the_requested_track(monkeypatch):
    def variant(track, height):
        name = f"{track}-{height}.mp4"
        return {"track": track, "label": f"{height}p", "file": {"url": BASE + name, "checksum": name}}

    files = {
        "MP4": [variant(1, 720), variant(2, 1080), variant(2, 360), variant(3, 1080)],
        "M4V": [variant("2", 480), variant(3, 720)],
    }
    monkeypatch.setattr(publication_links, "read_json", lambda url: {"files": {"E": files}})
    for track, preferred, height in [(1, 720, 720), (2, 720, 480), (3, 360, 720)]:
        link = publication_links.resolve_publication_media_link("x", track, 0, 0, "E", preferred=preferred)
        assert link and link.url == BASE + f"{track}-{height}.mp4"
        assert link.checksum == f"{track}-{height}.mp4"
    assert publication_links.resolve_publication_media_link("x", 4, 0, 0, "E") is None


def test_transport_failure_is_not_a_missing_publication(monkeypatch, tmp_path):
    def offline(*args):
        raise OSError("offline")

    monkeypatch.setattr(publication_links, "read_json", offline)
    with pytest.raises(OSError):
        _fetch(tmp_path)


def test_missing_remote_checksum_never_confirms_unchanged(tmp_path, packages, monkeypatch):
    packages["mwb", "20261100"] = _package(WEEK)
    result = _fetch(tmp_path)
    monkeypatch.setattr(
        publication, "archive_link", lambda *args, **kwargs: PubMediaFile(BASE + "mwb/20261100")
    )
    refreshed = _fetch(tmp_path, dependencies=result.dependencies)
    assert refreshed.status == "ready" and refreshed.nodes


def test_docid_audio_enrichment(monkeypatch):
    def response(url):
        if "GETPUBMEDIALINKS" in url:
            params = parse_qs(urlsplit(url).query)
            assert params["docid"] == ["100"] and "pub" not in params
            return {"files": {"E": {"MP3": [{"file": {"url": BASE + "song.mp3"}}]}}}
        assert "docid-100" in url and "AUDIO" in url
        return {"media": [{"title": "Song", "duration": 2, "images": {"sqr": {"sm": BASE + "small.jpg"}}}]}

    monkeypatch.setattr(publication_links, "read_json", response)
    result = publication.resolve({"meps_doc_id": 100}, "E", False, "audio")
    assert result == {
        "url": BASE + "song.mp3",
        "checksum": "",
        "title": "Song",
        "duration_ticks": 20000000,
        "thumbnail": BASE + "small.jpg",
    }


def test_unsafe_database_path_is_never_read_from_disk(tmp_path, packages):
    packages["mwb", "20261100"] = _package(WEEK.replace("cover.jpg", "../private.jpg"))
    with pytest.raises(ValueError):
        _fetch(tmp_path)


def _illustrated_edition(tmp_path, packages):
    packages["mwb", "20261100"] = _package(WEEK + REFERENCES, **{"cover.jpg": b"cover"})
    packages["book", "0"] = _package(BOOK, **{"picture.jpg": b"image"})
    key = MeetingKey("mwb", MONDAY, "E", False)
    result = _fetch(tmp_path)
    return key, Edition("", result.issue, "", result.nodes, result.dependencies, result.complete)


def test_shared_illustration_survives_hidden_occurrences_until_last_owner_expires(tmp_path, packages):
    key, edition = _illustrated_edition(tmp_path, packages)
    root = tmp_path / "managed"
    database = root / "profiles.db"
    with closing(ProfileRepository(database)) as store:
        first, second = store.create("First"), store.create("Second")
        for owner in (first, second):
            (snapshot,) = store.meeting(MeetingCommand("publish", owner, "t", key, edition)).snapshots
            picture = next(Path(s.url) for s in snapshot.sources if s.media_type == "image")
            tree = store.tree(TreeCommand(owner, key.context))
            store.tree(TreeCommand(owner, key.context, tree.revision, ()))
        store.remove(first)
        collect(database, Event())
        assert picture.read_bytes() == b"image"
        # Expiry applies even to an inactive profile.
        store.meeting(MeetingCommand("catalog", store.create("Active"), "t", oldest=date(2026, 12, 21)))
        collect(database, Event())
        assert not picture.exists()
        assert not store.meeting(MeetingCommand("catalog", second, "t")).snapshots


def test_exact_repair_works_offline_and_check_never_applies_a_changed_edition(
    tmp_path, packages, monkeypatch
):
    key, edition = _illustrated_edition(tmp_path, packages)
    root = tmp_path / "managed"
    cache = tmp_path / "scratch"
    with closing(ProfileRepository(root / "profiles.db")) as store:
        (saved,) = store.meeting(MeetingCommand("publish", store.create("Test"), "t", key, edition)).snapshots
    image = next(Path(s.url) for s in saved.sources if s.media_type == "image")
    policy = MeetingContentPolicy(auto_recover_images=False, auto_update=False)

    def run(operation=Operation.MAINTAIN, settings=policy):
        return preparation.prepare(
            key,
            saved,
            root / "profiles.db",
            cache,
            Event(),
            lambda _: None,
            policy=settings,
            operation=operation,
        )

    image.unlink()
    assert run().missing and not image.exists()
    with monkeypatch.context() as offline:
        offline.setattr(publication, "archive_link", lambda *a, **kw: pytest.fail("Remote lookup"))
        offline.setattr(archive, "open_resource", lambda *a: pytest.fail("Unexpected download"))
        repair = run(Operation.REPAIR)
    assert repair.restored and not repair.edition and image.read_bytes() == b"image"
    packages["book", "0"] = _package(BOOK, **{"picture.jpg": b"revision"})
    with monkeypatch.context() as check:
        check.setattr(archive, "open_resource", lambda *a: pytest.fail("Downloaded during revision check"))
        assert run().status == "update_available"
    image.unlink()
    archive.prune_archives(cache / "archives", set(), lambda: False, max_bytes=0)
    assert run(Operation.REPAIR).status == "update_available"
    assert not image.exists()
    result = run(Operation.UPDATE)
    assert result.edition and result.edition.dependencies != edition.dependencies
    assert not image.exists()
    fresh = next(
        n["media_ref"]["file_path"]
        for n in iter_nodes(result.edition.nodes)
        if n.get("media_type") == "image"
    )
    assert Path(fresh).read_bytes() == b"revision"


def test_upgrade_rebinds_preview_illustrations_offline_without_replacing_operator_edits(
    tmp_path, packages, monkeypatch
):
    key, edition = _illustrated_edition(tmp_path, packages)
    root = tmp_path / "managed"
    database = root / "profiles.db"
    with closing(ProfileRepository(database)) as store:
        profile = store.create("Test")
        for item in iter_nodes(edition.nodes):
            if item.get("media_type") == "image":
                ref = item["media_ref"]
                shared = Path(ref["file_path"])
                legacy = root / "profiles" / profile / "images" / shared.name
                legacy.parent.mkdir(parents=True, exist_ok=True)
                if shared.exists():
                    shared.replace(legacy)
                    PublicationAssetStore(database).catalog.forget("image", [shared.stem])
                ref["file_path"] = str(legacy)
        store.meeting(MeetingCommand("publish", profile, "t", key, edition))
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("DROP TABLE meeting_images")
        db.execute("PRAGMA user_version=4")
    with closing(ProfileRepository(database)) as store:
        (saved,) = store.meeting(MeetingCommand("catalog", profile, "t")).snapshots
        monkeypatch.setattr(publication, "archive_link", lambda *a, **kw: pytest.fail("Unexpected lookup"))
        result = preparation.prepare(
            key, saved, root / "profiles.db", tmp_path / "scratch", Event(), lambda _: None
        )
        assert result.bindings and not result.edition
        tree = store.tree(TreeCommand(profile, key.context))
        first = result.bindings[0].source.key
        renamed = tuple(replace(node, title="Personal") if node.id == first else node for node in tree.nodes)
        store.tree(TreeCommand(profile, key.context, tree.revision, renamed))
        (bound,) = store.meeting(MeetingCommand("bind", profile, "t", key, patches=result.bindings)).snapshots
        images = [s for s in bound.sources if s.media_type == "image"]
        assert {s.url for s in images} == {p.url for p in result.bindings}
        assert all(s.url == s.ref["file_path"] and Path(s.url).read_bytes() == b"image" for s in images)
        updated = store.tree(TreeCommand(profile, key.context))
        assert any(n.id == first and n.title == "Personal" for n in updated.nodes)
        store.tree(TreeCommand(profile, key.context, updated.revision, ()))
        collect(database, Event())
        assert Path(images[0].url).exists()


def test_automatic_repair_publishes_availability_even_if_remote_check_fails(tmp_path, packages, monkeypatch):
    key, edition = _illustrated_edition(tmp_path, packages)
    root = tmp_path / "managed"
    with closing(ProfileRepository(root / "profiles.db")) as store:
        (saved,) = store.meeting(MeetingCommand("publish", store.create("Test"), "t", key, edition)).snapshots
    image = next(Path(s.url) for s in saved.sources if s.media_type == "image")
    image.unlink()

    def offline(*args, **kwargs):
        raise OSError("offline")

    monkeypatch.setattr(publication, "archive_link", offline)
    result = preparation.prepare(
        key, saved, root / "profiles.db", tmp_path / "scratch", Event(), lambda _: None
    )
    assert result.restored and not result.missing
    assert image.read_bytes() == b"image"


def test_upgrade_rebuilds_the_official_layout_from_matching_archives_offline(tmp_path, packages, monkeypatch):
    key, edition = _illustrated_edition(tmp_path, packages)
    db_path = tmp_path / "managed" / "profiles.db"
    with closing(ProfileRepository(db_path)) as store:
        profile = store.create("Local")
        store.meeting(MeetingCommand("publish", profile, "t", key, edition))
        tree = store.tree(TreeCommand(profile, key.context))
        store.tree(TreeCommand(profile, key.context, tree.revision, ()))
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("ALTER TABLE meetings DROP COLUMN canonical")
        db.execute("PRAGMA user_version=6")
    with closing(ProfileRepository(db_path)) as store:
        (saved,) = store.meeting(MeetingCommand("catalog", profile, "t")).snapshots
        assert not saved.has_baseline and not saved.can_restore
        monkeypatch.setattr(publication, "archive_link", lambda *a, **kw: pytest.fail("Unexpected lookup"))
        result = preparation.prepare(key, saved, db_path, tmp_path / "scratch", Event(), lambda _: None)
        assert result.status == "baseline" and result.edition
        (snapshot,) = store.meeting(MeetingCommand("baseline", profile, "t", key, result.edition)).snapshots
        assert snapshot.can_restore and not snapshot.sources
        restored = store.tree(TreeCommand(profile, key.context, snapshot.revision, restore=True))
        assert restored.nodes == tree.nodes
