"""Compressed JWPUB storage shared by publication workers and background maintenance."""

import hashlib
import os
import time
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from solin.core.jw import archive


def _zip(name: str, data: bytes) -> bytes:
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as package:
        package.writestr(name, data)
    return buffer.getvalue()


_DB = b"SQLite format 3\0" + bytes(128)
_CONTENTS = _zip("publication.db", _DB)
_PACKAGE = _zip("contents", _CONTENTS)
_MD5 = hashlib.md5(_PACKAGE, usedforsecurity=False).hexdigest()
_KEY = ("mwb", "E", "20261100")


class _Response(BytesIO):
    def __init__(self, size: int | None = len(_PACKAGE)):
        super().__init__(_PACKAGE)
        self.headers = {} if size is None else {"Content-Length": str(size)}


def _running() -> bool:
    return False


def _seed(directory: Path, identity=_KEY, *, age_days: int = 0) -> Path:
    digest = hashlib.sha256(repr(identity).encode()).hexdigest()
    path = directory / f"{digest}.jwpub"
    path.write_bytes(_PACKAGE)
    modified = time.time() - age_days * 86400
    os.utime(path, (modified, modified))
    return path


def test_expiry_precedes_preference_then_lru_within_each_group(tmp_path):
    expired = ("w", "E", "20260500")
    current = ("mwb", "E", "20260900")
    preferred = {expired, current, _KEY}
    _seed(tmp_path, expired, age_days=31)
    older = _seed(tmp_path, current, age_days=29)
    newer = _seed(tmp_path, age_days=20)
    _seed(tmp_path, ("w", "T", "20261000"), age_days=10)
    recent = _seed(tmp_path, ("w", "E", "20261000"), age_days=1)

    archive.prune_archives(tmp_path, preferred, _running, max_bytes=3 * len(_PACKAGE))
    assert set(tmp_path.iterdir()) == {older, newer, recent}
    archive.prune_archives(tmp_path, preferred, _running, max_bytes=len(_PACKAGE))
    assert set(tmp_path.iterdir()) == {newer}


def test_only_verified_reuse_refreshes_expiry(tmp_path):
    used = _seed(tmp_path, age_days=32)
    missed = ("w", "E", "0")
    _seed(tmp_path, missed, age_days=32)
    with archive.open_archive(tmp_path, _KEY, _MD5, _running) as opened:
        assert opened.db.read_bytes() == _DB
    with pytest.raises(FileNotFoundError), archive.open_archive(tmp_path, missed, "0" * 32, _running):
        pytest.fail("Wrong revision")
    archive.prune_archives(tmp_path, {missed}, _running)
    assert set(tmp_path.iterdir()) == {used}


def test_nested_readers_protect_scratch_and_count_against_budget(tmp_path):
    used = _seed(tmp_path)
    other = _seed(tmp_path, ("w", "E", "0"))
    with ThreadPoolExecutor(1) as pool, archive.open_archive(tmp_path, _KEY, _MD5, _running) as first:
        with archive.open_archive(tmp_path, _KEY, _MD5, _running) as second:
            pool.submit(archive.prune_archives, tmp_path, set(), _running, max_bytes=len(_PACKAGE)).result(5)
            assert not other.exists() and second.db.is_file()
        pool.submit(archive.prune_archives, tmp_path, set(), _running, max_bytes=0).result(5)
        assert used.is_file() and first.db.is_file() and not second.db.exists()
    archive.prune_archives(tmp_path, set(), _running, max_bytes=0)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("size", [None, len(_PACKAGE)])
def test_retention_limit_does_not_block_download_or_offline_use(tmp_path, monkeypatch, size):
    monkeypatch.setattr(archive, "_MAX_RETAINED_BYTES", len(_PACKAGE) - 1)
    monkeypatch.setattr(archive, "open_resource", lambda url: _Response(size))
    with archive.open_archive(tmp_path, _KEY, _MD5, _running, url="fixture") as opened:
        assert opened.db.read_bytes() == _DB
    assert not list(tmp_path.iterdir())
    _seed(tmp_path)
    with archive.open_archive(tmp_path, _KEY, _MD5, _running) as cached:
        assert cached.db.read_bytes() == _DB
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("size", [0, -1, len(_PACKAGE) - 1, len(_PACKAGE) + 1])
def test_inconsistent_lengths_leave_no_scratch(tmp_path, monkeypatch, size):
    monkeypatch.setattr(archive, "open_resource", lambda url: _Response(size))
    with pytest.raises(ValueError), archive.open_archive(tmp_path, _KEY, "", _running, url="fixture"):
        pytest.fail("Invalid length")
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "limit,value", [("_MAX_MEMBERS", 1), ("_MAX_EXPANDED", len(_CONTENTS) + len(_DB) - 1)]
)
def test_nested_limits_apply_even_to_transient_downloads(tmp_path, monkeypatch, limit, value):
    monkeypatch.setattr(archive, limit, value)
    monkeypatch.setattr(archive, "_MAX_RETAINED_BYTES", 0)
    monkeypatch.setattr(archive, "open_resource", lambda url: _Response())
    with pytest.raises(ValueError), archive.open_archive(tmp_path, _KEY, _MD5, _running, url="fixture"):
        pytest.fail("Exceeded combined limits")
    assert not list(tmp_path.iterdir())
