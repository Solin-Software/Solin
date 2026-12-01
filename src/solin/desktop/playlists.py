"""Qt Quick adapter for the active profile's local playlists."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import QCoreApplication, QObject, Property, QUrl, Signal, Slot

from solin.core.media.formats import MEDIA_EXTS
from solin.core.media.identity import PLAYLIST_MEDIA_OCCURRENCES, partition_media_items
from solin.core.meetings.tree_editing import find_tree_node
from solin.core.playlists.items import create_playlist_item
from solin.core.playlists.names import (
    PlaylistNameConflictError,
    PlaylistNameError,
    ensure_unique_playlist_name,
)
from solin.core.playlists.storage import PlaylistRepository
from solin.core.playlists.tree_editing import (
    PlaylistNode,
    build_playlist_tree,
    flatten_playlist_tree,
    insert_playlist_media,
    move_playlist_node,
)
from solin.core.storage.json_files import JsonDirectorySyncError

log = logging.getLogger(__name__)

_TITLE_FIELDS = {"section": "name", "subsection": "name", "marker": "text", "media": "title"}


class _Feedback:
    def __init__(self, text: Callable[[], str], error: bool = True) -> None:
        self.text = text
        self.error = error


class _EditRejected(ValueError):
    """An action cannot be applied to the current document."""

    def __init__(self, message: Callable[[], str]) -> None:
        super().__init__()
        self.message = message


def _catalog(playlists: list[dict]) -> dict[str, dict]:
    entries = {}
    for playlist in playlists:
        key = playlist.get("id")
        name = playlist.get("name")
        if not isinstance(key, str) or not key or key in entries or not isinstance(name, str) or not name.strip():
            raise ValueError("Invalid playlist identity or name")
        entries[key] = playlist
    return entries


def _checked_tree(playlist: dict) -> list[PlaylistNode]:
    # The canonical converter omits orphaned entries. Refuse edits that could flatten
    # such a document and silently discard data.
    keys = set()
    for field in ("items", "sections", "markers"):
        for entry in playlist.get(field, []):
            key = entry.get("id")
            if not isinstance(key, str) or not key or key in keys:
                raise ValueError("Invalid playlist tree identity")
            keys.add(key)
    tree = build_playlist_tree(playlist)
    pending = list(tree)
    while pending:
        node = pending.pop()
        keys.remove(node["id"])
        pending.extend(node["children"])
    if keys:
        raise ValueError("Playlist contains entries without a valid parent")
    return tree


def _tree_rows(
    nodes: list[PlaylistNode], collapsed: dict[str, bool], depth: int = 0,
) -> list[dict[str, Any]]:
    rows = []
    for index, node in enumerate(nodes):
        key, kind, entry = node["id"], node["type"], node["ref"]
        children = node["children"]
        expanded = not collapsed.get(key, bool(entry.get("collapsed", False)))
        rows.append({
            "entryId": key,
            "title": str(entry.get(_TITLE_FIELDS[kind]) or ""),
            "kind": kind,
            "mediaType": str(entry.get("type") or ""),
            "depth": depth,
            "hasChildren": bool(children),
            "expanded": expanded,
            "canMoveUp": index > 0,
            "canMoveDown": index < len(nodes) - 1,
        })
        if children and expanded:
            rows.extend(_tree_rows(children, collapsed, depth + 1))
    return rows


def _neighbor_slot(
    nodes: list[PlaylistNode], entry_id: str, step: int, target: str = "root",
) -> tuple[str, int] | None:
    for index, node in enumerate(nodes):
        if node["id"] == entry_id:
            slot = index + step
            return (target, slot) if 0 <= slot < len(nodes) else None
        if node["children"]:
            result = _neighbor_slot(node["children"], entry_id, step, f"{node['type']}:{node['id']}")
            if result is not None:
                return result
    return None


class PlaylistsPageModel(QObject):
    catalogChanged = Signal()
    detailChanged = Signal()
    feedbackChanged = Signal()
    availabilityChanged = Signal()
    _repositoryChanged = Signal()

    def __init__(self, repository: PlaylistRepository, *, parent: QObject) -> None:
        super().__init__(parent)
        self._repository = repository
        self._catalog: dict[str, dict] = {}
        self._rows: list[dict] = []
        self._tree: list[PlaylistNode] = []
        self._active_id = ""
        self._collapsed: dict[str, bool] = {}
        self._feedback: _Feedback | None = None
        self._available = False
        self._editing = False
        self._repositoryChanged.connect(self._on_repository_changed)
        self._unsubscribe: Callable[[], None] | None = repository.subscribe(self._repositoryChanged.emit)
        self.reload()

    def close(self) -> None:
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None

    @Property(bool, notify=availabilityChanged)
    def available(self) -> bool:
        return self._available

    @Property(list, notify=catalogChanged)
    def playlists(self) -> list[dict]:
        return self._rows

    @Property(str, notify=detailChanged)
    def activePlaylistId(self) -> str:
        return self._active_id

    @Property(str, notify=detailChanged)
    def activePlaylistName(self) -> str:
        return self._catalog.get(self._active_id, {}).get("name", "")

    @Property(list, notify=detailChanged)
    def treeRows(self) -> list[dict]:
        return _tree_rows(self._tree, self._collapsed)

    @Property(str, notify=feedbackChanged)
    def feedback(self) -> str:
        return self._feedback.text() if self._feedback is not None else ""

    @Property(bool, notify=feedbackChanged)
    def feedbackIsError(self) -> bool:
        return self._feedback is not None and self._feedback.error

    @Property(str, constant=True)
    def mediaPatterns(self) -> str:
        return " ".join(f"*{suffix}" for suffix in sorted(MEDIA_EXTS))

    @Slot()
    def clearFeedback(self) -> None:
        if self._feedback is not None:
            self._feedback = None
            self.feedbackChanged.emit()

    @Slot()
    def retranslate(self) -> None:
        self.feedbackChanged.emit()

    @Slot()
    def reload(self) -> None:
        if self._unsubscribe is None:
            return
        self.clearFeedback()
        self._reload()

    @Slot(str, result=bool)
    def openPlaylist(self, playlist_id: str) -> bool:
        if not self.available or playlist_id not in self._catalog:
            return False
        try:
            tree = _checked_tree(self._catalog[playlist_id])
        except ValueError:
            log.exception("Could not open the playlist tree")
            self._report(lambda: self.tr("This playlist could not be opened."))
            return False
        self.clearFeedback()
        self._active_id = playlist_id
        self._tree = tree
        self._collapsed.clear()
        self.detailChanged.emit()
        return True

    @Slot()
    def returnToList(self) -> None:
        if self._active_id:
            self._active_id = ""
            self._tree = []
            self._collapsed.clear()
            self.clearFeedback()
            self.detailChanged.emit()

    @Slot(str)
    def toggleSection(self, entry_id: str) -> None:
        entry = find_tree_node(self._tree, entry_id)
        if entry is not None and entry["children"]:
            collapsed = self._collapsed.get(entry_id, bool(entry["ref"].get("collapsed", False)))
            self._collapsed[entry_id] = not collapsed
            self.detailChanged.emit()

    @Slot(str, result=bool)
    def createPlaylist(self, name: str) -> bool:
        playlist_id = str(uuid.uuid4())

        def create(playlists: list[dict]) -> None:
            title = ensure_unique_playlist_name(name, playlists)
            playlists.append({"id": playlist_id, "name": title, "items": []})

        return self._commit(create, opening=playlist_id)

    @Slot(str, str, result=bool)
    def renamePlaylist(self, playlist_id: str, name: str) -> bool:
        def rename(playlists: list[dict]) -> None:
            playlist = _catalog(playlists).get(playlist_id)
            if playlist is None:
                raise _EditRejected(self._missing_playlist)
            playlist["name"] = ensure_unique_playlist_name(name, playlists, excluding_id=playlist_id)

        return self._commit(rename)

    @Slot(str, list, result=bool)
    @Slot(str, list, str, result=bool)
    def addMedia(self, playlist_id: str, urls: list[QUrl], section_id: str = "") -> bool:
        if not urls:
            return False
        candidates = []
        for url in urls:
            if not isinstance(url, QUrl) or not url.isLocalFile():
                self._report(self._invalid_media)
                return False
            path = Path(url.toLocalFile())
            try:
                if not path.is_absolute() or path.suffix.lower() not in MEDIA_EXTS or not path.is_file():
                    self._report(self._invalid_media)
                    return False
            except OSError:
                log.exception("Could not check the selected playlist media file")
                self._report(self._invalid_media)
                return False
            candidates.append(dict(create_playlist_item(path.stem, str(path))))

        duplicates = 0

        def add(playlist: dict, tree: list[PlaylistNode]) -> None:
            nonlocal duplicates
            target = "root"
            if section_id:
                section = find_tree_node(tree, section_id)
                if section is None or section["type"] not in ("section", "subsection"):
                    raise _EditRejected(self._missing_entry)
                target = f"{section['type']}:{section_id}"
            partition = partition_media_items(
                playlist.get("items", []), candidates, occurrence_policy=PLAYLIST_MEDIA_OCCURRENCES,
            )
            duplicates = len(partition.duplicate_items)
            if not partition.unique_items:
                raise _EditRejected(lambda: self.tr("%n file(s) already in playlist", "", duplicates))
            insert_playlist_media(playlist, target, -1, [dict(item) for item in partition.unique_items])

        if not self._edit_tree(playlist_id, add):
            return False
        if duplicates:
            self._report(lambda: self.tr("%n duplicate(s) skipped", "", duplicates), error=False)
        return True

    @Slot(str, str, result=bool)
    def createSection(self, playlist_id: str, name: str) -> bool:
        def add(playlist: dict, tree: list[PlaylistNode]) -> None:
            title = name.strip()
            if not title:
                raise _EditRejected(self._missing_name)
            key = str(uuid.uuid4())
            tree.append({"id": key, "type": "section", "ref": {"id": key, "name": title}, "children": []})
            flatten_playlist_tree(playlist, tree)

        return self._edit_tree(playlist_id, add)

    @Slot(str, str, str, result=bool)
    def renameEntry(self, playlist_id: str, entry_id: str, name: str) -> bool:
        def rename(_playlist: dict, tree: list[PlaylistNode]) -> None:
            entry = find_tree_node(tree, entry_id)
            if entry is None:
                raise _EditRejected(self._missing_entry)
            title = name.strip()
            if not title:
                raise _EditRejected(self._missing_name)
            kind = entry["type"]
            entry["ref"][_TITLE_FIELDS[kind]] = title
            if kind == "media":
                entry["ref"]["auto_title"] = False

        return self._edit_tree(playlist_id, rename)

    @Slot(str, str, int, result=bool)
    def moveEntry(self, playlist_id: str, entry_id: str, step: int) -> bool:
        if step not in (-1, 1):
            return False

        def move(playlist: dict, tree: list[PlaylistNode]) -> None:
            slot = _neighbor_slot(tree, entry_id, step)
            if slot is None or not move_playlist_node(playlist, entry_id, *slot):
                raise _EditRejected(lambda: self.tr("This entry cannot be moved there."))

        return self._edit_tree(playlist_id, move)

    def _edit_tree(
        self, playlist_id: str, action: Callable[[dict, list[PlaylistNode]], None],
    ) -> bool:
        def edit(playlists: list[dict]) -> None:
            playlist = _catalog(playlists).get(playlist_id)
            if playlist is None:
                raise _EditRejected(self._missing_playlist)
            action(playlist, _checked_tree(playlist))

        return self._commit(edit)

    def _commit(self, edit: Callable[[list[dict]], None], *, opening: str = "") -> bool:
        if not self.available or self._unsubscribe is None:
            return False

        def prepare(playlists: list[dict]) -> None:
            edit(playlists)
            active = _catalog(playlists).get(opening or self._active_id)
            if active is not None:
                _checked_tree(active)

        try:
            self._editing = True
            snapshots = self._repository.edit_strict(prepare)
        except PlaylistNameConflictError as exc:
            name = exc.name
            self._report(lambda: QCoreApplication.translate(
                "PlaylistListView", 'A playlist named "{name}" already exists.',
            ).format(name=name))
            return False
        except PlaylistNameError:
            self._report(self._missing_name)
            return False
        except _EditRejected as exc:
            self._report(exc.message)
            return False
        except JsonDirectorySyncError:
            log.exception("Could not confirm playlist write durability")
            self._reload()
            self._report(lambda: self.tr("Could not confirm that the playlist was saved."))
            return False
        except (OSError, UnicodeError, ValueError, TypeError):
            log.exception("Could not edit playlists")
            self._report(lambda: self.tr("Could not save playlist changes."))
            return False
        finally:
            self._editing = False
        self.clearFeedback()
        self._show(snapshots)
        if opening:
            self.openPlaylist(opening)
        return True

    @Slot()
    def _on_repository_changed(self) -> None:
        if not self._editing and self._unsubscribe is not None:
            self._reload()

    def _reload(self) -> None:
        try:
            self._show(self._repository.load_strict())
        except (OSError, UnicodeError, ValueError):
            log.exception("Could not load playlists")
            self._set_available(False)
            self._report(lambda: self.tr("Playlists could not be loaded."))
        else:
            if not self._available:
                self.clearFeedback()
            self._set_available(True)

    def _show(self, playlists: list[dict]) -> None:
        catalog = _catalog(playlists)
        active = catalog.get(self._active_id)
        tree = _checked_tree(active) if active is not None else []
        rows = [{"playlistId": key, "name": entry["name"], "mediaCount": len(entry.get("items", []))}
                for key, entry in catalog.items()]
        detail_changed = tree != self._tree or active != self._catalog.get(self._active_id)
        self._catalog = catalog
        self._tree = tree
        if active is None:
            self._active_id = ""
            self._collapsed.clear()
        if self._rows != rows:
            self._rows = rows
            self.catalogChanged.emit()
        if detail_changed:
            self.detailChanged.emit()

    def _set_available(self, available: bool) -> None:
        if self._available != available:
            self._available = available
            self.availabilityChanged.emit()

    def _missing_playlist(self) -> str:
        return QCoreApplication.translate(
            "MediaDestinationNotifications", "This playlist is no longer available. Choose another one.",
        )

    def _missing_name(self) -> str:
        return self.tr("Enter a name.")

    def _missing_entry(self) -> str:
        return self.tr("This entry is no longer available.")

    def _invalid_media(self) -> str:
        return self.tr("Choose existing local audio, video, or image files.")

    def _report(self, message: Callable[[], str], *, error: bool = True) -> None:
        self._feedback = _Feedback(message, error)
        self.feedbackChanged.emit()


def create_playlists_page_model(repository: PlaylistRepository, *, parent: QObject) -> PlaylistsPageModel:
    """Bind the profile's shared repository to a QML page model owned by the host."""
    return PlaylistsPageModel(repository, parent=parent)
