"""Interchange contracts independent of the tree, catalog and network."""

import hashlib
import json
import sqlite3
import stat
from contextlib import closing
from pathlib import Path
from threading import Event
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

import pytest

from solin.features.playlists.transfer import (
    TransferCancelled,
    export_native_playlist,
    import_native_playlist,
    read_jwlplaylist,
    write_jwlplaylist,
)

_CODECS = [(export_native_playlist, import_native_playlist), (write_jwlplaylist, read_jwlplaylist)]


def _playlist(*items: dict) -> dict:
    return dict(
        id="old",
        name="Collection",
        items=list(items),
        sections=[
            dict(id="s", name="One", color_hue=120, collapsed=True),
            dict(id="sub", name="Two", parent_id="s"),
        ],
        markers=[dict(id="m", text="Start", position=0, subsection_id="sub")],
    )


def _clip(path: Path, identifier: str = "a", **fields) -> dict:
    return dict(
        id=identifier,
        title="Clip",
        type="video",
        url=str(path),
        section_id="sub",
        accuracy=2,
        end_action=3,
        base_duration_ticks=90_000_999,
        **fields,
    )


@pytest.mark.parametrize(("write", "read"), _CODECS)
def test_repeated_media_preserves_occurrences_edits_and_staging(tmp_path, write, read):
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"source")
    thumbnail = tmp_path / "preview.jpg"
    thumbnail.write_bytes(b"jpeg")
    playlist = _playlist(
        _clip(clip, start_trim_ticks=1_234_567, _thumbnail_path=str(thumbnail)),
        _clip(clip, "b", end_trim_ticks=2_345_678),
    )
    path = tmp_path / "archive"
    write(playlist, path)
    staging = tmp_path / "staging"
    first = read(path, staging)
    a, b = first["items"]
    assert a["url"] == b["url"] and Path(a["url"]).read_bytes() == b"source"
    assert a["start_trim_ticks"] == 1_234_567 and b["end_trim_ticks"] == 2_345_678
    assert a["base_duration_ticks"] == b["base_duration_ticks"] == 90_000_999
    assert a["accuracy"] == 2 and b["end_action"] == 3
    assert Path(a["_thumbnail_path"]).read_bytes() == b"jpeg" and "_thumbnail_path" not in b
    assert set(staging.iterdir()) == {Path(a["url"]), Path(a["_thumbnail_path"])}
    second = read(path, staging)
    assert len({a["id"], b["id"], "a", "b", *(item["id"] for item in second["items"])}) == 6
    assert second["items"][0]["url"] != a["url"] and len(list(staging.iterdir())) == 4
    assert len({first["id"], second["id"], "old"}) == 3
    assert playlist["items"][0]["url"] == str(clip)


def test_native_manifest_and_structural_remapping(tmp_path):
    clip = tmp_path / "source.mp4"
    clip.write_bytes(b"video")
    playlist = _playlist(
        _clip(clip, source_url="https://example.test/original", _tmp=True),
        dict(
            id="link",
            url="https://example.test/image.jpg",
            type="image",
            image_framing={"version": 1, "zoom": 1.25, "norm_x": 0.1, "norm_y": 0.2},
        ),
        dict(id="song", url="https://download.jw.org/pub-sjjm_T_1_r720P.mp4", type="video"),
    )
    path = tmp_path / "export.solinplaylist"
    export_native_playlist(playlist, path)
    with ZipFile(path) as archive:
        assert archive.namelist()[0] == "mimetype"
        assert archive.read("mimetype") == b"application/vnd.solin.playlist+zip"
        assert all(info.compress_type == ZIP_STORED for info in archive.infolist())
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["format"] == "com.solin.playlist" and manifest["schema_version"] == 1
        assert [s["kind"] for s in manifest["sources"]] == ["embedded", "direct", "jw"]
        assert "_tmp" not in manifest["playlist"]["items"][0]
        assert all(item["url"] == "" for item in manifest["playlist"]["items"])
        assert "source_url" not in manifest["playlist"]["items"][0]
        [asset] = manifest["assets"]
        assert asset["sha256"] == hashlib.sha256(archive.read(asset["path"])).hexdigest()
    imported = import_native_playlist(path, tmp_path / "stage")
    top, sub = imported["sections"]
    [marker] = imported["markers"]
    local, direct, jw = imported["items"]
    assert {top["id"], sub["id"], marker["id"]}.isdisjoint({"s", "sub", "m"})
    assert top["collapsed"] and top["color_hue"] == 120
    assert sub["parent_id"] == top["id"]
    assert marker["subsection_id"] == local["section_id"] == sub["id"]
    assert local["source_url"] == playlist["items"][0]["source_url"]
    assert direct["url"] == playlist["items"][1]["url"]
    assert direct["image_framing"] == playlist["items"][1]["image_framing"]
    assert jw["key_symbol"] == "sjjm" and jw["meps_language"] == 5 and jw["track"] == 1
    assert jw["url"] == playlist["items"][2]["url"]


