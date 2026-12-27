"""Shared HTTP downloads and upgrades from the per-profile preview layout."""

import os
from contextlib import closing
from dataclasses import replace
from hashlib import md5
from pathlib import Path
from threading import Event
from uuid import uuid4

import pytest

from solin.core.media.cache import PlaybackLease, delete_cached_media, list_cached_media, migrate_media_cache
from solin.core.media.catalog import MediaCatalog, download_path
from solin.features.media_tree.domain import Node
from solin.features.media_tree.repository import TreeCommand
from solin.features.profiles.repository import ProfileRepository

VIDEO = "https://example.invalid/video.MP4?track=1"
AUDIO = "https://example.invalid/audio.m4a"


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "solin.sqlite3"
    with closing(ProfileRepository(path)) as store:
        store.create("Preview")
    return path


def legacy(database: Path, url: str, data: bytes) -> Path:
    root = database.parent / "profiles" / str(uuid4()) / "media"
    root.mkdir(parents=True)
    file = download_path(root, url)
    file.write_bytes(data)
    return file


def store_source(database, source):
    with closing(ProfileRepository(database)) as store:
        profile = store.create("Other")
        node = Node("movie", "media", "Movie", path=str(source), media_type="video")
        store.tree(TreeCommand(profile, "playlist", nodes=(node,)))


def test_merge_duplicates_and_reopen_without_replacing_the_shared_file(database):
    root = database.parent / "media"
    first = legacy(database, VIDEO, b"video")
    second = legacy(database, VIDEO, b"video")
    audio = legacy(database, AUDIO, b"music")
    stop = Event()
    stop.set()
    migrate_media_cache(database, stop.is_set)
    assert not root.exists()
    stop.clear()
    migrate_media_cache(database, stop.is_set)
    assert not first.exists() and not second.exists() and not audio.exists()
    shared = Path(MediaCatalog(database).cached_path(VIDEO))
    assert shared.read_bytes() == b"video"
    assert Path(MediaCatalog(database).cached_path(AUDIO)).read_bytes() == b"music"
    assert not MediaCatalog(database).cached_path(VIDEO.replace("track=1", "track=2"))
    assert not MediaCatalog(database).cached_path(VIDEO.replace("example", "other"))

    conflict = legacy(database, VIDEO, b"other")
    with shared.open("rb") as playing:
        migrate_media_cache(database, stop.is_set)
        assert playing.read() == shared.read_bytes() == b"video"
        assert conflict.read_bytes() == b"other"


def test_keep_a_saved_local_path_from_another_profile_without_copying_bytes(database):
    local = legacy(database, VIDEO, b"original")
    store_source(database, local)
    migrate_media_cache(database, Event().is_set)
    shared = Path(MediaCatalog(database).cached_path(VIDEO))
    assert shared.samefile(local)
    assert local.read_bytes() == b"original"


def test_ignore_foreign_partial_empty_and_non_regular_entries(database):
    empty = legacy(database, VIDEO, b"")
    unrelated = empty.parent / "movie.mp4"
    partial = empty.with_suffix(".mp4.tmp")
    document = empty.with_suffix(".txt")
    foreign = database.parent / "profiles" / "other" / "media" / empty.name
    foreign.parent.mkdir(parents=True)
    for path in (unrelated, partial, document, foreign):
        path.write_bytes(b"keep")
    download_path(empty.parent, AUDIO).mkdir()
    migrate_media_cache(database, Event().is_set)
    assert all(path.read_bytes() == b"keep" for path in (unrelated, partial, document, foreign))
    assert empty.exists()
    assert not MediaCatalog(database).cached_path(VIDEO)
    assert not list_cached_media(database, Event().is_set)


def test_failed_migration_does_not_destroy_the_only_copy(database, monkeypatch):
    file = legacy(database, VIDEO, b"video")

    def denied(*args, **kwargs):
        raise PermissionError

    with monkeypatch.context() as patch:
        patch.setattr(Path, "hardlink_to", denied)
        migrate_media_cache(database, Event().is_set)
        assert file.read_bytes() == b"video"
    migrate_media_cache(database, Event().is_set)
    assert Path(MediaCatalog(database).cached_path(VIDEO)).read_bytes() == b"video"


