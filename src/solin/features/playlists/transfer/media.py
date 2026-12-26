"""Translate local locations to portable media descriptors and safe staging suffixes."""

from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname

from solin.core.media.remote import is_remote

_TYPES = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
    ".mov": "video/quicktime",
    ".avi": "video/x-msvideo",
    ".wmv": "video/x-ms-wmv",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".ogg": "audio/ogg",
    ".wav": "audio/wav",
    ".flac": "audio/flac",
    ".aac": "audio/aac",
    ".opus": "audio/opus",
    ".wma": "audio/x-ms-wma",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".avif": "image/avif",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
}
_DEFAULT = {"video": ".mp4", "audio": ".mp3", "image": ".jpg"}


def local_path(url: str) -> Path:
    if not url or is_remote(url):
        raise ValueError("An embedded asset needs a local file")
    if url.lower().startswith("file:"):
        parsed = urlsplit(url)
        url = url2pathname(("//" + parsed.netloc if parsed.netloc else "") + parsed.path)
    return Path(url).resolve()


def thumbnail_path(item: dict) -> Path | None:
    if path := item.get("_thumbnail_path"):
        return Path(path)
    url = item.get("thumbnail_url")
    return local_path(url) if url and not is_remote(url) else None


def media_mime(name: str, item: dict) -> str:
    return (
        _TYPES.get(Path(name).suffix.lower())
        or item.get("mime_type")
        or _TYPES[_DEFAULT[item.get("type", "video")]]
    )


def extension(name: str, mime: str) -> str:
    suffix = Path(name).suffix.lower()
    if suffix in _TYPES and _TYPES[suffix].partition("/")[0] == mime.partition("/")[0]:
        return suffix
    for ext, known in _TYPES.items():
        if mime == known:
            return ext
    family = mime.partition("/")[0]
    if family not in _DEFAULT:
        raise ValueError("Invalid media type")
    return _DEFAULT[family]
