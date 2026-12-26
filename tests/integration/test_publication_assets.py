"""Shared publication image storage and its handoff to persistent references."""

import hashlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from solin.core.media.publication_assets import PublicationAssetStore
from tests.support.storage import create_database


@pytest.fixture
def store(tmp_path: Path) -> PublicationAssetStore:
    return PublicationAssetStore(create_database(tmp_path))


def test_first_publication_survives_duplicate_manual_removal_and_repair(store: PublicationAssetStore):
    data = b"original"
    path, digest = store.publish("first.JPEG", data, title="  Illustration  ")
    other = PublicationAssetStore(store.catalog.database)
    assert digest == hashlib.sha256(data).hexdigest()
    assert Path(path) == store.root / f"{digest}.jpeg"
    assert other.publish("other.png", data) == (path, digest)
    (item,) = other.list_items()
    assert (item.path, item.filename, item.display_title, item.size) == (
        path,
        "first.JPEG",
        "Illustration",
        len(data),
    )
    assert other.remove(path)
    assert not other.remove(path)
    assert store.owns(path) and store.asset_id(path) == digest
    assert store.list_items() == [] and store.path_for(digest) == ""
    assert store.collect(lambda: {path}, retain_images=True) == []
    with pytest.raises(ValueError):
        other.publish("next.jpg", b"wrong revision", expected_sha256=digest)
    assert other.publish("other.png", data, expected_sha256=digest) == (path, digest)
    assert other.path_for(digest) == path and other.list_items() == [item]
    assert other.collect(set, retain_images=True) == []
    assert other.remove(path)
    assert store.collect(set, retain_images=True) == []
    assert not list(store.root.iterdir())


def test_worker_lease_spans_commit_and_releases_on_cancellation(store: PublicationAssetStore):
    other = PublicationAssetStore(store.catalog.database)
    lease = store.lease()
    with ThreadPoolExecutor(max_workers=1) as workers:
        path, digest = workers.submit(lease.publish, "source.jpg", b"source").result(timeout=10)
        assert lease.publish("duplicate.png", b"source") == (path, digest)
        with pytest.raises(OSError):
            other.remove(path)
        assert other.collect(set) == []
        workers.submit(lease.close).result(timeout=10)
    lease.close()
    with pytest.raises(RuntimeError):
        lease.publish("cancelled.jpg", b"cancelled")
    assert other.collect(lambda: {digest}) == []
    abandoned = ""
    with pytest.raises(RuntimeError), store.lease([path]) as pending:
        abandoned, _ = pending.publish("abandoned.jpg", b"abandoned")
        assert other.collect(set) == []
        raise RuntimeError("transaction failed")
    assert other.collect(lambda: {path}) == [abandoned]
    assert other.collect(set) == [path]


def test_publication_has_one_binary_and_no_auxiliary_metadata_files(store):
    path, digest = store.publish("source.jpg", b"source", title="Original title")
    assert list(store.root.iterdir()) == [Path(path)]
    assert store.path_for(digest) == path