def test_manual_removal_checks_selection_playback_replacement_and_local_references(database):
    legacy(database, VIDEO, b"video")
    migrate_media_cache(database, Event().is_set)
    root = database.parent / "media"
    foreign = root / "personal.mp4"
    foreign.write_bytes(b"keep")
    (item,) = list_cached_media(database, Event().is_set)
    assert item.path == download_path(root, VIDEO) and item.size == 5

    player = PlaybackLease()
    try:
        assert player.acquire(MediaCatalog(database), VIDEO) == str(item.path)
        assert not delete_cached_media(database, item)
    finally:
        player.release()
    assert not delete_cached_media(database, replace(item, path=foreign))
    assert foreign.read_bytes() == b"keep"
    item.path.write_bytes(b"newer video")
    assert not delete_cached_media(database, item)
    (current,) = list_cached_media(database, Event().is_set)
    store_source(database, current.path)
    assert not delete_cached_media(database, current)
    assert current.path.read_bytes() == b"newer video"


def test_manual_removal_is_durable_and_idempotent(database):
    legacy(database, AUDIO, b"audio")
    migrate_media_cache(database, Event().is_set)
    (item,) = list_cached_media(database, Event().is_set)
    assert delete_cached_media(database, item)
    assert not delete_cached_media(database, item)
    migrate_media_cache(database, Event().is_set)
    assert not MediaCatalog(database).cached_path(AUDIO)


def test_catalog_retains_playable_download_metadata_after_last_tree_disappears(database):
    with closing(ProfileRepository(database)) as store:
        profile = store.create("Video")
        node = Node("v", "media", "Original title", path=VIDEO, media_type="video")
        store.tree(TreeCommand(profile, "playlist", nodes=(node,)))
        legacy(database, VIDEO, b"video")
        migrate_media_cache(database, Event().is_set)
        store.remove(profile)
    migrate_media_cache(database, Event().is_set)
    (item,) = list_cached_media(database, Event().is_set)
    assert (item.title, item.url, item.media_type, item.size) == (node.title, VIDEO, "video", 5)
    assert delete_cached_media(database, item)
    assert not list_cached_media(database, Event().is_set)


def checksum(data: bytes) -> str:
    return md5(data, usedforsecurity=False).hexdigest()


def test_playback_requires_the_requested_recording_even_when_the_url_matches(database):
    catalog = MediaCatalog(database)
    catalog.downloads.mkdir()
    path = download_path(catalog.downloads, AUDIO)
    path.write_bytes(b"first")
    digest = checksum(b"first")
    catalog.record_download(path, 5, AUDIO, checksum=digest)
    lease = PlaybackLease()
    try:
        assert lease.acquire(catalog, AUDIO, checksum=digest.upper()) == str(path)
        assert lease.pinned
        assert lease.acquire(catalog, AUDIO, checksum=checksum(b"other")) == AUDIO
        assert not lease.pinned
        assert lease.acquire(catalog, AUDIO, checksum=digest) == str(path)
        assert lease.pinned
        unavailable = MediaCatalog(database.with_name("missing.db"))
        assert lease.acquire(unavailable, AUDIO, checksum=digest) == AUDIO
        assert not lease.pinned
    finally:
        lease.release()


def test_verified_rotations_share_one_file_title_and_playback_lease(database):
    catalog = MediaCatalog(database)
    catalog.downloads.mkdir()
    original = download_path(catalog.downloads, VIDEO)
    data = b"video"
    digest = checksum(data)
    catalog.record_download(original, len(data), VIDEO, title="Concert", checksum=digest.upper())
    rotated = VIDEO.replace("example", "other")
    alternate = VIDEO + "&token=next"
    assert not catalog.resolve_download(rotated, digest)
    original.write_bytes(data)
    assert catalog.resolve_download(rotated, digest, "Playlist name") == str(original)
    assert catalog.resolve_download(alternate, digest.upper()) == str(original)
    migrate_media_cache(database, Event().is_set)

    reopened = MediaCatalog(database)
    urls = [VIDEO, rotated, alternate]
    assert reopened.cached_paths(iter([*urls, rotated, AUDIO, "invalid"])) == dict.fromkeys(
        urls, str(original)
    )
    assert reopened.resolve_download(rotated) == str(original)
    (item,) = list_cached_media(database, Event().is_set)
    assert (item.path, item.title, item.url) == (original, "Concert", VIDEO)
    lease = PlaybackLease()
    try:
        assert lease.acquire(reopened, rotated) == str(original)
        assert not delete_cached_media(database, item)
    finally:
        lease.release()
    assert delete_cached_media(database, item)
    assert not reopened.cached_paths(urls)
    original.write_bytes(data)
    assert reopened.cached_paths(urls) == {VIDEO: str(original)}
    assert not reopened.resolve_download(alternate, digest)


