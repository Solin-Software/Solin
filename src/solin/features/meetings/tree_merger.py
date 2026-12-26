"""Reconcile publication occurrences with a saved operator layout."""

from collections import defaultdict
from copy import deepcopy
from typing import NamedTuple

from .tree_builder import canonical_media_source_hash
from .tree_types import Node, iter_nodes, official_key, stable_node_id

_OPERATOR_FIELDS = ("start_trim_ticks", "end_trim_ticks", "image_framing", "linked_folder_source")
_RESOLUTION_FIELDS = ("thumbnail_url", "thumbnail_binding", "base_duration_ticks")
_THUMBNAIL_FIELDS = ("thumbnail_local_path", "thumbnail_cache_key", "thumbnail_source_key")
_SOURCE_FIELDS = ("pub", "language", "issue", "member")


class _MediaIdentity(NamedTuple):
    multimedia_id: str
    mime_type: str
    locator: str
    key_symbol: str
    track: str
    issue_tag: str
    meps_doc_id: str


def media_identity_signature(node: Node) -> _MediaIdentity:
    """A remote asset survives local relocation. A local file is identified by its path."""
    ref = node.get("media_ref") or {}
    path = str(ref.get("file_path") or "")
    source = ref.get("publication_source")
    if isinstance(source, dict) and source.get("member"):
        path = "publication:" + ":".join(str(source.get(k) or "") for k in _SOURCE_FIELDS)
    elif str(ref.get("key_symbol") or "").strip() or ref.get("meps_doc_id"):
        path = ""
    return _MediaIdentity(
        str(ref.get("multimedia_id", "")),
        str(ref.get("mime_type", "")),
        path,
        str(ref.get("key_symbol", "")),
        str(ref.get("track", "")),
        str(ref.get("issue_tag", "")),
        str(ref.get("meps_doc_id", "")),
    )


def _legacy_image(saved: Node, node: Node) -> bool:
    """Bridge an imported image lacking provenance only with corroborating publication data."""
    if not official_key(saved) or official_key(saved) != official_key(node):
        return False
    old = saved.get("media_ref") or {}
    new = node.get("media_ref") or {}
    media_id = str(new.get("multimedia_id") or "")
    if not media_id.isdecimal() or not int(media_id) or not str(new.get("mime_type")).startswith("image/"):
        return False
    old_source, new_source = old.get("publication_source"), new.get("publication_source")
    if bool(old_source) == bool(new_source):
        return False
    source = old_source or new_source
    if not isinstance(source, dict) or not all(str(source.get(k) or "").strip() for k in _SOURCE_FIELDS):
        return False
    return not (old.get("asset_hash") and new.get("asset_hash") and old["asset_hash"] != new["asset_hash"])


def overlay_durable_media_state(
    saved: Node, node: Node, *, partial: bool = False, prefer_saved: bool = False
) -> None:
    """Carry operator edits and fill unresolved values only for the same underlying asset."""
    if saved.get("type") != "media" or node.get("type") != "media":
        return
    # Absence on the saved occurrence is an explicit reset, even against an older baseline.
    node.pop("image_framing", None)
    old, new = media_identity_signature(saved), media_identity_signature(node)
    if old != new and (old._replace(locator=new.locator) != new or not _legacy_image(saved, node)):
        return
    for field in _OPERATOR_FIELDS:
        if saved.get(field) not in (None, ""):
            node[field] = deepcopy(saved[field])
    if old != new:
        return
    if partial and node.get("media_type") == "image":
        ref, previous = node.get("media_ref") or {}, saved.get("media_ref") or {}
        if (
            ref.get("publication_source")
            and not ref.get("file_path")
            and previous.get("file_path")
            and previous.get("publication_source")
        ):
            # Keep the last successfully materialized member with its own provenance.
            for field in ("file_path", "asset_hash", "publication_source"):
                ref[field] = previous.get(field, "")
            node["meeting_source_hash"] = canonical_media_source_hash(node)
    # The digest and preference belong to this URL, including when restoring a hidden row.
    if saved.get("resolved_url") and (prefer_saved or not node.get("resolved_url")):
        node["resolved_url"] = saved["resolved_url"]
        for field in ("resolved_checksum", "preferred_height"):
            if field in saved:
                node[field] = saved[field]
            else:
                node.pop(field, None)
    for field in (*_RESOLUTION_FIELDS, *_THUMBNAIL_FIELDS):
        if (prefer_saved or not node.get(field)) and saved.get(field):
            node[field] = deepcopy(saved[field])
    if (
        node.get("auto_title")
        and saved.get("title")
        and not (saved.get("auto_title") or saved.get("user_title_override"))
    ):
        node["title"] = saved["title"]
        node["auto_title"] = False
        node.setdefault("media_ref", {})["label"] = node["title"]