def test_native_playable_chapter_keeps_a_direct_source_and_ordinary_trims(tmp_path):
    path = tmp_path / "study.solinplaylist"
    chapter = dict(
        id="chapter",
        type="audio",
        key_symbol="nwt",
        book_number=43,
        track=3,
        url="https://example.test/chapter.mp3",
        checksum="a" * 32,
        requested_verses=[[16, 18]],
        base_duration_ticks=600_000_000,
        start_trim_ticks=50_000_000,
        end_trim_ticks=100_000_000,
    )
    export_native_playlist(_playlist(chapter, dict(id="song", url="https://example.test/song.mp3")), path)
    with ZipFile(path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
    assert manifest["schema_version"] == 1
    source = manifest["sources"][0]
    assert source["kind"] == "direct" and source["url"] == chapter["url"]
    imported, song = import_native_playlist(path, tmp_path / "stage")["items"]
    assert song["url"] == "https://example.test/song.mp3"
    assert all(imported[key] == value for key, value in chapter.items() if key != "id")


def test_native_pending_chapter_reference_requires_schema_two(tmp_path):
    path = tmp_path / "study.solinplaylist"
    playlist = _playlist(
        dict(id="chapter", type="audio", key_symbol="nwt", book_number=43, track=3, url=""),
        dict(id="song", type="audio", key_symbol="sjj", track=1, url="https://example.test/song.mp3"),
    )
    export_native_playlist(playlist, path)
    with ZipFile(path) as archive:
        header = archive.read("mimetype")
        manifest = json.loads(archive.read("manifest.json"))
    assert manifest["schema_version"] == 2
    chapter, song = import_native_playlist(path, tmp_path / "stage")["items"]
    assert chapter["book_number"] == 43 and not chapter["url"]
    assert song["key_symbol"] == "sjj"

    manifest["schema_version"] = 1
    with ZipFile(path, "w") as archive:
        archive.writestr("mimetype", header)
        archive.writestr("manifest.json", json.dumps(manifest))
    with pytest.raises(ValueError):
        import_native_playlist(path, tmp_path / "downgraded")


def test_jwl_database_and_offline_references_survive_both_formats(tmp_path):
    ref = dict(
        title="Song",
        key_symbol="rr",
        track=43,
        issue_tag=20260500,
        meps_language=5,
        url="",
        type="audio",
        major_multimedia_type=0,
        base_duration_ticks=120_000_000,
    )
    playlist = _playlist(
        dict(ref, id="a", start_trim_ticks=10_000_001),
        dict(ref, id="b", end_trim_ticks=20_000_002),
        dict(title="Film", url="", id="doc", doc_id=123456789, track=4, meps_language=8, type="video"),
    )
    path = tmp_path / "offline.jwlplaylist"
    write_jwlplaylist(playlist, path)
    with ZipFile(path) as archive:
        db = archive.read("userData.db")
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["userDataBackup"]["hash"] == hashlib.sha256(db).hexdigest()
        assert manifest["userDataBackup"]["schemaVersion"] == 14
        assert "default_thumbnail.png" in archive.namelist()
        database = tmp_path / "inspect.db"
        database.write_bytes(db)
    with closing(sqlite3.connect(database)) as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("SELECT COUNT(*) FROM Location").fetchone() == (2,)
        assert conn.execute("SELECT COUNT(*) FROM IndependentMedia").fetchone() == (0,)
        assert conn.execute("SELECT Position FROM TagMap ORDER BY TagMapId").fetchall() == [(0,), (1,), (2,)]
    offline = read_jwlplaylist(path, tmp_path / "stage")
    assert offline["name"] == playlist["name"]
    assert offline["sections"] == offline["markers"] == []
    native = tmp_path / "offline.solinplaylist"
    export_native_playlist(offline, native)
    a, b, doc = import_native_playlist(native, tmp_path / "stage")["items"]
    assert all(a[key] == b[key] == value for key, value in ref.items())
    assert a["start_trim_ticks"] == 10_000_001 and b["end_trim_ticks"] == 20_000_002
    assert doc["url"] == "" and doc["doc_id"] == 123456789 and doc["meps_language"] == 8
    assert not list((tmp_path / "stage").iterdir())


def _external_jwl(tmp_path: Path, sql: str) -> Path:
    database = tmp_path / "fixture.db"
    with closing(sqlite3.connect(database)) as conn:
        conn.executescript(sql)
    path = tmp_path / "example.jwlplaylist"
    with ZipFile(path, "w", ZIP_DEFLATED) as archive:
        archive.write(database, "userData.db")
        archive.writestr("media/image.png", b"image")
    return path


def test_older_jwl_order_and_shared_asset_without_manifest(tmp_path):
    path = _external_jwl(
        tmp_path,
        """
        CREATE TABLE PlaylistItem(Id INTEGER, Title TEXT, "Order" INTEGER);
        INSERT INTO PlaylistItem VALUES (91,'Second',1),(72,'First',0);
        CREATE TABLE IndependentMedia(IndependentMediaId INTEGER, FilePath TEXT, MimeType TEXT);
        INSERT INTO IndependentMedia VALUES(7,'image.png','image/png');
        CREATE TABLE PlaylistItemIndependentMediaMap(PlaylistItemId INTEGER,IndependentMediaId INTEGER);
        INSERT INTO PlaylistItemIndependentMediaMap VALUES(91,7),(72,7);
    """,
    )
    result = read_jwlplaylist(path, tmp_path / "stage")
    assert result["name"] == "example"
    a, b = result["items"]
    assert [a["source_item_id"], b["source_item_id"]] == ["72", "91"]
    assert a["url"] == b["url"] and a["type"] == "image"


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE VIEW PlaylistItem AS SELECT 1 AS PlaylistItemId;",
        "CREATE TABLE PlaylistItem(PlaylistItemId INTEGER, Label); INSERT INTO PlaylistItem VALUES(1,42);",
        """CREATE TABLE PlaylistItem(PlaylistItemId INTEGER); INSERT INTO PlaylistItem VALUES(1);
       CREATE TABLE PlaylistItemLocationMap(PlaylistItemId INTEGER, LocationId INTEGER);
       INSERT INTO PlaylistItemLocationMap VALUES(1,99);""",
    ],
)
def test_malformed_jwl_database_is_discarded(tmp_path, sql):
    stage = tmp_path / "stage"
    with pytest.raises(ValueError):
        read_jwlplaylist(_external_jwl(tmp_path, sql), stage)
    assert not list(stage.iterdir())


