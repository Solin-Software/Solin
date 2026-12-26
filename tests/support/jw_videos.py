"""Mediator responses for a small, deterministic video catalog."""

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

CDN = "https://cfp2.jw-cdn.org/"
START = datetime(2026, 1, 1, tzinfo=UTC)


def media(number: int, title: str = "", **fields) -> dict:
    """Higher numbers are newer."""
    return {
        "naturalKey": f"pub-demo_E_{number}_VIDEO",
        "type": "video",
        "title": title or f"Video {number}",
        "firstPublished": (START + timedelta(days=number)).isoformat(),
        "duration": 61.4,
        "files": [
            {
                "progressiveDownloadURL": f"{CDN}{number}-{height}.mp4",
                "mimetype": "video/mp4",
                "label": f"{height}p",
                "subtitled": False,
            }
            for height in (240, 480, 720)
        ],
        **fields,
    }


def category(key: str, items: Iterable[dict] = (), children: Iterable[tuple[str, str]] = ()) -> dict:
    """A section keeps its videos inside subcategories, while the latest list keeps them at the root."""
    listed: list[dict] = [{"key": child, "name": name} for child, name in children]
    items = list(items)
    if key != "LatestVideos" and items:
        listed.append({"key": f"{key}All", "name": "Everything", "media": items})
        items = []
    return {"category": {"key": key, "name": key, "subcategories": listed, "media": items}}


class Provider:
    """Answers catalog URLs from replaceable sections and records what was requested."""

    def __init__(self, sections: dict[str, list[dict]], latest: Iterable[dict] = ()):
        self.sections = sections
        self.latest = list(latest)
        self.failing: set[str] = set()
        self.requests: list[tuple[str, str]] = []

    def __call__(self, url: str) -> dict:
        language, key = url.partition("?")[0].rsplit("/", 2)[-2:]
        self.requests.append((language, key))
        if key in self.failing:
            raise OSError("offline")
        if key == "VideoOnDemand":
            return category(key, children=[(name, f"{name} title") for name in self.sections])
        if key == "LatestVideos":
            return category(key, self.latest)
        return category(key, self.sections[key]) if key in self.sections else {}

    def requested(self) -> list[str]:
        keys, self.requests = sorted(key for _, key in self.requests), []
        return keys
