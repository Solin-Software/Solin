"""Validate the finalized container emitted by the Program recording muxers."""

from __future__ import annotations

from collections.abc import Iterator
from os import fstat
from pathlib import Path
from struct import unpack
from typing import BinaryIO


def _boxes(file: BinaryIO, offset: int, end: int) -> Iterator[tuple[bytes, int, int]]:
    while offset < end:
        file.seek(offset)
        header = file.read(8)
        if len(header) != 8:
            raise OSError("Incomplete MP4 box header")
        size, kind = unpack(">I4s", header)
        if size == 1:
            extended_size = file.read(8)
            if len(extended_size) != 8:
                raise OSError("Incomplete MP4 extended box size")
            size = int.from_bytes(extended_size, "big")
        payload = file.tell()
        next_box = offset + size
        if not payload <= next_box <= end:
            raise OSError("Invalid or incomplete MP4 box")
        yield kind, payload, next_box
        offset = next_box


def require_finalized_mp4(path: Path) -> None:
    """Check the closed file's declared layout without reading its media payload."""
    with path.open("rb") as file:
        top_level: set[bytes] = set()
        for kind, start, end in _boxes(file, 0, fstat(file.fileno()).st_size):
            if kind == b"moof":
                raise OSError("MP4 is still fragmented")
            if kind == b"moov":
                movie = {child for child, _, _ in _boxes(file, start, end)}
                if b"mvex" in movie or not {b"mvhd", b"trak"} <= movie:
                    raise OSError("MP4 is missing finalized movie metadata")
            if start < end:
                top_level.add(kind)
        if not {b"ftyp", b"mdat", b"moov"} <= top_level:
            raise OSError("MP4 is missing file, media or movie data")