def test_legacy_download_requires_verification_before_reuse_by_checksum(database):
    legacy(database, VIDEO, b"video")
    migrate_media_cache(database, Event().is_set)
    catalog = MediaCatalog(database)
    rotated = VIDEO.replace("example", "other")
    digest = checksum(b"video")
    assert not catalog.resolve_download(rotated, digest)
    assert not catalog.resolve_download(VIDEO, checksum(b"other"))
    direct = catalog.resolve_download(VIDEO, digest)
    assert direct == str(download_path(catalog.downloads, VIDEO))
    assert not catalog.resolve_download(rotated)
    assert not catalog.resolve_download(rotated, "bad")
    assert not catalog.resolve_download(rotated, checksum(b"other"))
    assert catalog.resolve_download(rotated, digest, "Recovered") == direct
    (item,) = list_cached_media(database, Event().is_set)
    assert item.title == "Recovered"


def test_verified_repeat_does_not_reread_an_unchanged_binary(database, monkeypatch):
    catalog = MediaCatalog(database)
    catalog.downloads.mkdir()
    path = download_path(catalog.downloads, VIDEO)
    path.write_bytes(b"video")
    digest = checksum(b"video")
    assert catalog.resolve_download(VIDEO, digest) == str(path)
    rotated = VIDEO + "&token=next"
    assert catalog.resolve_download(rotated, digest) == str(path)

    def unexpected_read(*args, **kwargs):
        pytest.fail("A repeated request read the entire file again")

    with monkeypatch.context() as patch:
        patch.setattr("solin.core.media.catalog.file_digest", unexpected_read)
        for url in (VIDEO, rotated):
            assert catalog.resolve_download(url, digest) == str(path)
    path.write_bytes(b"other")
    os.utime(path, (100, 100))
    assert not catalog.resolve_download(VIDEO, digest)
    assert not catalog.resolve_download(rotated, digest)


def test_alias_rechecks_bytes_and_never_follows_replaced_content(database):
    catalog = MediaCatalog(database)
    catalog.downloads.mkdir()
    path = download_path(catalog.downloads, VIDEO)
    digest = checksum(b"video")
    catalog.record_download(path, 5, VIDEO, checksum=digest)
    rotated = VIDEO + "&token=next"
    path.write_bytes(b"other")
    assert not catalog.resolve_download(rotated, digest)
    assert not catalog.cached_path(rotated)
    path.write_bytes(b"video")
    assert catalog.resolve_download(rotated, digest) == str(path)
    path.write_bytes(b"shorter")
    assert not catalog.cached_paths([rotated, VIDEO])
    catalog.record_download(path, 7, VIDEO, checksum=checksum(b"shorter"))
    assert not catalog.cached_path(rotated)
    assert not catalog.resolve_download(rotated, digest)
    assert catalog.cached_path(VIDEO) == str(path)


def test_migration_fills_missing_title_without_retiring_verified_aliases(database):
    catalog = MediaCatalog(database)
    catalog.downloads.mkdir()
    original = download_path(catalog.downloads, VIDEO)
    original.write_bytes(b"video")
    digest = checksum(b"video")
    catalog.record_download(original, 5, VIDEO, checksum=digest)
    rotated = VIDEO + "&token=next"
    assert catalog.resolve_download(rotated, digest)
    store_source(database, VIDEO)
    migrate_media_cache(database, Event().is_set)
    (item,) = list_cached_media(database, Event().is_set)
    assert item.title == "Movie"
    assert catalog.cached_path(rotated) == str(original)


def test_batch_lookup_keeps_late_hits_and_ignores_unavailable_files(database):
    catalog = MediaCatalog(database)
    catalog.downloads.mkdir()
    urls = [VIDEO + f"&id={index}" for index in range(1001)]
    path = download_path(catalog.downloads, urls[-1])
    path.write_bytes(b"video")
    download_path(catalog.downloads, urls[0]).mkdir()
    download_path(catalog.downloads, urls[1]).touch()
    assert catalog.cached_paths(iter(urls)) == {urls[-1]: str(path)}
