"""Immutable media tree edits. Slots always refer to siblings after removing the source."""

from copy import copy
from dataclasses import dataclass, replace
from os.path import normcase
from typing import Self
from uuid import uuid4

from solin.core.media.framing import IDENTITY_IMAGE_TRANSFORM, ImageTransform
from solin.core.media.remote import is_remote

from .details import MediaDetails

ALLOWED = {
    "": {"section", "media"},
    "section": {"subsection", "media"},
    "subsection": {"marker", "media"},
}
MEDIA_TYPES = frozenset({"audio", "video", "image"})


@dataclass(frozen=True, slots=True)
class Node:
    id: str
    kind: str
    title: str
    parent: str = ""
    color: str = ""
    collapsed: bool = False
    path: str = ""
    media_type: str = ""
    duration: int = 0
    artwork: str = ""
    framing: ImageTransform = IDENTITY_IMAGE_TRANSFORM
    details: MediaDetails = MediaDetails()

    @property
    def unsupported(self) -> bool:
        """An ordered placeholder. Only its owner retains the original payload."""
        return self.kind == "media" and not self.media_type and not self.path

    @property
    def remote(self) -> bool:
        return is_remote(self.path)

    @property
    def pending(self) -> bool:
        return self.path.startswith("pending:")

    @property
    def bible_audio(self) -> bool:
        return self.media_type == "audio" and self.details.has_chapter


@dataclass(frozen=True, slots=True)
class Policy:
    repeatable: frozenset[str] = frozenset()
    move_markers: bool = False


@dataclass(frozen=True, slots=True)
class Slot:
    parent: str
    index: int


def named(title: str) -> str:
    text = title.strip()
    if not text or len(text) > 255:
        raise ValueError("Invalid name")
    return text


