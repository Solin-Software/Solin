"""Bounded browser transfers. Network, image decoding and atomic writes run on a task worker."""

import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path, PurePosixPath
from threading import Event
from time import monotonic
from urllib.parse import unquote, urljoin, urlsplit
from urllib.request import HTTPErrorProcessor, Request, build_opener

from PySide6.QtCore import QBuffer, QIODevice, QSaveFile, QUrl
from PySide6.QtGui import QImage, QImageReader

from solin.core.documents import office
from solin.core.media.catalog import MEDIA_TYPES
from solin.core.media.remote import valid_url
from solin.core.tls import https_handler

_IMAGES = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tiff", ".tif", ".ico"}
_VIDEO = {".avi", ".wmv", ".flv", ".m4v", ".mpeg", ".mpg", ".ts", ".mts", ".m2ts", ".3gp", ".ogv"}
_DEFAULTS = {"image": ".png", "audio": ".mp3", "video": ".mp4"}
_DOCUMENTS = {**office.SIGNATURES, ".pdf": b"%PDF-", ".jwpub": b"PK\x03\x04", ".jwlplaylist": b"PK\x03\x04"}
# The document needs the same decision synchronously before suppressing a context menu.
# Unknown extensions can use the element kind. Explicit exclusions never can.
OFFER_KINDS = {
    **MEDIA_TYPES,
    **dict.fromkeys(sorted(_IMAGES), "image"),
    **dict.fromkeys(sorted(_VIDEO), "video"),
    **{suffix: suffix[1:] for suffix in _DOCUMENTS},
    ".wma": "audio",
    ".svg": "",
    ".svgz": "",
}
URL_LIMIT = 16384
_UNSAFE = re.compile(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\ud800-\udfff]")
_CHUNK = 128 * 1024


def _remote(url: str) -> bool:
    return (
        len(url) <= URL_LIMIT
        and not _UNSAFE.search(url)
        and valid_url(url)
        and QUrl(url, QUrl.ParsingMode.StrictMode).isValid()
    )


@dataclass(frozen=True, slots=True)
class Offer:
    url: str
    title: str
    kind: str
    suffix: str

    @property
    def media(self) -> bool:
        return self.kind in _DEFAULTS

    @property
    def filename(self) -> str:
        stem = self.title[: -len(self.suffix)] if self.title.lower().endswith(self.suffix) else self.title
        name = re.sub(r"[^\w -]+", "_", stem)[:56].strip(" _")
        if not name or re.fullmatch(r"(?i:con|prn|aux|nul|com\d|lpt\d)", name):
            name = "download"
        return name + self.suffix


def parse_offer(url: str, title: str, hint: str) -> Offer | None:
    if not _remote(url) or (hint and hint not in _DEFAULTS):
        return None
    name = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
    suffix = PurePosixPath(name).suffix.lower()
    kind = OFFER_KINDS.get(suffix, hint)
    if not kind or (hint and kind != hint):
        return None
    if suffix not in OFFER_KINDS:
        suffix = _DEFAULTS[kind]
    label = _UNSAFE.sub(" ", title[:256]).strip() or _UNSAFE.sub(" ", name[:256]).strip()
    # Playback surfaces may use Qt's automatic text format.
    if "<" in label:
        return None
    return Offer(url, label or "download" + suffix, kind, suffix)


def destination(target: QUrl, suffix: str) -> Path | None:
    if not target.isLocalFile() or target.authority() or target.hasQuery() or target.hasFragment():
        return None
    raw = target.toLocalFile()
    path = Path(raw)
    if (
        not path.is_absolute()
        or raw.startswith(("//", "\\\\"))
        or _UNSAFE.search(raw)
        or ":" in raw[len(path.drive) :]
        or (os.name == "nt" and os.path.isreserved(raw))
        or ".." in path.parts
        or path.suffix.lower() != suffix
    ):
        return None
    return path


