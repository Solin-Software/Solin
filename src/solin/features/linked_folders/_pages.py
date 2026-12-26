# pyright: strict
"""Version 1 linked playlist page cache. The completion marker is published last."""

import json
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from threading import Event

from solin.core.linked_sync.binary_files import publish_bytes_immutable, write_bytes_atomic

from ..media_tree.domain import Node


def publish_pages(
    name: str,
    signature: dict[str, str | int],
    cache: Path,
    nodes: tuple[Node, ...],
    stop: Event,
) -> tuple[Node, ...]:
    if not nodes:
        raise ValueError("No document pages")
    safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in name).strip("._")[:48]
    digest = sha256(f"{name}:{signature['sha256']}".encode()).hexdigest()[:16]
    stem = f"{safe or 'document'}-{digest}"
    pages: list[str] = []
    published: list[Node] = []
    for number, node in enumerate(nodes, 1):
        if stop.is_set():
            raise InterruptedError
        page = cache / f"{stem}-page_{number:03d}.jpg"
        publish_bytes_immutable(page, Path(node.path).read_bytes())
        pages.append(page.name)
        published.append(replace(node, path=str(page)))
    if stop.is_set():
        raise InterruptedError
    marker = {"version": 1, "source": {"source": name, **signature}, "pages": pages}
    write_bytes_atomic(cache / f".{stem}.pages.json", json.dumps(marker, ensure_ascii=False).encode())
    return tuple(published)
