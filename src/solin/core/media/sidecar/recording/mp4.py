"""Check the muxer's closed MP4 without scanning the media payload."""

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
            raise OSError("Incomplete MP4 header")
        size, kind = unpack(">I4s", header)
        if size == 1:
            extended = file.read(8)
            if len(extended) != 8:
                raise OSError("Incomplete extended MP4 size")
            size = int.from_bytes(extended, "big")
        payload = file.tell()
        limit = offset + size
        if not payload <= limit <= end:
            raise OSError("Invalid or incomplete MP4 box")
        yield kind, payload, limit
        offset = limit


def require_finalized(path: Path) -> None:
    with path.open("rb") as file:
        boxes: set[bytes] = set()
        for kind, start, end in _boxes(file, 0, fstat(file.fileno()).st_size):
            if kind == b"moof":
                raise OSError("Recording is still fragmented")
            if kind == b"moov":
                movie = {key for key, _, _ in _boxes(file, start, end)}
                if b"mvex" in movie or not {b"mvhd", b"trak"} <= movie:
                    raise OSError("Recording lacks finalized movie metadata")
            if start < end:
                boxes.add(kind)
        if not {b"ftyp", b"mdat", b"moov"} <= boxes:
            raise OSError("Incomplete MP4 recording")
