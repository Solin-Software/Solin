"""Offline catalog selection, bounded extraction and batch ownership."""

import os
from concurrent.futures import CancelledError
from pathlib import Path
from threading import Event
from zipfile import ZipFile, ZipInfo

import pytest

from solin.core.jw import archive
from solin.core.jw.jwpub_import import SourceChanged, open_publication
from tests.support.local_publication import IMAGE, PREVIEW, build_alias_jwpub, build_catalog_jwpub


@pytest.mark.parametrize(
    "direct,grouped,expected",
    [
        (False, True, [["4", "1", "6"], ["2", "7", "4", "10"], ["9"]]),
        (True, True, [["1", "4", "6"], ["2", "7", "10"], ["9"]]),
        (False, False, [["1", "2", "4", "6", "7", "9", "10"]]),
    ],
)
def test_schema_variants_exclude_decorations_and_read_previews_lazily(
    tmp_path, monkeypatch, direct, grouped, expected
):
    source = build_catalog_jwpub(tmp_path / "example.jwpub", direct=direct, grouped=grouped)
    calls = []
    original = ZipFile.open

    def track(package, name, *args, **kwargs):
        calls.append(name.filename if isinstance(name, ZipInfo) else name)
        return original(package, name, *args, **kwargs)

    monkeypatch.setattr(ZipFile, "open", track)
    with open_publication(source, "E", lambda: False) as publication:
        assert [[item.id for item in doc.media] for doc in publication.catalog.documents] == expected
        assert set(calls) == {"manifest.json", "contents", "nested/publication.db"}
        assert publication.preview("4") == PREVIEW
        assert publication.preview("6") is None
        assert calls[-1] == "preview.png"


@pytest.mark.parametrize(
    "sql,ids",
    [
        ("", ["1"]),
        ("UPDATE DocumentMultimedia SET MultimediaId = 3 - MultimediaId;", ["2"]),
        ("UPDATE Multimedia SET Width = 960 WHERE MultimediaId = 2;", ["1", "2"]),
        ("UPDATE Multimedia SET Caption = 'Other' WHERE MultimediaId = 2;", ["1", "2"]),
        ("INSERT INTO DocumentMultimedia VALUES (3, 10, 2, 12, 12);", ["1", "2"]),
        ("DROP TABLE Document;", ["1"]),
    ],
)
def test_aliases_require_same_range_and_presentation(tmp_path, sql, ids):
    source = build_alias_jwpub(tmp_path / "aliases.jwpub", schema_sql=sql)
    with open_publication(source, "E", lambda: False) as publication:
        assert [item.id for item in publication.catalog.documents[0].media] == ids


def test_song_titles_follow_the_matching_document_reference_offline(tmp_path):
    source = build_catalog_jwpub(
        tmp_path / "workbook.jwpub",
        schema_sql="""
        UPDATE Multimedia SET Label='', KeySymbol='sjjm', Track=32 WHERE MultimediaId=4;
        CREATE TABLE RefPublication (RefPublicationId INTEGER PRIMARY KEY, UndatedSymbol TEXT);
        INSERT INTO RefPublication VALUES (1,'sjj'), (2,'other');
        CREATE TABLE Extract (ExtractId INTEGER PRIMARY KEY, RefPublicationId INTEGER, Caption TEXT);
        INSERT INTO Extract VALUES
            (1,1,'<span class="eloc">sjj song 32</span> <span class="etitle">One &amp; <b>two</b></span>'),
            (2,1,'<span class="eloc">sjj song 1</span> <span class="etitle">Wrong track</span>'),
            (3,2,'<span class="eloc">other 32</span> <span class="etitle">Wrong book</span>'),
            (4,1,'<span class="eloc">sjj song 32</span> <span class="etitle">Wrong week</span>');
        CREATE TABLE DocumentExtract (DocumentId INTEGER, BeginParagraphOrdinal INTEGER, ExtractId INTEGER);
        INSERT INTO DocumentExtract VALUES (10,1,1), (10,1,2), (10,1,3), (20,1,4);
        """,
    )
    with open_publication(source, "E", lambda: False) as book:
        songs = [m for doc in book.catalog.documents for m in doc.media if m.id == "4"]
        assert [m.title for m in songs] == ["32. One & two"] * 2
        (song,) = book.prepare(["4"], tmp_path / "stage")
        assert song["title"] == songs[0].title


def test_unlabeled_external_media_remain_provisional_without_matching_extracts(tmp_path):
    source = build_catalog_jwpub(
        tmp_path / "workbook.jwpub",
        schema_sql="UPDATE Multimedia SET Label='', KeySymbol='sjjm', Track=32 WHERE MultimediaId=4;",
    )
    with open_publication(source, "E", lambda: False) as book:
        song, labeled = book.prepare(["4", "6"], tmp_path / "stage")
        assert song["title_pending"] and str(song["track"]) in song["title"]
        assert not labeled["title_pending"]