@pytest.mark.parametrize(
    "defect",
    [
        "version",
        "hash",
        "missing",
        "compressed",
        "unexpected",
        "parent",
        "marker",
        "source",
        "owner",
        "invalid_url",
        "absent_parent",
        "thumbnail_path",
        "slot_type",
        "trim",
        "duplicate",
    ],
)
def test_native_rejects_corrupt_manifest_or_payload(tmp_path, defect):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"source")
    path = tmp_path / "native"
    export_native_playlist(_playlist(_clip(source), dict(id="b", url="https://example.test/video")), path)
    with ZipFile(path) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    manifest = json.loads(entries.pop("manifest.json"))
    [asset] = manifest["assets"]
    playlist = manifest["playlist"]
    match defect:
        case "version":
            manifest["schema_version"] = 3
        case "hash":
            asset["sha256"] = "0" * 64
        case "missing":
            entries.pop(asset["path"])
        case "unexpected":
            entries["extra"] = b""
        case "parent":
            playlist["sections"][0]["parent_id"] = "sub"
        case "marker":
            playlist["markers"][0]["subsection_id"] = "s"
        case "source":
            manifest["sources"][0]["asset_id"] = "missing"
        case "owner":
            asset["item_ids"].append("b")
        case "invalid_url":
            manifest["sources"][1]["url"] = "file:///secret"
        case "absent_parent":
            del playlist["markers"][0]["subsection_id"]
        case "thumbnail_path":
            playlist["items"][0]["thumbnail_url"] = "file:///secret"
        case "slot_type":
            playlist["sections"][0]["slot_order"] = []
        case "trim":
            playlist["items"][0]["start_trim_ticks"] = True
        case "duplicate":
            playlist["items"][1]["id"] = "a"
    with ZipFile(path, "w") as archive:
        for name, data in entries.items():
            archive.writestr(
                name,
                data,
                compress_type=ZIP_DEFLATED
                if defect == "compressed" and name == asset["path"]
                else ZIP_STORED,
            )
        archive.writestr("manifest.json", json.dumps(manifest))
    stage = tmp_path / "stage"
    with pytest.raises(ValueError):
        import_native_playlist(path, stage)
    assert not list(stage.glob("*"))


