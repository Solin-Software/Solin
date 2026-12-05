from __future__ import annotations

import time
import unittest
from pathlib import Path
from unittest.mock import patch

from solin.core.jw import catalog as svc
from solin.core.jw.catalog import JWMediaCatalogCachePaths, JWMediaItem


def cache_paths() -> JWMediaCatalogCachePaths:
    return JWMediaCatalogCachePaths(Path("cache"), Path("thumbs"))


def item(
    key: str,
    *,
    published: str = "2026-01-01T00:00:00Z",
    guid: str | None = None,
    url: str | None = None,
) -> JWMediaItem:
    return JWMediaItem(
        id=f"id-{key}",
        title=f"Video {key}",
        language="E",
        media_type="video",
        source="category:LatestVideos",
        download_url=url or f"https://cdn.example/{key}.mp4",
        guid=guid if guid is not None else f"guid-{key}",
        natural_key=f"natural-{key}",
        first_published=published,
    )


class JWMediaCatalogLatestDeltaTests(unittest.TestCase):
    def stale_snapshot(self, items: list[JWMediaItem]) -> dict:
        return {
            "_fetched_at": time.time() - svc._CATALOG_REFRESH_INTERVAL_S - 60,
            "completed_categories": ["LatestVideos", "CatA"],
            "all_categories": ["LatestVideos", "CatA"],
            "items": [media_item.to_dict() for media_item in items],
        }

    def test_latest_delta_adds_new_items_when_latest_contains_known_item(self):
        old = item("old", published="2026-01-01T00:00:00Z")
        latest_items = [
            *[
                item(f"new-{idx}", published=f"2026-01-{idx + 2:02d}T00:00:00Z")
                for idx in range(11)
            ],
            old,
        ]
        fetched_categories: list[str] = []

        def fetch_category_media(_language, category, **_kwargs):
            fetched_categories.append(category)
            return {}, time.time(), False

        with (
            patch.object(svc, "_load_catalog_snapshot", return_value=self.stale_snapshot([old])),
            patch.object(svc, "_discover_video_categories", return_value=["LatestVideos", "CatA"]),
            patch.object(svc, "_fetch_category_media", side_effect=fetch_category_media),
            patch.object(svc, "_parse_category_media", return_value=latest_items),
            patch.object(svc, "_save_catalog_snapshot") as save_snapshot,
        ):
            items, _fetched_at, from_cache = svc.fetch_jw_video_catalog(
                "E",
                cache_paths=cache_paths(),
            )

        self.assertTrue(from_cache)
        self.assertEqual(fetched_categories, ["LatestVideos"])
        self.assertEqual(len(items), 12)
        self.assertIn("guid-old", {media_item.guid for media_item in items})
        save_snapshot.assert_called_once()

    def test_fresh_complete_snapshot_skips_category_discovery(self):
        cached = item("cached")
        snapshot = {
            "_fetched_at": time.time(),
            "completed_categories": ["LatestVideos", "CatA"],
            "all_categories": ["LatestVideos", "CatA"],
            "items": [cached.to_dict()],
        }

        with (
            patch.object(svc, "_load_catalog_snapshot", return_value=snapshot),
            patch.object(svc, "_discover_video_categories") as discover,
        ):
            items, _fetched_at, from_cache = svc.fetch_jw_video_catalog(
                "E",
                cache_paths=cache_paths(),
            )

        self.assertTrue(from_cache)
        self.assertEqual([media_item.id for media_item in items], [cached.id])
        discover.assert_not_called()

    def test_forced_refresh_scans_other_categories_even_when_latest_has_known_video(self):
        known = item("known")
        cached = item("cached")
        added = item("added")
        media = {"LatestVideos": [known], "CatA": [added]}

        for fresh in (False, True):
            with self.subTest(fresh=fresh):
                snapshot = self.stale_snapshot([known, cached])
                if fresh:
                    snapshot["_fetched_at"] = time.time()

                with (
                    patch.object(svc, "_load_catalog_snapshot", return_value=snapshot),
                    patch.object(svc, "_discover_video_categories", return_value=list(media)),
                    patch.object(
                        svc, "_fetch_category_media", return_value=({}, time.time(), False)
                    ),
                    patch.object(
                        svc, "_parse_category_media",
                        side_effect=lambda _, query: media[query.category],
                    ),
                    patch.object(svc, "_save_catalog_snapshot"),
                ):
                    items, _fetched_at, _from_cache = svc.fetch_jw_video_catalog(
                        "E",
                        cache_paths=cache_paths(),
                        force=True,
                    )

                self.assertEqual({entry.id for entry in items}, {known.id, cached.id, added.id})

    def test_stale_snapshot_is_published_before_refresh_discovery(self):
        cached = item("cached")
        events: list[tuple[str, int]] = []

        def discover_categories(_language, **_kwargs):
            events.append(("discover", 0))
            return ["LatestVideos", "CatA"]

        def publish(items, _completed, _total):
            events.append(("progress", len(items)))

        with (
            patch.object(
                svc,
                "_load_catalog_snapshot",
                return_value=self.stale_snapshot([cached]),
            ),
            patch.object(
                svc,
                "_discover_video_categories",
                side_effect=discover_categories,
            ),
            patch.object(
                svc,
                "_fetch_category_media",
                return_value=({}, time.time(), False),
            ),
            patch.object(svc, "_parse_category_media", return_value=[cached]),
            patch.object(svc, "_save_catalog_snapshot"),
        ):
            svc.fetch_jw_video_catalog(
                "E",
                cache_paths=cache_paths(),
                progress_callback=publish,
            )

        self.assertEqual(events[0], ("progress", 1))
        self.assertEqual(events[1], ("discover", 0))

    def test_cold_catalog_publishes_latest_before_category_discovery(self):
        latest = item("latest")
        events: list[tuple[str, int]] = []

        def fetch_category(_language, category, **_kwargs):
            events.append((f"fetch:{category}", 0))
            return {}, time.time(), False

        def parse_category(_raw, query):
            return [latest] if query.category == "LatestVideos" else []

        def discover_categories(_language, **_kwargs):
            events.append(("discover", 0))
            return ["LatestVideos", "CatA"]

        def publish(items, _completed, _total):
            events.append(("progress", len(items)))

        with (
            patch.object(svc, "_load_catalog_snapshot", return_value=None),
            patch.object(
                svc,
                "_fetch_category_media",
                side_effect=fetch_category,
            ),
            patch.object(
                svc,
                "_parse_category_media",
                side_effect=parse_category,
            ),
            patch.object(
                svc,
                "_discover_video_categories",
                side_effect=discover_categories,
            ),
            patch.object(svc, "_save_catalog_snapshot"),
        ):
            svc.fetch_jw_video_catalog(
                "E",
                cache_paths=cache_paths(),
                progress_callback=publish,
            )

        self.assertEqual(
            events[:3],
            [
                ("fetch:LatestVideos", 0),
                ("progress", 1),
                ("discover", 0),
            ],
        )
        self.assertEqual(
            [event for event in events if event[0] == "fetch:LatestVideos"],
            [("fetch:LatestVideos", 0)],
        )

    def test_fast_category_scan_coalesces_partial_snapshot_writes(self):
        categories = ["LatestVideos", "CatA", "CatB", "CatC", "CatD"]

        def parse_category(_raw, query):
            return [item(str(query.category))]

        with (
            patch.object(svc, "_load_catalog_snapshot", return_value=None),
            patch.object(
                svc,
                "_fetch_category_media",
                return_value=({}, time.time(), True),
            ),
            patch.object(svc, "_parse_category_media", side_effect=parse_category),
            patch.object(
                svc,
                "_discover_video_categories",
                return_value=categories,
            ),
            patch.object(svc.time, "monotonic", return_value=10.0),
            patch.object(svc, "_save_catalog_snapshot") as save_snapshot,
        ):
            svc.fetch_jw_video_catalog(
                "E",
                cache_paths=cache_paths(),
            )

        # One resumable checkpoint plus the mandatory final snapshot, rather
        # than rewriting the growing catalog once per category.
        self.assertEqual(save_snapshot.call_count, 2)

    def test_latest_delta_with_no_new_items_only_marks_snapshot_checked(self):
        old_1 = item("old-1", published="2026-01-02T00:00:00Z")
        old_2 = item("old-2", published="2026-01-01T00:00:00Z")
        fetched_categories: list[str] = []

        def fetch_category_media(_language, category, **_kwargs):
            fetched_categories.append(category)
            return {}, time.time(), False

        with (
            patch.object(
                svc,
                "_load_catalog_snapshot",
                return_value=self.stale_snapshot([old_1, old_2]),
            ),
            patch.object(svc, "_discover_video_categories", return_value=["LatestVideos", "CatA"]),
            patch.object(svc, "_fetch_category_media", side_effect=fetch_category_media),
            patch.object(svc, "_parse_category_media", return_value=[old_1, old_2]),
            patch.object(svc, "_save_catalog_snapshot") as save_snapshot,
        ):
            items, _fetched_at, from_cache = svc.fetch_jw_video_catalog(
                "E",
                cache_paths=cache_paths(),
            )

        self.assertTrue(from_cache)
        self.assertEqual(fetched_categories, ["LatestVideos"])
        self.assertEqual({media_item.guid for media_item in items}, {"guid-old-1", "guid-old-2"})
        save_snapshot.assert_called_once()

    def test_latest_delta_with_all_returned_items_new_falls_back_to_full_scan(self):
        old = item("old", published="2026-01-01T00:00:00Z")
        latest_items = [
            item(f"new-{idx}", published=f"2026-01-{idx + 2:02d}T00:00:00Z")
            for idx in range(7)
        ]
        cat_item = item("cat", published="2026-01-15T00:00:00Z")
        fetched_categories: list[str] = []
        discover_force_values: list[bool] = []

        def discover_categories(_language, *, force, **_kwargs):
            discover_force_values.append(force)
            return ["LatestVideos", "CatA"]

        def fetch_category_media(_language, category, **_kwargs):
            fetched_categories.append(category)
            return {}, time.time(), False

        def parse_category_media(_raw, query):
            if query.category == "LatestVideos":
                return latest_items
            if query.category == "CatA":
                return [cat_item]
            return []

        with (
            patch.object(svc, "_load_catalog_snapshot", return_value=self.stale_snapshot([old])),
            patch.object(svc, "_discover_video_categories", side_effect=discover_categories),
            patch.object(svc, "_fetch_category_media", side_effect=fetch_category_media),
            patch.object(svc, "_parse_category_media", side_effect=parse_category_media),
            patch.object(svc, "_save_catalog_snapshot"),
        ):
            items, _fetched_at, _from_cache = svc.fetch_jw_video_catalog(
                "E",
                cache_paths=cache_paths(),
            )

        self.assertEqual(discover_force_values, [False, True])
        self.assertEqual(fetched_categories, ["LatestVideos", "LatestVideos", "CatA"])
        self.assertIn("guid-cat", {media_item.guid for media_item in items})

    def test_latest_delta_flag_off_uses_full_refresh_path(self):
        old = item("old", published="2026-01-01T00:00:00Z")
        latest_item = item("latest", published="2026-01-02T00:00:00Z")
        cat_item = item("cat", published="2026-01-03T00:00:00Z")
        fetched_categories: list[str] = []
        discover_force_values: list[bool] = []

        def discover_categories(_language, *, force, **_kwargs):
            discover_force_values.append(force)
            return ["LatestVideos", "CatA"]

        def fetch_category_media(_language, category, **_kwargs):
            fetched_categories.append(category)
            return {}, time.time(), False

        def parse_category_media(_raw, query):
            if query.category == "LatestVideos":
                return [latest_item]
            if query.category == "CatA":
                return [cat_item]
            return []

        with (
            patch.object(svc, "USE_LATEST_DELTA_CATALOG_REFRESH", False),
            patch.object(svc, "_load_catalog_snapshot", return_value=self.stale_snapshot([old])),
            patch.object(svc, "_discover_video_categories", side_effect=discover_categories),
            patch.object(svc, "_fetch_category_media", side_effect=fetch_category_media),
            patch.object(svc, "_parse_category_media", side_effect=parse_category_media),
            patch.object(svc, "_save_catalog_snapshot"),
        ):
            items, _fetched_at, _from_cache = svc.fetch_jw_video_catalog(
                "E",
                cache_paths=cache_paths(),
            )

        self.assertEqual(discover_force_values, [False, True])
        self.assertEqual(fetched_categories, ["LatestVideos", "CatA"])
        self.assertEqual(
            {media_item.guid for media_item in items},
            {"guid-old", "guid-latest", "guid-cat"},
        )


if __name__ == "__main__":
    unittest.main()
