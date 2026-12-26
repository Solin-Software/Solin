"""Schema and filesystem upgrades must be independently restartable."""

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from threading import Event

import pytest

from solin.core.media.catalog import MediaCatalog
from solin.core.media.publication_assets import PublicationAssetStore
from solin.features.profiles.media_migration import migrate_media
from solin.features.profiles.repository import ProfileRepository
from tests.support.storage import create_database


def legacy_image(root: Path, data: bytes) -> Path:
    digest = hashlib.sha256(data).hexdigest()
    file = root / (digest + ".jpg")
    root.mkdir(exist_ok=True)
    file.write_bytes(data)
    file.with_suffix(".json").write_text(json.dumps({"filename": "original.jpg", "title": "Illustration"}))
    return file


def test_upgrade_retains_input_until_commit_and_recovers_after_interruption(tmp_path, monkeypatch):
    database = create_database(tmp_path)
    assets = PublicationAssetStore(database)
    image = legacy_image(assets.root, b"image")
    sidecar = image.with_suffix(".json")
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("DROP TABLE media_assets")
        db.execute("PRAGMA user_version=5")
    with closing(ProfileRepository(database)) as store:
        store.load_catalog()
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("""CREATE TRIGGER stop BEFORE INSERT ON media_assets
                      BEGIN SELECT RAISE(FAIL,'disk error'); END""")
        with pytest.raises(sqlite3.IntegrityError):
            migrate_media(database, Event().is_set)
        assert sidecar.exists() and image.read_bytes() == b"image"
        db.execute("DROP TRIGGER stop")
    with monkeypatch.context() as patch:

        def fail_cleanup(path):
            raise PermissionError

        patch.setattr(Path, "unlink", fail_cleanup)
        migrate_media(database, Event().is_set)
        assert sidecar.exists()
        assert assets.path_for(image.stem) == str(image)
    migrate_media(database, Event().is_set)
    assert not sidecar.exists() and image.read_bytes() == b"image"
    (item,) = assets.list_items()
    assert (item.filename, item.display_title, item.size) == ("original.jpg", "Illustration", 5)


def test_unverified_sources_are_not_claimed_or_deleted_and_missing_images_retain_identity(tmp_path):
    database = create_database(tmp_path)
    assets = PublicationAssetStore(database)
    changed = legacy_image(assets.root, b"first")
    changed.write_bytes(b"different")
    bad = legacy_image(assets.root, b"second")
    bad.with_suffix(".json").write_text("{")
    missing = legacy_image(assets.root, b"missing")
    missing.unlink()
    migrate_media(database, Event().is_set)
    assert changed.with_suffix(".json").exists() and bad.with_suffix(".json").exists()
    assert not missing.with_suffix(".json").exists()
    assert not assets.list_items()
    assert assets.publish("next.png", b"missing")[0] == str(missing)
    assets.collect(set)
    assert changed.read_bytes() == b"different" and bad.read_bytes() == b"second"


def test_failed_publication_never_appears_as_available_and_retry_keeps_the_same_path(tmp_path, monkeypatch):
    from solin.core.media import publication_assets

    database = create_database(tmp_path)
    assets = PublicationAssetStore(database)
    digest = hashlib.sha256(b"data").hexdigest()
    with monkeypatch.context() as patch:

        def fail_publish(path, data):
            raise OSError

        patch.setattr(publication_assets, "_write_once", fail_publish)
        with pytest.raises(OSError):
            assets.publish("first.png", b"data")
    assert not assets.path_for(digest) and not assets.list_items()
    path, _ = assets.publish("renamed.jpg", b"data")
    assert Path(path).suffix == ".png"
    assert MediaCatalog(database).get("image", digest) is not None
