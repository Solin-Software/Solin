"""Part items: media-list entries that put a part on the outputs instead of a file.

Projecting a Part takes a scene on the projection and the virtual camera; projecting
something else (or stopping) puts back what they showed before. A Part either shows a
chosen scene (a platform camera, a sign-language speaker) or, in a Solin-hosted meeting,
the remote participants made "next" (the scene with one or two participant boxes).

The target is kept in the item's ``url`` (``solin-part:participants`` or
``solin-part:scene/<scene id>``), so playlists store, copy and order Parts like any item.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from .items import PlaylistMediaItem, create_playlist_item

PART_TYPE = "part"
PART_URL_PREFIX = "solin-part:"
PART_MIME_TYPE = "application/x-solin-part"
_PARTICIPANTS = "participants"
_SCENE = "scene/"


def part_url(scene_id: str = "") -> str:
    """The url of a Part showing ``scene_id``, or the meeting's next participants when empty."""

    return f"{PART_URL_PREFIX}{_SCENE}{scene_id}" if scene_id else f"{PART_URL_PREFIX}{_PARTICIPANTS}"


def is_part_url(url: str) -> bool:
    return isinstance(url, str) and url.startswith(PART_URL_PREFIX)


def is_part_item(item: Mapping[str, Any] | None) -> bool:
    return bool(item) and (item.get("type") == PART_TYPE or is_part_url(str(item.get("url") or "")))  # type: ignore[union-attr]


def part_scene_id(url: str) -> str:
    """The scene a Part shows; ``""`` for the hosted meeting's next participants."""

    if not is_part_url(url):
        return ""
    target = url[len(PART_URL_PREFIX):]
    return target[len(_SCENE):] if target.startswith(_SCENE) else ""


def create_part_item(title: str, scene_id: str = "") -> PlaylistMediaItem:
    return create_playlist_item(title, part_url(scene_id), type=PART_TYPE, auto_title=False)


# The scenes a new Part may show: ``[(scene id, name), ...]``, set by the main window
# (the playlist widgets have no scene runtime of their own).
scene_choices: Callable[[], list[tuple[str, str]]] = lambda: []  # noqa: E731
