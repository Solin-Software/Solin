"""Worker-side thumbnail persistence in disposable profile directories."""

import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from PySide6.QtGui import QImage

from solin.core.media.assets.cache import DiskCache

A, B, C = ("a" * 64, "b" * 64, "c" * 64)


def thumbnail(pixel: int = 0x80402010) -> QImage:
    image = QImage(32, 18, QImage.Format.Format_ARGB32)
    image.fill(pixel)
    return image


class DiskCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "perfil-ç"
        self.cache = DiskCache(self.root)

    def test_lazy_profile_local_storage_and_last_successful_revision(self) -> None:
        self.assertFalse(self.root.exists())
        self.assertIsNone(self.cache.get(A, None))
        self.cache.put(A, "first", thumbnail())
        self.assertIsNone(self.cache.get(A, "second"))
        self.assertEqual(DiskCache(self.root).get(A, None), thumbnail())
        self.assertIsNone(DiskCache(self.root.parent / "other").get(A, None))

        updated = thumbnail(0xFF123456)
        self.cache.put(A, "second", updated)
        reopened = DiskCache(self.root)
        self.assertIsNone(reopened.get(A, "first"))
        self.assertEqual(reopened.get(A, "second"), updated)
        self.assertEqual(reopened.get(A, None), updated)
        self.assertEqual(len(list(self.root.glob("*.png"))), 1)

    def test_budget_counts_encoded_bytes_and_evicts_least_recent_hit(self) -> None:
        self.cache.put(A, "1", thumbnail())
        size = next(self.root.glob("*.png")).stat().st_size
        cache = DiskCache(self.root, limit=2 * size)
        cache.put(B, "1", thumbnail())
        self.assertIsNotNone(cache.get(A, None))
        self.assertIsNone(cache.get(B, "2"))
        cache.put(C, "1", thumbnail())
        self.assertIsNone(cache.get(B, None))
        self.assertEqual(cache.get(A, "1"), thumbnail())
        self.assertEqual(cache.get(C, "1"), thumbnail())
        self.assertEqual(sum(p.stat().st_size for p in self.root.glob("*.png")), 2 * size)

        smaller = DiskCache(self.root, limit=size)
        smaller.put(C, "2", thumbnail())
        larger = QImage(256, 256, QImage.Format.Format_ARGB32)
        larger.fill(0xFFFFFFFF)
        smaller.put(A, "3", larger)
        self.assertIsNone(smaller.get(A, None))
        self.assertEqual(smaller.get(C, "2"), thumbnail())
        self.assertEqual(len(list(self.root.glob("*.png"))), 1)

    def test_invalid_inputs_and_unavailable_storage(self) -> None:
        for key in ("", "../escape", "x" * 64, A + "/child"):
            with self.subTest(key=key):
                self.cache.put(key, "1", thumbnail())
                self.assertIsNone(self.cache.get(key, None))
        self.cache.put(A, "1", QImage())
        DiskCache(self.root, limit=0).put(A, "1", thumbnail())
        self.assertIsNone(self.cache.get(A, None))
        blocked = self.root.parent / "file"
        blocked.write_bytes(b"unrelated")
        cache = DiskCache(blocked)
        cache.put(A, "1", thumbnail())
        self.assertIsNone(cache.get(A, None))
        self.assertEqual(blocked.read_bytes(), b"unrelated")

    def test_damaged_or_missing_payload_can_be_replaced(self) -> None:
        self.cache.put(A, "1", thumbnail())
        path = next(self.root.glob("*.png"))
        path.write_bytes(b"x" * path.stat().st_size)
        self.assertIsNone(self.cache.get(A, "1"))
        self.cache.put(A, "1", thumbnail())
        next(self.root.glob("*.png")).unlink()
        self.assertIsNone(self.cache.get(A, None))
        self.cache.put(A, "2", thumbnail())
        self.assertEqual(self.cache.get(A, "2"), thumbnail())

    def test_corrupt_index_and_denied_access_are_misses(self) -> None:
        self.cache.put(A, "1", thumbnail())
        with patch.object(sqlite3, "connect", side_effect=sqlite3.OperationalError("readonly")):
            self.cache.put(A, "2", thumbnail())
            self.assertIsNone(self.cache.get(A, None))
        self.assertEqual(self.cache.get(A, "1"), thumbnail())
        next(self.root.glob("*.sqlite3")).write_bytes(b"invalid database")
        self.assertIsNone(self.cache.get(A, None))
        self.cache.put(A, "2", thumbnail())
        self.assertIsNone(self.cache.get(A, "2"))

    def test_failed_publication_preserves_previous_file_and_revision(self) -> None:
        self.cache.put(A, "1", thumbnail())
        with closing(sqlite3.connect(next(self.root.glob("*.sqlite3")))) as db:
            db.execute("""CREATE TRIGGER reject BEFORE INSERT ON entries
                          BEGIN SELECT RAISE(ABORT, 'full'); END""")
        self.cache.put(A, "2", thumbnail(0xFF000000))
        self.assertIsNone(self.cache.get(A, "2"))
        self.assertEqual(self.cache.get(A, None), thumbnail())
        self.assertEqual(len(list(self.root.glob("*.png"))), 1)

    def test_reopen_collects_interrupted_cleanup_without_deleting_unrelated_files(self) -> None:
        self.cache.put(A, "1", thumbnail())
        unrelated = self.root / "original.png"
        unrelated.write_bytes(b"keep")
        with patch.object(Path, "unlink", side_effect=PermissionError):
            self.cache.put(A, "2", thumbnail(0xFF000000))
        self.assertEqual(DiskCache(self.root).get(A, None), thumbnail(0xFF000000))
        self.assertEqual(unrelated.read_bytes(), b"keep")
        self.assertEqual(len(list(self.root.glob("*.png"))), 2)

    def test_eviction_never_follows_a_path_from_a_damaged_index(self) -> None:
        self.cache.put(A, "1", thumbnail())
        outside = self.root.parent / "original.png"
        outside.write_bytes(b"keep")
        with closing(sqlite3.connect(next(self.root.glob("*.sqlite3")))) as db, db:
            db.execute("UPDATE entries SET filename = ?", ("../original.png",))
        self.assertIsNone(DiskCache(self.root, limit=1).get(A, None))
        self.assertEqual(outside.read_bytes(), b"keep")

    def test_two_workers_never_mix_revisions_and_release_files(self) -> None:
        start = Barrier(2)

        def work(pixel: int) -> None:
            image = thumbnail(0xFF000000 | pixel)
            revision = str(pixel)
            start.wait(timeout=5)
            for _ in range(10):
                self.cache.put(A, revision, image)
                hit = self.cache.get(A, revision)
                if hit is not None:
                    self.assertEqual(hit, image)
            self.cache.put(B if pixel == 1 else C, revision, image)

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(work, (1, 2)))
        moved = self.root.rename(self.root.with_name("reopened"))
        reopened = DiskCache(moved)
        first, second = thumbnail(0xFF000001), thumbnail(0xFF000002)
        self.assertEqual(reopened.get(B, "1"), first)
        self.assertEqual(reopened.get(C, "2"), second)
        self.assertIn(reopened.get(A, None), (first, second))