class _Response(HTTPErrorProcessor):
    """Inspect redirects before following them, without buffering a redirect body."""

    def http_response(self, request, response):
        return response

    https_response = http_response


def _chunks(offer: Offer, limit: int, stop: Event) -> Iterator[bytes]:
    url = offer.url
    client = build_opener(_Response(), https_handler())
    deadline = monotonic() + 600
    for _ in range(6):
        if stop.is_set():
            return
        request = Request(
            url if url.isascii() else bytes(QUrl(url).toEncoded().data()).decode("ascii"),
            headers={"Accept-Encoding": "identity"},
        )
        with client.open(request, timeout=5) as response:
            if response.status in (301, 302, 303, 307, 308):
                location = response.getheader("Location")
                next_url = urljoin(url, location) if location else ""
                if not _remote(next_url) or (
                    request.type == "https" and urlsplit(next_url).scheme != "https"
                ):
                    raise ValueError
                url = next_url
                continue
            mime = response.headers.get_content_type()
            if response.status != 200 or (
                response.getheader("Content-Type")
                and (
                    (mime.startswith("text/") and not (mime == "text/rtf" and offer.suffix == ".rtf"))
                    or mime in ("application/json", "application/xml", "image/svg+xml")
                )
            ):
                raise ValueError
            length = response.getheader("Content-Length")
            size = int(length) if length is not None else None
            if size is not None and not 0 < size <= limit:
                raise ValueError
            total = 0
            while not stop.is_set() and monotonic() < deadline:
                chunk = response.read1(_CHUNK)
                if not chunk:
                    if total and (size is None or size == total):
                        return
                    break
                total += len(chunk)
                if total > limit:
                    break
                yield chunk
            raise ValueError
    raise ValueError


def _decode(data: bytes) -> QImage:
    buffer = QBuffer()
    buffer.setData(data)
    if not buffer.open(QIODevice.OpenModeFlag.ReadOnly):
        raise ValueError
    reader = QImageReader(buffer)
    if reader.format().data() not in (b"jpeg", b"png", b"gif", b"webp", b"bmp", b"tiff", b"ico"):
        raise ValueError
    size = reader.size()
    if (
        size.isEmpty()
        or max(size.width(), size.height()) > 16384
        or size.width() * size.height() > 24_000_000
    ):
        raise ValueError
    reader.setAutoTransform(True)
    image = reader.read()
    if image.isNull():
        raise ValueError
    return image


@dataclass(frozen=True, slots=True)
class Result:
    image: QImage | None = None
    data: bytes = b""


def transfer(offer: Offer, path: Path | None, cached: bytes, stop: Event) -> Result | None:
    file = QSaveFile(str(path)) if path else None
    try:
        if path and file and (path.is_symlink() or not file.open(QIODevice.OpenModeFlag.WriteOnly)):
            return None
        if offer.kind == "image":
            data = cached or b"".join(_chunks(offer, 16 * 1024**2, stop))
            if stop.is_set():
                return None
            result = Result(_decode(data), data)
            if file and file.write(data) != len(data):
                return None
        else:
            if not file:
                return None
            prefix = bytearray()
            limit = 4 * 1024**3 if offer.media else 512 * 1024**2
            for chunk in _chunks(offer, limit, stop):
                prefix.extend(chunk[: 64 - len(prefix)])
                if file.write(chunk) != len(chunk):
                    return None
            signature = _DOCUMENTS.get(offer.suffix)
            if signature and not prefix.startswith(signature):
                return None
            if not signature and prefix.lstrip().lower().startswith(
                (b"<", b"mz", b"#extm3u", b"[playlist]", b"pk\x03\x04")
            ):
                return None
            result = Result()
        if stop.is_set() or (file and not file.commit()):
            return None
        return result
    except (OSError, HTTPException, ValueError):
        return None
    finally:
        if file and file.isOpen():
            file.cancelWriting()