@pytest.mark.parametrize(("write", "read"), _CODECS)
@pytest.mark.parametrize("unsafe", ["../escape", "MANIFEST.JSON", "link"])
def test_unsafe_zip_entries_rejected_before_extraction(tmp_path, write, read, unsafe):
    path = tmp_path / "archive"
    write(_playlist(), path)
    with ZipFile(path, "a") as archive:
        entry = ZipInfo(unsafe)
        if unsafe == "link":
            entry.external_attr = stat.S_IFLNK << 16
        archive.writestr(entry, b"payload")
    with pytest.raises(ValueError):
        read(path, tmp_path / "stage")
    assert not (tmp_path / "escape").exists()


@pytest.mark.parametrize(("write", "read"), _CODECS)
def test_cancel_during_copy_is_reversible(tmp_path, write, read):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"x" * (2 * 1024**2))
    playlist = _playlist(_clip(source))
    path = tmp_path / "archive"
    path.write_bytes(b"previous")
    cancel = Event()

    def progress(phase, done, total):
        if phase in ("archive", "media_bytes") and 0 < done < total:
            cancel.set()

    with pytest.raises(TransferCancelled):
        write(playlist, path, should_cancel=cancel.is_set, progress_callback=progress)
    assert path.read_bytes() == b"previous" and set(tmp_path.iterdir()) == {path, source}
    write(playlist, path)
    stage = tmp_path / "stage"
    stage.mkdir()
    keep = stage / "existing"
    keep.touch()
    cancel.clear()
    with pytest.raises(TransferCancelled):
        read(path, stage, should_cancel=cancel.is_set, progress_callback=progress)
    assert list(stage.iterdir()) == [keep]


@pytest.mark.parametrize(("write", "read"), _CODECS)
def test_export_never_replaces_source_or_publishes_partial_file(tmp_path, write, read):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"source")
    with pytest.raises(ValueError):
        write(_playlist(_clip(source)), source)
    assert source.read_bytes() == b"source"
    with pytest.raises(OSError):
        write(_playlist(_clip(source), _clip(tmp_path / "absent.mp4", "b")), tmp_path / "archive")
    assert list(tmp_path.iterdir()) == [source]
    with pytest.raises(TransferCancelled):
        read(tmp_path / "missing", tmp_path / "stage", should_cancel=lambda: True)