class Tree:
    """Preorder snapshot with indexes for hit testing, navigation and subtree edits."""

    def __init__(self, nodes: tuple[Node, ...] = (), policy: Policy = Policy()):
        self.nodes = nodes
        self.policy = policy
        self.by_id: dict[str, Node] = {}
        self.children: dict[str, list[str]] = {"": []}
        self.start: dict[str, int] = {}
        self.end: dict[str, int] = {}
        self.ordinal: dict[str, int] = {}
        self.depth: dict[str, int] = {}
        self.remote_keys: dict[str, list[str]] = {}
        local_paths: dict[str, None] = {}
        branch: list[str] = []
        for i, node in enumerate(nodes):
            key = node.id
            while branch and branch[-1] != node.parent:
                self.end[branch.pop()] = i
            if (branch[-1] if branch else "") != node.parent or not self.accepts(node.kind, node.parent):
                raise ValueError("Invalid hierarchy")
            if not key or key in self.by_id or not node.title.strip():
                raise ValueError("Invalid node")
            if (
                node.kind == "media"
                and not node.unsupported
                and (not node.path or node.media_type not in MEDIA_TYPES)
            ):
                raise ValueError("Invalid media")
            if not isinstance(node.framing, ImageTransform) or (
                node.framing != IDENTITY_IMAGE_TRANSFORM
                and (node.kind != "media" or node.media_type != "image")
            ):
                raise ValueError("Invalid image framing")
            if node.remote:
                self.remote_keys.setdefault(node.path, []).append(key)
            elif node.path and not node.pending:
                local_paths[node.path] = None
            self.depth[key] = len(branch)
            self.by_id[key] = node
            self.start[key] = i
            siblings = self.children[node.parent]
            self.ordinal[key] = len(siblings)
            siblings.append(key)
            if node.kind in ALLOWED:
                self.children[key] = []
                branch.append(key)
            else:
                self.end[key] = i + 1
        for key in branch:
            self.end[key] = len(nodes)
        self.end[""] = len(nodes)
        self.paths = tuple(local_paths)

    def with_policy(self, policy: Policy) -> Self:
        # Indexes belong to the immutable snapshot and can be shared across readers.
        tree = copy(self)
        tree.policy = policy
        return tree

    def remote_source(self, url: str) -> Node | None:
        """A transfer serves every occurrence at this URL. Prefer a known checksum."""
        keys = self.remote_keys.get(url)
        if not keys:
            return None
        return next((self.by_id[k] for k in keys if self.by_id[k].details.checksum), self.by_id[keys[0]])

    def with_framing(self, changes: dict[str, ImageTransform]) -> Self:
        """Materialize staged edits on the storage worker without rebuilding the hierarchy."""
        if not changes:
            return self
        result = copy(self)
        result.by_id = self.by_id.copy()
        nodes = list(self.nodes)
        for key, frame in changes.items():
            item = self.by_id[key]
            if item.media_type != "image" or item.kind != "media":
                raise ValueError("Expected an image")
            nodes[self.start[key]] = result.by_id[key] = replace(item, framing=frame)
        result.nodes = tuple(nodes)
        return result

    def accepts(self, kind: str, parent: str, source: str = "") -> bool:
        if parent and parent not in self.by_id:
            return False
        if kind not in ALLOWED.get(self.by_id[parent].kind if parent else "", ()):
            return False
        if not source:
            return True
        node = self.by_id[source]
        return node.kind == kind and (kind != "marker" or self.policy.move_markers or node.parent == parent)

    def at(self, key: str) -> Slot:
        return Slot(self.by_id[key].parent, self.ordinal[key])

    def count(self, parent: str, source: str = "") -> int:
        return len(self.children[parent]) - int(bool(source) and self.by_id[source].parent == parent)

    def _insert(self, where: Slot, block: tuple[Node, ...], source: str = "") -> tuple[Node, ...]:
        parent, index = where.parent, where.index
        if not self.accepts(block[0].kind, parent, source) or not 0 <= index <= self.count(parent, source):
            raise ValueError("Invalid destination")
        siblings = self.children[parent]
        if source and self.by_id[source].parent == parent and index >= self.ordinal[source]:
            index += 1
        pos = self.start[siblings[index]] if index < len(siblings) else self.end[parent]
        rows = list(self.nodes)
        ancestor = parent
        while ancestor:
            item = self.by_id[ancestor]
            if item.collapsed:
                rows[self.start[ancestor]] = replace(item, collapsed=False)
            ancestor = item.parent
        if source:
            first, last = self.start[source], self.end[source]
            del rows[first:last]
            if pos >= last:
                pos -= last - first
        rows[pos:pos] = block
        return tuple(rows)

    def move(self, source: str, where: Slot) -> tuple[Node, ...]:
        node = replace(self.by_id[source], parent=where.parent)
        return self._insert(where, (node, *self.nodes[self.start[source] + 1 : self.end[source]]), source)

    def create(self, kind: str, parent: str, title: str, color: str = "") -> tuple[Node, ...]:
        if kind not in ("section", "subsection", "marker") or not self.accepts(kind, parent):
            raise ValueError("Invalid item")
        node = Node(uuid4().hex, kind, named(title), parent, color if kind == "section" else "")
        return self._insert(Slot(parent, 0 if kind == "marker" else self.count(parent)), (node,))

    def edit(self, key: str, title: str, color: str) -> tuple[Node, ...]:
        node = self.by_id[key]
        details = node.details
        if details.title_pending:
            details = replace(details, title_pending=False)
        return self._replace(
            replace(node, title=named(title), color=color if node.kind == "section" else "", details=details)
        )

    def toggle(self, key: str) -> tuple[Node, ...]:
        node = self.by_id[key]
        if node.kind not in ALLOWED:
            raise ValueError("Expected a group")
        return self._replace(replace(node, collapsed=not node.collapsed))

    def _replace(self, node: Node) -> tuple[Node, ...]:
        i = self.start[node.id]
        return (*self.nodes[:i], node, *self.nodes[i + 1 :])

    def remove(self, key: str, keep_media: bool) -> tuple[Node, ...]:
        first, last = self.start[key], self.end[key]
        kept = (
            replace(n, parent=self.by_id[key].parent)
            for n in self.nodes[first + 1 : last]
            if keep_media and n.kind == "media"
        )
        return (*self.nodes[:first], *kept, *self.nodes[last:])

    def remove_media(self, keys: frozenset[str]) -> tuple[Node, ...]:
        """Remove occurrences by identity, independently of file ownership and playback."""
        return tuple(n for n in self.nodes if n.kind != "media" or n.id not in keys)

    def import_files(
        self, files: tuple[Node, ...], where: Slot, relink: str = ""
    ) -> tuple[tuple[Node, ...], int]:
        if any(n.remote or n.pending for n in files):
            raise ValueError("Expected local files")
        return self.insert_media(files, where, relink)

    def insert_media(
        self, files: tuple[Node, ...], where: Slot, relink: str = ""
    ) -> tuple[tuple[Node, ...], int]:
        if relink and (
            len(files) != 1 or self.by_id[relink].kind != "media" or self.by_id[relink].unsupported
        ):
            raise ValueError("Expected a replacement file")

        def identity_of(n: Node) -> str:
            if n.pending and n.details.resolvable:
                d = n.details
                return f"pending:{d.key_symbol}:{d.issue_tag}:{d.doc_id}:{d.track}:{d.meps_language}:{d.language}"
            return n.path if n.remote or n.pending else normcase(n.path)

        paths = {identity_of(n) for n in self.nodes if n.path and n.id != relink}
        block: list[Node] = []
        for item in files:
            if (
                item.kind != "media"
                or item.media_type not in MEDIA_TYPES
                or not item.path
                or (bool(relink) and (item.remote or item.pending))
                or (item.pending and not item.details.resolvable)
            ):
                raise ValueError("Invalid file")
            identity = identity_of(item)
            if identity in paths and item.media_type not in self.policy.repeatable and not item.bible_audio:
                continue
            paths.add(identity)
            if relink:
                old = self.by_id[relink]
                return self._replace(
                    replace(
                        old,
                        path=item.path,
                        media_type=item.media_type,
                        duration=item.duration,
                        details=old.details if old.path == item.path else item.details,
                        artwork=old.artwork if old.path == item.path else "",
                        framing=old.framing
                        if old.path == item.path and item.media_type == "image"
                        else IDENTITY_IMAGE_TRANSFORM,
                    )
                ), 0
            block.append(replace(item, parent=where.parent))
        if not block:
            return self.nodes, len(files)
        return self._insert(where, tuple(block)), len(files) - len(block)
