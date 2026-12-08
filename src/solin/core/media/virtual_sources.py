"""Media sources that are not files: web URLs and Solin's own virtual sources.

A Part item (``core.playlists.part_items``) keeps ``solin-part:...`` where other items keep
a file path, so file-handling code (folder sync, copying, availability) must leave it alone
just like it leaves web URLs alone. Use ``NON_FILE_URL_PREFIXES`` wherever code asks
"is this a local file path?" rather than "can this be downloaded?".
"""

from __future__ import annotations

VIRTUAL_SOURCE_PREFIXES: tuple[str, ...] = ("solin-part:",)
NON_FILE_URL_PREFIXES: tuple[str, ...] = ("http://", "https://", *VIRTUAL_SOURCE_PREFIXES)


def is_virtual_source(url: object) -> bool:
    return isinstance(url, str) and url.startswith(VIRTUAL_SOURCE_PREFIXES)


def is_non_file_url(url: object) -> bool:
    return isinstance(url, str) and url.lower().startswith(NON_FILE_URL_PREFIXES)
