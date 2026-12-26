"""Classify decoder inputs without keeping the address or probing the file."""

import logging
from dataclasses import dataclass
from enum import StrEnum
from pathlib import PurePosixPath
from typing import LiteralString
from urllib.parse import unquote, urlsplit

from solin.core.diagnostics import report

from .remote import is_remote


class _Source(StrEnum):
    LOCAL = "local"
    REMOTE = "remote"
    CACHE = "cache"
    GENERATED = "generated"


class _Kind(StrEnum):
    AUDIO = "audio"
    VIDEO = "video"
    IMAGE = "image"
    UNKNOWN = "unknown"


# Only these tokens may cross the diagnostic boundary. A suffix is a hint, not a codec.
_Audio = StrEnum("_Audio", "mp3 aac wav ogg flac m4a wma opus")
_Video = StrEnum("_Video", "mp4 mkv avi mov webm wmv flv m4v mpeg mpg ts mts m2ts 3gp ogv")
_Image = StrEnum("_Image", "jpg jpeg png gif bmp webp tiff tif ico svg avif")
_FORMATS: dict[str, tuple[_Kind, StrEnum]] = {
    **{str(ext): (_Kind.AUDIO, ext) for ext in _Audio},
    **{str(ext): (_Kind.VIDEO, ext) for ext in _Video},
    **{str(ext): (_Kind.IMAGE, ext) for ext in _Image},
}


@dataclass(frozen=True, slots=True)
class MediaSource:
    source: _Source = _Source.GENERATED
    kind: _Kind = _Kind.UNKNOWN
    extension: StrEnum = _Kind.UNKNOWN

    @classmethod
    def classify(cls, path: str, *, cached: bool = False) -> "MediaSource":
        source = _Source.CACHE if cached else _Source.LOCAL
        if is_remote(path):
            source = _Source.REMOTE
            try:
                path = unquote(urlsplit(path).path)
            except ValueError:
                return cls(source)
        suffix = PurePosixPath(path.replace("\\", "/")).suffix[1:].lower()
        kind, extension = _FORMATS.get(suffix, (_Kind.UNKNOWN, _Kind.UNKNOWN))
        return cls(source, kind, extension)

    def failed(self, event: LiteralString, *, reason: StrEnum | None = None) -> None:
        report(
            event,
            level=logging.WARNING,
            source=self.source,
            kind=self.kind,
            extension=self.extension,
            **({"reason": reason} if reason is not None else {}),
        )