def test_pending_native_source_cannot_be_overridden_by_local_alias(tmp_path):
    path = tmp_path / "native"
    export_native_playlist(
        _playlist(dict(id="ref", type="video", doc_id=123456, url="", jworg_url="file:///secret")), path
    )
    [item] = import_native_playlist(path, tmp_path / "stage")["items"]
    assert item["url"] == "" and not item.get("jworg_url")


def test_jwl_does_not_overwrite_a_source_recognized_by_filename(tmp_path):
    source = tmp_path / "sjjm_T_002_r720P.mp4"
    source.write_bytes(b"video")
    with pytest.raises(ValueError):
        write_jwlplaylist(_playlist(_clip(source)), source)
    assert source.read_bytes() == b"video"


@pytest.mark.parametrize(("write", "read"), _CODECS)
def test_local_artwork_is_embedded_and_paths_remain_under_supplied_stage(tmp_path, monkeypatch, write, read):
    monkeypatch.chdir(tmp_path)
    artwork = tmp_path / "art.jpg"
    artwork.write_bytes(b"jpeg")
    path = tmp_path / "archive"
    write(_playlist(dict(id="item", url="", key_symbol="sjjm", track=1, thumbnail_url=str(artwork))), path)
    with ZipFile(path) as archive:
        assert b"thumbnail_url" not in archive.read("manifest.json")
    stage = Path("stage")
    [item] = read(path, stage)["items"]
    local = Path(item["_thumbnail_path"])
    assert local.is_relative_to(stage) and local.read_bytes() == b"jpeg"
    assert not item.get("thumbnail_url")


@pytest.mark.parametrize("defect", ["schema", "database_hash", "media_hash", "version"])
def test_jwl_integrity_failures_leave_no_database_or_media(tmp_path, defect):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"source")
    path = tmp_path / "package"
    write_jwlplaylist(_playlist(_clip(source)), path)
    with ZipFile(path) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    manifest = json.loads(entries.pop("manifest.json"))
    match defect:
        case "schema":
            manifest["userDataBackup"]["schemaVersion"] += 1
        case "database_hash":
            manifest["userDataBackup"]["hash"] = "0" * 64
        case "version":
            manifest["version"] = True
        case "media_hash":
            name = next(name for name in entries if name.endswith(".mp4"))
            entries[name] = b"changed"
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        for name, data in entries.items():
            archive.writestr(name, data)
    stage = tmp_path / "stage"
    with pytest.raises(ValueError):
        read_jwlplaylist(path, stage)
    assert not list(stage.glob("*"))


@pytest.mark.parametrize(("write", "read"), _CODECS)
def test_reject_expansion_before_staging(tmp_path, monkeypatch, write, read):
    from solin.features.playlists.transfer import archive

    path = tmp_path / "archive"
    write(_playlist(), path)
    monkeypatch.setattr(archive, "_MAX_EXPANDED", 10)
    stage = tmp_path / "stage"
    with pytest.raises(ValueError):
        read(path, stage)
    assert not stage.exists()


def test_jwl_reuses_local_probe_and_preserves_custom_label(tmp_path, monkeypatch):
    from solin.core.media.extraction.protocol import Metadata
    from solin.features.playlists.transfer import jwl_writer

    source = tmp_path / "local.mp4"
    source.write_bytes(b"source")
    calls = []

    def probe(path, **kwargs):
        calls.append(path)
        return Metadata("Metadata", 1234, True, None)

    monkeypatch.setattr(jwl_writer, "extract", probe)
    item = dict(id="local", type="video", url=str(source), title="Custom")
    path = tmp_path / "archive"
    write_jwlplaylist(_playlist(item, dict(item, id="second", auto_title=True)), path)
    first, second = read_jwlplaylist(path, tmp_path / "stage")["items"]
    assert len(calls) == 1
    assert first["title"] == "Custom" and second["title"] == "Metadata"
    assert first["base_duration_ticks"] == second["base_duration_ticks"] == 12_340_000