def test_materialization_orders_unique_ids_and_retains_unresolved_jw_metadata(tmp_path):
    source = build_catalog_jwpub(tmp_path / "test.jwpub")
    stage = tmp_path / "staging"
    with open_publication(source, "S", lambda: False) as publication:
        with pytest.raises(ValueError):
            publication.prepare(["unknown"], stage)
        assert publication.prepare([], stage) == () and not stage.exists()
        batch = publication.prepare(["2", "7", "1", "6", "4", "4", "10"], stage)
        assert [item["source_item_id"] for item in batch] == ["4", "1", "6", "2", "7", "10"]
        video, first, audio, duplicate, embedded, unresolved = batch
        assert video["url"] == audio["url"] == unresolved["url"] == ""
        assert (video["key_symbol"], video["track"], video["issue_tag"], video["doc_id"]) == (
            "remote",
            4,
            20270300,
            104,
        )
        assert (video["language"], audio["language"], unresolved["doc_id"]) == ("T", "E", 990)
        assert first["url"] == duplicate["url"]
        publication.release()
    assert Path(first["url"]).read_bytes() == IMAGE
    assert Path(embedded["url"]).read_bytes() == b"embedded video bytes"
    assert len([p for p in stage.rglob("*") if p.is_file()]) == 2


def test_private_batches_cannot_adopt_uncommitted_files(tmp_path):
    source = build_catalog_jwpub(tmp_path / "test.jwpub")
    with open_publication(source, "E", lambda: False) as outer:
        pending = outer.prepare(["1"], tmp_path)
        with open_publication(source, "E", lambda: False) as inner:
            saved = inner.prepare(["1"], tmp_path)
            inner.release()
    assert not Path(pending[0]["url"]).exists()
    assert Path(saved[0]["url"]).read_bytes() == IMAGE


def test_changed_source_preserving_time_and_size_is_rejected(tmp_path):
    source = build_catalog_jwpub(tmp_path / "test.jwpub")
    with open_publication(source, "E", lambda: False) as publication:
        previous = source.stat()
        source.write_bytes(b"X" + source.read_bytes()[1:])
        os.utime(source, ns=(previous.st_atime_ns, previous.st_mtime_ns))
        with pytest.raises(SourceChanged):
            publication.prepare(["1"], tmp_path)
    assert list(tmp_path.iterdir()) == [source]


@pytest.mark.parametrize("cancel", [True, False])
def test_partial_output_rollback_allows_retry(tmp_path, monkeypatch, cancel):
    source = build_catalog_jwpub(tmp_path / "test.jwpub")
    stage = tmp_path / "staging"
    stage.mkdir()
    unrelated = stage / "unrelated"
    unrelated.touch()
    stop = Event()
    extract = archive.Archive.extract

    def interrupted(package, member, target):
        if member == "embedded.mp4":
            if cancel:
                stop.set()
            else:
                target.write_bytes(b"partial")
                raise OSError("full")
        return extract(package, member, target)

    with open_publication(source, "E", stop.is_set) as publication:
        with monkeypatch.context() as mp:
            mp.setattr(archive.Archive, "extract", interrupted)
            with pytest.raises(CancelledError if cancel else OSError):
                publication.prepare(["1", "7"], stage)
        assert list(stage.iterdir()) == [unrelated]
        stop.clear()
        assert len(publication.prepare(["1", "7"], stage)) == 2
    assert list(stage.iterdir()) == [unrelated]


@pytest.mark.parametrize("layer", ["extra_inner", "extra_outer"])
@pytest.mark.parametrize("name", ["../escape", "C:/escape", "bad\\path", "nul.jpg", "x:ads", "a/./b", "a./b"])
def test_unsafe_members_are_rejected_even_if_unused(tmp_path, layer, name):
    source = build_catalog_jwpub(
        tmp_path / "test.jwpub",
        extra_inner={name: b""} if layer == "extra_inner" else None,
        extra_outer={name: b""} if layer == "extra_outer" else None,
    )
    with pytest.raises(ValueError), open_publication(source, "E", lambda: False):
        pytest.fail("Unsafe member")


def test_conflicts_and_shared_expansion_budget(tmp_path, monkeypatch):
    for name in ("IMAGES/first.png", "images"):
        source = build_catalog_jwpub(tmp_path / "test.jwpub", extra_inner={name: b""})
        with pytest.raises(ValueError), open_publication(source, "E", lambda: False):
            pytest.fail("Conflicting member")
    source = build_catalog_jwpub(tmp_path / "valid.jwpub", extra_inner={"another.db": b"ignored"})
    with open_publication(source, "E", lambda: False) as publication:
        assert publication.catalog.documents
    monkeypatch.setattr(archive, "_MAX_MEMBERS", 9)
    with pytest.raises(ValueError), open_publication(source, "E", lambda: False):
        pytest.fail("Too many members across both layers")