def _match_publications(
    saved: list[Node], canonical: dict[str, Node], reserved: set[str], deleted: frozenset[str]
) -> None:
    """A publication rename changes its wrapper key. Match only an unambiguous article family."""
    owners = {
        official_key(child): key
        for key, parent in canonical.items()
        if parent["type"] == "subsection" and key not in reserved
        for child in parent["children"]
        if official_key(child)
    }
    if not owners:
        return
    for node in iter_nodes(saved):
        key = official_key(node)
        if node["type"] != "subsection" or not key or key in canonical or key in deleted:
            continue
        matches = {
            owners[official_key(child)] for child in node.get("children", []) if official_key(child) in owners
        }
        if len(matches) != 1:
            continue
        match = matches.pop()
        family = match.rsplit(":", 1)[0]
        if match not in reserved and (key == family or key.rsplit(":", 1)[0] == family):
            # Free the old title-derived ID in case both editions appear together later.
            if node.get("id") == stable_node_id(key):
                node["id"] = canonical[match]["id"]
            node["meeting_source_key"] = match
            reserved.add(match)


def _restore_edits(node: Node, saved: Node, *, partial: bool) -> None:
    node["id"] = saved.get("id") or node["id"]
    overlay_durable_media_state(saved, node, partial=partial)
    if saved.get("user_title_override"):
        field = "text" if node["type"] == "marker" else "title"
        node[field] = saved.get(field, node.get(field, ""))
        node["user_title_override"] = True
        if node["type"] == "media":
            node["auto_title"] = False
    if node["type"] in ("section", "subsection"):
        for field in ("collapsed", "color_hue", "color"):
            if field in saved:
                node[field] = saved[field]


class MeetingTreeMerger:
    """Use publication content at operator-selected positions, respecting explicit deletions."""

    def __init__(
        self,
        canonical: list[Node],
        deleted_source_keys: set[str] | None = None,
        *,
        preserve_missing: bool = False,
    ) -> None:
        self._canonical = canonical
        self._deleted = frozenset(deleted_source_keys or ())
        self._preserve_missing = preserve_missing

    def merge(self, saved: list[Node] | None) -> list[Node]:
        # Work on private snapshots. Neither input nor an earlier result is a merge workspace.
        layout = deepcopy(saved or [])
        canonical = deepcopy(self._canonical)
        by_key = {key: n for n in iter_nodes(canonical) if (key := official_key(n))}
        reserved = {official_key(n) for n in iter_nodes(layout) if official_key(n)} | self._deleted
        _match_publications(layout, by_key, reserved, self._deleted)
        return _Layout(by_key, self._deleted, self._preserve_missing, reserved).level(layout, canonical)


class _Layout:
    """A single merge. Reserve all moves before placing new items, even across later branches."""

    def __init__(self, by_key: dict[str, Node], deleted: frozenset[str], partial: bool, reserved: set[str]):
        self.by_key = by_key
        self.deleted = deleted
        self.partial = partial
        self.reserved = reserved
        self.used: set[str] = set()

    def level(self, saved: list[Node], canonical: list[Node]) -> list[Node]:
        placed = [item for node in saved for item in self._place(node)]
        if not canonical:
            return placed

        # Anchor runs of new siblings after the preceding retained sibling, or before
        # the first retained sibling for a prefix. Never reorder the saved siblings.
        positions = {official_key(n): index for index, n in enumerate(placed) if official_key(n)}
        gap = next(
            (positions[official_key(n)] for n in canonical if official_key(n) in positions), len(placed)
        )
        additions: dict[int, list[Node]] = defaultdict(list)
        for node in canonical:
            key = official_key(node)
            if key in positions:
                gap = positions[key] + 1
            elif key and key not in self.reserved and key not in self.used:
                self.used.add(key)
                additions[gap].extend(self._official(node, {}))
        if not additions:
            return placed
        result: list[Node] = []
        for index, node in enumerate(placed):
            result.extend(additions.get(index, []))
            result.append(node)
        result.extend(additions.get(len(placed), []))
        return result

    def _place(self, saved: Node) -> list[Node]:
        key = official_key(saved)
        if not saved.get("meeting_generated"):
            if saved.get("children"):
                saved["children"] = self.level(saved["children"], [])
            return [saved]
        if key and key not in self.deleted and key not in self.used:
            self.used.add(key)
            if official := self.by_key.get(key):
                return self._official(official, saved)
            if self.partial:
                saved["children"] = self.level(saved.get("children", []), [])
                return [saved]

        children = self.level(saved.get("children", []), [])
        if any(child["type"] in ("marker", "subsection") for child in children):
            # A marker cannot move to a section, nor a subsection to the root.
            # Retain the minimum manual container needed to keep the hierarchy valid.
            group = {k: v for k, v in saved.items() if not k.startswith("meeting_")}
            group.update(id=stable_node_id(f"manual:{saved['id']}"), children=children)
            return [group]
        return children

    def _official(self, node: Node, saved: Node) -> list[Node]:
        if saved:
            _restore_edits(node, saved, partial=self.partial)
        if node["type"] in ("section", "subsection"):
            children = node.get("children", [])
            node["children"] = self.level(saved.get("children", []), children)
            if node["type"] == "subsection" and children and not node["children"]:
                return []
        return [node]
