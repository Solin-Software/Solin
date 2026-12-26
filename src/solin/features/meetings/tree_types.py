"""Serializable meeting occurrences and their persistent source identifiers."""

import hashlib
import json
from collections.abc import Iterator
from typing import Any
from uuid import NAMESPACE_URL, uuid5

type Node = dict[str, Any]


def official_key(node: Node) -> str:
    if not node.get("meeting_generated"):
        return ""
    return node.get("meeting_source_key") or ""


def stable_node_id(source_key: str) -> str:
    return str(uuid5(NAMESPACE_URL, f"solin:meeting-tree:{source_key}"))


def source_hash(payload: object) -> str:
    # JSON spacing and Unicode handling are part of the imported key format.
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def publication_subsection_key(base_key: str, title: str) -> str:
    return f"{base_key}:{source_hash(' '.join(title.split()))[:16]}"


def iter_nodes(nodes: list[Node]) -> Iterator[Node]:
    for node in nodes:
        yield node
        yield from iter_nodes(node.get("children", []))
