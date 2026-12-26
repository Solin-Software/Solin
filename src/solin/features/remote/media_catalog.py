"""Read the active profile's committed trees without opening or preparing a destination."""

import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from threading import Event

from PySide6.QtCore import QCoreApplication, QUrl

from solin.core.media.assets.service import revision
from solin.core.media.remote import valid_url
from solin.core.remote_control.media.catalog import CatalogBuild, Selection, public_id
from solin.core.remote_control.media.contracts import (
    CatalogCollection,
    CatalogKind,
    CatalogNode,
    CatalogNodeKind,
    ProjectionOrigin,
    ProjectionQueueItem,
    ProjectionSource,
    RemoteMediaKind,
    RemoteMeetingType,
)
from solin.core.remote_control.media.thumbnails import ThumbnailSource
from solin.core.remote_control.sanitization import public_title

from ..media_tree.domain import Tree
from ..media_tree.repository import TreeCommand, in_transaction
from ..meetings.mapping import section_codes
from ..meetings.records import MeetingKey
from ..meetings.storage import linked_metadata
from ..playback.queue import Track
from ..playback.tree import tree_tracks
from ..playlists.repository import Entry


@dataclass(frozen=True, slots=True)
class CatalogRequest:
    database: Path
    profile: str
    playlists: tuple[Entry, ...]
    folders: tuple[Entry, ...]
    meetings: tuple[tuple[date, MeetingKey], ...]


@dataclass(frozen=True, slots=True)
class _Destination:
    kind: CatalogKind
    context: str
    title: str
    week: date | None = None
    meeting_type: RemoteMeetingType | None = None
    cover: str = ""
    sections: dict[str, str] = field(default_factory=dict)


def _destinations(db: sqlite3.Connection, request: CatalogRequest):
    for entry in request.playlists:
        yield _Destination(CatalogKind.PLAYLIST, entry.context, entry.name)
    for entry in request.folders:
        yield _Destination(CatalogKind.LINKED_FOLDER, entry.context, entry.name)
    for week, key in request.meetings:
        dest = request.profile, key.context
        row = db.execute(
            "SELECT title, cover FROM meetings WHERE profile_id=? AND context=?", dest
        ).fetchone()
        if row is None:
            continue
        metadata, _ = linked_metadata(db, dest)
        kind = {
            "mwb": RemoteMeetingType.MIDWEEK,
            "wt": RemoteMeetingType.WEEKEND,
            "memorial": RemoteMeetingType.MEMORIAL,
        }[key.kind]
        yield _Destination(
            CatalogKind.MEETING,
            key.context,
            row[0],
            week,
            kind,
            QUrl(row[1]).toLocalFile(),
            section_codes(metadata),
        )


def build_catalog(request: CatalogRequest, stop: Event) -> CatalogBuild[Track] | None:
    # End the read transaction before probing files, especially on network volumes.
    trees: list[tuple[_Destination, Tree]] = []
    with closing(sqlite3.connect(request.database.absolute().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        build = CatalogBuild[Track]()
        for dest in _destinations(db, request):
            if stop.is_set():
                return None
            result = in_transaction(db, TreeCommand(request.profile, dest.context))
            if result.revision:
                build.revisions[dest.context] = result.revision
                trees.append((dest, result.tree))

    translate = QCoreApplication.translate
    labels = {
        "tgw": translate("MeetingTreePage", "TREASURES FROM GOD'S WORD"),
        "ayfm": translate("MeetingTreePage", "APPLY YOURSELF TO THE FIELD MINISTRY"),
        "lac": translate("MeetingTreePage", "LIVING AS CHRISTIANS"),
        "wt": translate("MeetingsPage", "Watchtower Study"),
        "public_talk": translate("MeetingTreePage", "PUBLIC TALK"),
        "memorial": translate("MeetingTreePage", "Memorial media"),
    }
    versions: dict[str, str | None] = {}
    for dest, tree in trees:
        if stop.is_set():
            return None
        for path in (*tree.paths, *tree.remote_keys):
            if stop.is_set():
                return None
            if path not in versions:
                versions[path] = revision(path)
        _add_collection(build, request.profile, dest, tree, labels, versions)
    return build


def _add_collection(
    build: CatalogBuild[Track],
    profile: str,
    dest: _Destination,
    tree: Tree,
    labels: dict[str, str],
    versions: dict[str, str | None],
) -> None:
    collection_id = public_id(profile, dest.context)
    source = ProjectionSource(dest.kind.value)
    missing = frozenset(p for p in (*tree.paths, *tree.remote_keys) if versions[p] is None)
    tracks = tuple(tree_tracks(tree.nodes, missing, dest.context, {}))
    playable = {track.key: track for track in tracks}

    def thumbnail(node_id: str, item: ThumbnailSource, version: str) -> str:
        build.thumbnails[source.value, collection_id, node_id] = item
        return public_id(collection_id, node_id, item.artwork or item.path, version)

    def project(key: str) -> CatalogNode:
        node = tree.by_id[key]
        identity = public_id(collection_id, key)
        title = public_title(labels.get(dest.sections.get(key, ""), node.title), "Media")
        kind = CatalogNodeKind(node.kind)
        if kind is not CatalogNodeKind.MEDIA:
            return CatalogNode(
                identity,
                kind,
                title,
                tuple(project(child) for child in tree.children.get(key, ())),
                color=public_title(node.color, "") or None,
                collapsed=node.collapsed and kind is not CatalogNodeKind.MARKER,
            )

        origin = ProjectionOrigin(source, collection_id, identity)
        track = playable.get(key)
        build.selections[origin] = Selection(tracks, key) if track else None
        media = RemoteMediaKind(node.media_type or "unknown")
        thumb = None
        if valid_url(node.artwork) or (track and (not node.remote or media is RemoteMediaKind.IMAGE)):
            thumb = thumbnail(
                identity,
                ThumbnailSource(node.path, node.media_type, node.artwork),
                versions.get(node.path) or "",
            )
        build.occurrences[dest.context, key] = ProjectionQueueItem(origin, title, media, thumb)
        return CatalogNode(
            identity,
            kind,
            title,
            media_kind=media,
            duration_ms=max(0, node.details.duration(node.duration)) or None,
            thumbnail_id=thumb,
            available=track is not None,
            unavailable_reason=None if track else "Unavailable",
        )

    cover = None
    if dest.cover and (version := revision(dest.cover)):
        cover = thumbnail("", ThumbnailSource(dest.cover, "image"), version)
    build.collections.append(
        CatalogCollection(
            collection_id,
            dest.kind,
            public_title(dest.title, "Media"),
            tuple(project(key) for key in tree.children[""]),
            thumbnail_id=cover,
            week_start=dest.week,
            meeting_type=dest.meeting_type,
        )
    )
